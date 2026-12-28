
"""用合成活动验收一次真实访谈，另外核对固定的历史冲突案例。"""
import argparse
import json
import re
from copy import deepcopy
from datetime import date
from pathlib import Path
from pydantic import ValidationError
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.db import ROOT
from backend.evidence import DISCOUNT_QUESTION
from backend.history_evidence import history_candidate
from backend.models import Experience
from backend.context_grounding import typed_claims
from backend.product_identity import PRODUCT_ALIASES, SKU_CATEGORIES, binding
from scripts.enterprise_check import RecordedDeepSeek, new_database, write_report

CUTOFF = date(2026, 12, 26)


def scope_for(db, store_id):
    row = db.execute("SELECT region_id,id,manager_id FROM stores WHERE id=?", (store_id,)).fetchone()
    return {"region": row["region_id"], "store_id": row["id"], "manager_id": row["manager_id"], "role": "manager"}


def candidate(database):
    with database.connect() as db:
        campaigns = db.execute("""SELECT m.*,s.discount_pct FROM enterprise_marketing m
            JOIN enterprise_strategy_versions s ON s.id=m.strategy_id AND s.version=m.version
            WHERE m.store_id='bj-xidan' AND m.product_id='SKU-DOWN' AND m.implemented=1 AND m.concurrent=0
                  AND s.discount_pct IS NOT NULL ORDER BY m.starts_on DESC""")
        for row in campaigns:
            opening = db.execute("""SELECT MIN(opening) FROM enterprise_product_days WHERE store_id=?
                    AND product_id=? AND day BETWEEN ? AND ?""",
                    (row["store_id"], row["product_id"], row["starts_on"], row["ends_on"])).fetchone()[0]
            if not opening:
                continue
            data = {
                "title": "旧款羽绒服清库存", "category": "价格促销", "product": "旧款厚羽绒服",
                "action": "我给积压的旧款厚羽绒服打折", "limitations": "新品不参加",
                "discount_pct": row["discount_pct"], "strategy_type": "unit_discount", "execution_status": "active",
                "business_context": {"product_id":"SKU-DOWN","category_id":"down","goal":"inventory",
                                     "executed_from":row["starts_on"],"executed_to":row["ends_on"],
                                     "combined_marketing":False,"inventory_condition":f"期初库存至少{opening}件才执行",
                                     "exclusions":"新品不参加"},
            }
            experience = Experience.model_validate(data)
            check = history_candidate(db, row["store_id"], experience.business_context, experience)
            if check["effect_sample"]:
                return scope_for(db,row["store_id"]), dict(row), data
    raise RuntimeError("没有找到符合条件的虚构已执行活动，未发出请求。")


def conflict_case(client, database, scope):
    context = {"product_id":"SKU-DOWN","category_id":"down","executed_from":"2026-12-20","executed_to":"2026-12-22",
               "inventory_condition":"库存超过100件","weather":"sunny","weather_requirement":"required"}
    card = {"title":"旧款羽绒服九折的复核样例","category":"价格促销","product":"旧款厚羽绒服","action":"给旧款羽绒服打九折",
            "discount_pct":90,"strategy_type":"unit_discount","execution_status":"active","business_context":context}
    preview = client.post("/api/experience-history-preview",json={"scope":scope,"business_context":context,"experience":card})
    preview.raise_for_status()
    result = preview.json()
    assert result["status"] == "conflict" and not result["effect_sample"] and result["evidence"]["price_conflict_days"] == 3
    draft = client.post("/api/drafts",json={"scope":scope,"mode":"manual"}).json()
    confirmed = client.post(f"/api/drafts/{draft['id']}/confirm", json={
        "scope":scope,"revision":draft["revision"],"confirmed":True,"experience":card,"link_history":True})
    confirmed.raise_for_status()
    assert confirmed.json()["historical_link"]["status"]=="conflict" and confirmed.json()["supports_simulation"]
    with database.connect() as db:
        records = [dict(row) for row in db.execute("""SELECT p.day,p.price_cents,p.opening,w.weather
               FROM enterprise_product_days p JOIN enterprise_weather w ON w.day=p.day AND w.city='北京'
               WHERE p.store_id='bj-xidan' AND p.product_id='SKU-DOWN' AND p.day BETWEEN '2026-12-20' AND '2026-12-22'
               ORDER BY p.day""")]
    return {"verification": confirmed.json()["verification"], "source_rows": records, "assessment": result,
            "passed": True, "additional_api_requests": 0}


def online(database, provider):
    scope, campaign, expected = candidate(database)
    expected_context = expected["business_context"]
    period = f"实际执行从{campaign['starts_on']}至{campaign['ends_on']}"
    inventory = expected_context["inventory_condition"]
    first = f"{expected['action']}，目的是消化库存。{inventory}。新品不参加。{period}。没有叠加其他活动。"
    second = "九折。这个单件折扣已经执行，现在仍按同样条件适用。"
    report = {"case":"synthetic_campaign","activity_id":campaign["id"],"inputs":[first], "proactive_question_passed":False,
              "raw_passed":False, "assisted_review_passed":False, "human_review_passed":None, "flow_passed":False}
    with TestClient(create_app(database.path, provider)) as client:
        report["known_conflict"] = conflict_case(client,database,scope)
        draft = client.post("/api/drafts",json={"scope":scope,"mode":"interview"}).json()
        for index, message in enumerate((first,second,None)):
            if index and draft["state"] != "open":
                break
            if message and index:
                report["inputs"].append(message)
            response = client.post(f"/api/drafts/{draft['id']}/interview",json={
                "scope":scope,"revision":draft["revision"],"operation":"reply" if message else "finish",
                **({"message":message} if message else {})})
            if response.status_code != 200:
                report["failure"] = response.json().get("detail")
                return report
            draft = response.json()
            if index == 0 and draft["state"] == "open":
                question = draft["transcript"][-1]["text"]
                report["proactive_question"] = question
                report["proactive_question_passed"] = bool(DISCOUNT_QUESTION.search(question) or
                    re.search(r"折扣|打折|促销价|降价", question))
        if draft["state"] != "review":
            report["failure"] = "本次模型未生成可复核的经验卡片。"
            return report
        return review_card(client, scope, draft, expected, campaign, report)


def supplement_product_quotes(fields, transcript):
    """只补齐原卡片的商品依据，不改写提取所得的任何业务值。"""
    reviewed = deepcopy(fields)
    context = reviewed.get("business_context") or {}
    for key in ("product_id", "category_id"):
        value = context.get(key)
        category = SKU_CATEGORIES.get(value) if key == "product_id" else value
        if not category:
            continue
        if context.setdefault("evidence", {}).get(key):
            continue
        candidates = []
        for index, turn in enumerate(transcript, 1):
            if turn["role"] != "manager":
                continue
            for clause in re.split(r"[，,。；;！？!?]", turn["text"]):
                if (value, True) not in typed_claims(key, clause):
                    continue
                for alias in PRODUCT_ALIASES[category]:
                    hit = re.search(r"(?:旧款|新款)?(?:厚|薄|长款|短款)?" + re.escape(alias), clause)
                    if hit:
                        candidates.append((index, hit[0]))
        if not candidates:
            continue
        index, quote = max(candidates, key=lambda pair: len(pair[1]))
        context["evidence"][key] = [{"turn":index,"quote":quote}]
    return reviewed


def review_card(client, scope, draft, expected, campaign, report):
    fields = draft["experience"]
    context = fields.get("business_context") or {}
    expected_context = expected["business_context"]
    report.update(raw_card=fields, raw_issues=draft["issues"], raw_passed=False, assisted_review_passed=False,
                  human_review_passed=None, flow_passed=False, reviewer_edits={})
    checks = {key:context.get(key) == expected_context[key]
              for key in ("product_id","category_id","goal","executed_from","executed_to","combined_marketing")}
    checks.update({key:fields.get(key)==expected.get(key)
                   for key in ("discount_pct","markdown_amount","execution_status","strategy_type","category")})
    try:
        checks["product_binding"] = binding(Experience.model_validate(fields))[0]
    except ValidationError:
        checks["card_structure"] = False
    report["raw_fields"] = checks
    if not report["proactive_question_passed"] or not all(checks.values()):
        report["failure"] = "关键业务字段与输入或活动不一致，脚本不得改写：" + "、".join(key for key,val in checks.items() if not val)
        return report
    preview = client.post("/api/experience-history-preview",json={
        "scope":scope,"business_context":context,"experience":fields,"draft_id":draft["id"]})
    report["raw_preview_status"] = preview.json().get("status") if preview.is_success else "invalid"
    report["raw_passed"] = bool(not draft["issues"] and report["raw_preview_status"]=="execution_match")
    if report["raw_preview_status"] != "execution_match":
        report["failure"] = "原始卡片与历史执行证据不匹配。"
        return report
    reviewed = fields if report["raw_passed"] else supplement_product_quotes(fields,draft["transcript"])
    report["reviewer_edits"] = {key:{"before":fields.get(key),"after":reviewed.get(key)}
                                for key in set(fields)|set(reviewed) if fields.get(key)!=reviewed.get(key)}
    report["review_mode"] = "脚本辅助复核" if report["reviewer_edits"] else "原始卡片"
    response = client.post(f"/api/drafts/{draft['id']}/confirm",json={
        "scope":scope,"revision":draft["revision"],"confirmed":True,"experience":reviewed,"link_history":True})
    report["confirmation_status"] = response.status_code
    if response.status_code != 201:
        report["failure"] = response.json().get("detail")
        return report
    saved = response.json()
    lookup = client.get(f"/api/regions/{scope['region']}/experiences/{saved['id']}")
    report["read_status"] = lookup.status_code
    link = lookup.json().get("historical_link") if lookup.is_success else None
    report["persisted"] = {"version":saved["version"],"verification":saved["verification"],"connection":link}
    report["flow_passed"] = bool(link and link["effect_sample"] and link["status"]=="execution_match"
                                 and campaign["id"] in link["evidence"]["implemented_ids"])
    report["assisted_review_passed"] = bool(report["reviewer_edits"] and report["flow_passed"])
    return report


def replay(database, capture, mutation=None):
    """回放已经脱敏的响应，所有发送均由本地替身完成。"""
    class CapturedProvider:
        configured = True

        def __init__(self, responses):
            self.responses = iter(responses)

        def complete(self, messages):
            return next(self.responses, "")

    stored = [json.loads(attempt["raw_output"]) for attempt in capture["attempts"] if attempt.get("raw_output")]
    first, second = capture["inputs"]
    scope, campaign, expected = candidate(database)
    card = next(item["experience"] for item in stored if item["action"]=="extract")
    if mutation == "discount":
        card["discount_pct"] = 85
    elif mutation == "product":
        card.update(product="牛仔裤", action="给牛仔裤打折")
        card["business_context"].update(product_id="SKU-DENIM",category_id="denim")
    elif mutation == "dates":
        card["business_context"]["executed_to"] = "2026-12-05"
    elif mutation == "execution":
        second = "九折。我们最终没有执行该活动。"
        with database.connect() as db:
            other = db.execute("SELECT store_id FROM enterprise_marketing WHERE cohort=? AND implemented=0",
                               (campaign["cohort"],)).fetchone()
            scope = scope_for(db,other["store_id"])
    elif mutation == "combined":
        card["business_context"]["combined_marketing"] = True
    provider = CapturedProvider([json.dumps(item,ensure_ascii=False) for item in stored])
    report={"mode":"offline_replay","mutation":mutation,"actual_requests":0,"inputs":[first,second],
            "raw_passed":False,"assisted_review_passed":False,"human_review_passed":None,"flow_passed":False}
    with TestClient(create_app(database.path,provider)) as client:
        draft=client.post("/api/drafts",json={"scope":scope,"mode":"interview"}).json()
        for message in (first,second):
            response=client.post(f"/api/drafts/{draft['id']}/interview",json={
                "scope":scope,"revision":draft["revision"],"operation":"reply","message":message})
            if not response.is_success:
                report["failure"]=response.json().get("detail")
                return report
            draft=response.json()
        report["proactive_question_passed"]=len(draft["transcript"])>=3 and bool(
            DISCOUNT_QUESTION.search(draft["transcript"][1]["text"]) or "折扣" in draft["transcript"][1]["text"])
        if draft["state"]!="review":
            report["failure"]="回放未生成可复核卡片。"
            return report
        return review_card(client,scope,draft,expected,campaign,report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--replay", type=Path, help="回放脱敏记录，零在线请求")
    parser.add_argument("--as-of", type=date.fromisoformat, default=CUTOFF)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("请选择新记录路径，保留所有历史验收。")
    if args.replay:
        captured = json.loads(args.replay.read_text(encoding="utf-8"))
        results = []
        for mutation in (None,"discount","product","dates","execution","combined"):
            with TemporaryDirectory(prefix="parallelstore-offline-") as tmp:
                database,_ = new_database(Path(tmp)/"acceptance.sqlite3",args.as_of)
                results.append(replay(database,captured,mutation))
        passed = results[0]["flow_passed"] and all(not item["flow_passed"] for item in results[1:])
        write_report(args.output,{"passed":passed,"actual_requests":0,"results":results})
        print("Offline replay:", passed, "| cases:", [item["flow_passed"] for item in results], "| requests: 0")
        return 0 if passed else 1
    model = RecordedDeepSeek(ROOT)
    if not model.configured:
        write_report(args.output,{"status":"SKIPPED","actual_requests":0})
        return 2
    with TemporaryDirectory(prefix="parallelstore-history-evidence-") as tmp:
        database, _ = new_database(Path(tmp)/"acceptance.sqlite3",args.as_of)
        report = online(database, model)
    report["actual_requests"] = len(model.attempts)
    report["provider_failures"] = sum("failure" in attempt for attempt in model.attempts)
    report["validation_retries"] = sum(attempt["validation_retry"] for attempt in model.attempts)
    report["attempts"] = model.attempts
    write_report(args.output,report,model.key)
    print("Live requests:", report["actual_requests"], "| retries:", report["validation_retries"],
          "| raw:", report["raw_passed"], "| reviewed:", report["assisted_review_passed"], "| flow:", report["flow_passed"])
    if report.get("failure"):
        print(report["failure"])
    return 0 if report["flow_passed"] else 1


if __name__=="__main__":
    raise SystemExit(main())
