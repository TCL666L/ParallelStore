
"""独立复算经营统计，或通过临时库执行一组真实 DeepSeek 访谈。"""
import argparse
import json
import re
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from backend.ai import DeepSeek, ModelError
from backend.app import create_app
from backend.db import Database, ROOT
from backend.enterprise import get_store_profile
from backend.enterprise_seed import initialize_enterprise
from backend.seed import initialize_demo, initialize_simulation_demo


def new_database(path, cutoff=None):
    database = Database(path)
    initialize_demo(database)
    initialize_simulation_demo(database)
    window = initialize_enterprise(database, cutoff)
    return database, window


def check_statistics(database):
    report = {"source": "synthetic", "method": "independent direct SQLite reads and Python aggregation", "profiles": []}
    with database.connect() as db:
        report["calendar"] = dict(db.execute("SELECT first_day,last_day FROM enterprise_dataset").fetchone())
        report["counts"] = {table: db.execute(f"SELECT COUNT(*) FROM enterprise_{table}").fetchone()[0]
                            for table in ("stores","products","calendar","weather","store_days","product_days","strategy_versions","marketing")}
        report["stockout_days"] = db.execute("SELECT SUM(stockout) FROM enterprise_product_days").fetchone()[0]
        report["marketing_counts"] = dict(db.execute("""SELECT SUM(implemented) AS executed,
                                                      SUM(1-implemented) AS controls,
                                                      SUM(concurrent) AS concurrent
                                                      FROM enterprise_marketing""").fetchone())
        differences = db.execute("""
            SELECT AVG(CASE WHEN m.implemented=1 THEN p.profit_cents END)
                 - AVG(CASE WHEN m.implemented=0 THEN p.profit_cents END) AS spread
            FROM enterprise_marketing m
            JOIN enterprise_product_days p ON p.store_id=m.store_id AND p.product_id=m.product_id
                   AND p.day BETWEEN m.starts_on AND m.ends_on
            WHERE m.cohort IS NOT NULL GROUP BY m.cohort ORDER BY m.cohort
        """).fetchall()
        report["paired_descriptive_profit_differences"] = {
            "threshold_cents": 3000, "positive": sum(row[0] > 3000 for row in differences),
            "negative": sum(row[0] < -3000 for row in differences),
            "near_zero": sum(abs(row[0]) <= 3000 for row in differences)
        }
        for row in db.execute("SELECT store_id FROM enterprise_stores ORDER BY store_id"):
            store_id = row[0]
            for days in (7, 30, 90, 365):
                reference = db.execute("SELECT day,footfall,buyers FROM enterprise_store_days WHERE store_id=? ORDER BY day DESC LIMIT ?",
                                       (store_id, days)).fetchall()
                first = min(row["day"] for row in reference)
                vals = db.execute("SELECT units,returns,price_cents,cost_cents FROM enterprise_product_days WHERE store_id=? AND day>=?",
                                  (store_id, first)).fetchall()
                revenue = sum((r[0]-r[1])*r[2] for r in vals)
                profit = sum((r[0]-r[1])*(r[2]-r[3]) for r in vals)
                footfall = sum(row["footfall"] for row in reference)
                buyers = sum(row["buyers"] for row in reference)
                expected = (days, revenue, profit, footfall, buyers, buyers/footfall, revenue/buyers, profit/revenue)
                actual = get_store_profile(db, store_id, days)["metrics"]
                keys = ("days","revenue_cents","profit_cents","footfall","buyers","conversion","basket_cents","margin")
                assert tuple(actual[k] for k in keys) == expected, (store_id, days)
                report["profiles"].append({"store":store_id,"days":days,"day_sales_cents":round(revenue/days),
                                           "day_profit_cents":round(profit/days),"day_footfall":round(footfall/days,2)})
    return report


class RecordedDeepSeek(DeepSeek):
    def __init__(self, root):
        super().__init__(root, response_observer=self.record_output)
        self.attempts = []

    def record_output(self, text, reason):
        self.attempts[-1].update({"raw_output": text, "finish_reason": reason})

    def complete(self, messages):
        if len(self.attempts) >= 4:
            raise ModelError("本次访谈在线验收已达四次请求上限。")
        self.attempts.append({"input": json.loads(messages[1]["content"]), "raw_output": None,
                              "validation_retry": len(messages) > 2})
        try:
            return super().complete(messages)
        except ModelError as error:
            self.attempts[-1]["failure"] = str(error)
            raise


def online_interview(database, window, provider):
    scope = {"region": "beijing", "store_id": "bj-xidan", "manager_id": "m-linqiao", "role": "manager"}
    end = date.fromisoformat(window["last_day"])-timedelta(days=4)
    start = end-timedelta(days=2)
    period = f"实际执行从{start.isoformat()}至{end.isoformat()}"
    first = ("我给积压的旧款厚羽绒服打折，目的是消化库存。库存超过一百件才做促销。"
             "新品不参加。仅晴天执行。" + period + "。没有其他营销活动。顾客更愿意试穿。")
    second = "九折。这个单件折扣已经实际执行，现在仍适用。"
    report = {"fixture": "synthetic", "input": [first], "question_checked": False,
              "structured_checks": {}, "confirmation_status": None, "passed": False}
    with TestClient(create_app(database.path, provider)) as client:
        draft = client.post("/api/drafts", json={"scope":scope,"mode":"interview"}).json()
        for index, message in enumerate((first, second, None)):
            if index == 1 and draft["state"] != "open":
                break
            if index == 2 and draft["state"] == "review":
                break
            if message and index:
                report["input"].append(message)
            params = {"scope":scope,"revision":draft["revision"],"operation":"reply" if message else "finish"}
            if message:
                params["message"] = message
            response = client.post(f"/api/drafts/{draft['id']}/interview", json=params)
            if response.status_code != 200:
                report["failure"] = response.json().get("detail")
                return report
            draft = response.json()
            if index == 0 and draft["state"] == "open":
                question = draft["transcript"][-1]["text"]
                report["question"] = question
                report["question_checked"] = bool(re.search(r"几折|多少|什么折扣|优惠幅度|折扣比例", question))
        fields = draft.get("experience")
        if not fields:
            report["failure"] = "没有提取到经验卡片。"
            return report
        context = fields.get("business_context") or {}
        expected = {"discount": fields.get("discount_pct") == 90, "weather_hard": context.get("weather") == "sunny"
                    and context.get("weather_requirement") == "required",
                    "execution_dates": context.get("executed_from") == start.isoformat() and context.get("executed_to") == end.isoformat(),
                    "product": context.get("product_id") == "SKU-DOWN", "marketing": context.get("combined_marketing") is False}
        report.update({"structured_checks": expected, "model_card_issues": draft["issues"], "model_card":fields})
        # 只允许店长清理不合格的可选字段和核对策略状态，事实与新增关键字段不代填。
        edited = {**fields, "execution_status":"active", "strategy_type":"unit_discount"}
        removable = {"适用场景":"scenario", "经营结果":"outcome"}
        removed = [key for label,key in removable.items() if any(issue.startswith(label) for issue in draft["issues"])]
        if removed:
            edited["evidence"] = {key:value for key,value in fields["evidence"].items() if key not in removed}
            edited.update(dict.fromkeys(removed))
        report["reviewer_edits"] = {"state": "active", "strategy_type": "unit_discount", "optional_removed": removed}
        response = client.post(f"/api/drafts/{draft['id']}/confirm", json={"scope":scope,"revision":draft["revision"],
                               "confirmed":True,"experience":edited,"link_history":all(expected.values())})
        report["confirmation_status"] = response.status_code
        if response.status_code == 201:
            saved = response.json()
            read = client.get("/api/regions/beijing/experiences/" + saved["id"]).json()
            report["persisted"] = read.get("id") == saved["id"] and read.get("verification") == "待验证"
            report["link"] = bool(read.get("historical_link") and read["historical_link"]["days"] == 3)
        else:
            report["failure"] = response.json().get("detail")
        report["passed"] = report["question_checked"] and all(expected.values()) and report.get("persisted") and report.get("link")
        return report


def review_captured_card(database, capture):
    """在临时库重验真实采集的卡片。此步骤只回放输入，不发出任何模型请求。"""
    class Captured:
        configured = True

        def __init__(self, outputs):
            self.outputs = iter(outputs)

        def complete(self, messages):
            return next(self.outputs)

    usable = []
    for attempt in capture["attempts"]:
        try:
            data = json.loads(attempt.get("raw_output") or "")
        except ValueError:
            continue
        if data.get("action") in ("ask", "extract"):
            usable.append(data)
    if len(usable) != 2 or [value["action"] for value in usable] != ["ask","extract"]:
        raise ValueError("Expected one captured question and one usable extraction.")
    provider = Captured([json.dumps(value, ensure_ascii=False) for value in usable])
    scope = {"region":"beijing","store_id":"bj-xidan","manager_id":"m-linqiao","role":"manager"}
    with TestClient(create_app(database.path, provider)) as client:
        draft = client.post("/api/drafts", json={"scope":scope,"mode":"interview"}).json()
        for message in capture["input"]:
            response = client.post(f"/api/drafts/{draft['id']}/interview", json={
                "scope":scope,"revision":draft["revision"],"operation":"reply","message":message})
            response.raise_for_status()
            draft = response.json()
        card = draft["experience"]
        context = card["business_context"]
        removed = []
        # 店长复核只移除无原文支持的可选内容，保留日期、商品、天气和价格原文。
        for key, label in (("season","适用季节"),("district","适用商圈"),("preferences","一般偏好")):
            if any(issue.startswith(label) for issue in draft["issues"]):
                context[key] = None
                context["evidence"].pop(key, None)
                removed.append(key)
        for key in ("outcome","scenario"):
            if card[key] is None and card["evidence"].pop(key, None):
                removed.append(key + "_evidence")
        card["strategy_type"], card["execution_status"] = "unit_discount", "active"
        response = client.post(f"/api/drafts/{draft['id']}/confirm", json={
            "scope":scope,"revision":draft["revision"],"confirmed":True,"experience":card,"link_history":True})
        output = {"mode":"captured_online_output_reviewed_offline","actual_requests":0,
                  "draft_issues":draft["issues"],"removed_unverified":removed,
                  "confirmation_status":response.status_code,"passed":False}
        if response.status_code == 201:
            saved = response.json()
            stored = client.get("/api/regions/beijing/experiences/" + saved["id"]).json()
            output.update({"provenance":stored["provenance"],"verification":stored["verification"],
                           "linked_days":stored["historical_link"]["days"],"price_eligible":stored["supports_simulation"]})
            output["passed"] = stored["supports_simulation"] and stored["historical_link"]["days"] == 3
        else:
            output["failure"] = response.json().get("detail")
        return output


def write_report(path, data, key=None):
    raw = json.dumps(data, ensure_ascii=False, indent=2)
    if key:
        raw = raw.replace(json.dumps(key, ensure_ascii=False)[1:-1], "[REDACTED]")
    raw = re.sub(r"(?i)\b(?:bearer\s+[a-z\d._~+/=-]{16,}|sk-[a-z\d_-]{18,})", "[REDACTED]", raw)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as file:
        file.write(raw + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("statistics", "live-interview", "review-capture"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--as-of", type=date.fromisoformat)
    parser.add_argument("--input", type=Path, help="已有脱敏在线响应，仅用于人工复核模式")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new output filename.")
    with TemporaryDirectory(prefix="parallelstore-enterprise-check-") as directory:
        db, window = new_database(Path(directory) / "check.sqlite3", args.as_of)
        if args.mode == "statistics":
            data = check_statistics(db)
            write_report(args.output, data)
            print(f"Independent profile verification: {len(data['profiles'])} checks passed")
            print("Record counts:", data["counts"])
            print("Campaign distribution:", data["marketing_counts"], data["paired_descriptive_profit_differences"])
            return 0
        if args.mode == "review-capture":
            if not args.input:
                parser.error("review-capture requires --input")
            capture = json.loads(args.input.read_text(encoding="utf-8"))
            reviewed = review_captured_card(db, capture)
            write_report(args.output, reviewed)
            print("Captured output review:", "PASS" if reviewed["passed"] else "FAIL", "| new online requests: 0")
            return 0 if reviewed["passed"] else 1
        provider = RecordedDeepSeek(ROOT)
        if not provider.configured:
            write_report(args.output, {"status":"SKIPPED","actual_requests":0,"reason":"DEEPSEEK_API_KEY not configured"})
            print("SKIPPED: DeepSeek credential missing.")
            return 2
        data = online_interview(db, window, provider)
        data["actual_requests"] = len(provider.attempts)
        data["attempts"] = provider.attempts
        write_report(args.output, data, provider.key)
        print("Live interview:", "PASS" if data["passed"] else "FAIL", "| actual requests:", len(provider.attempts))
        print("Checks:", data["question_checked"], data["structured_checks"], "confirmation:", data["confirmation_status"])
        return 0 if data["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
