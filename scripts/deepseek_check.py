"""实际调用 DeepSeek 验收四组虚构场景，所有请求通过临时项目实例。"""
import argparse
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Optional

from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.ai import DeepSeek, ModelError
from backend.app import create_app
from backend.db import ROOT
from backend.evidence import DISCOUNT_QUESTION, verify
from backend.models import Experience, LABELS

SCOPE = {"region": "south", "store_id": "sc-nanshan", "manager_id": "m-xucheng", "role": "manager"}
INCOMPLETE = "去年冬天羽绒服卖不动，我就打折了，效果还不错。"
QUESTION_SHAPE = re.compile(r"[?？]|几折|什么|多少|如何|怎样|哪种|哪些|怎么|多大")
OTHER_MISSING = re.compile(
    r"(?:降(?:价|了)?|减了?|优惠)多少|什么(?:库存|销量|条件|情况|优惠)|"
    r"(?:库存|销量|执行条件|触发条件|优惠幅度).{0,12}(?:多少|什么|多大|多长|怎样|怎么|达到|低于)"
)


@dataclass(frozen=True)
class ExtractionCase:
    sample: str
    category: str
    discount: Optional[float]
    facts: dict


COMPLETE = ExtractionCase(
    "去年冬天厚羽绒服滞销。连续七天每天销量低于五件且库存超过一百件。"
    "我给厚羽绒服打九折。新品不参加。只为积压的旧款执行活动。此次只调价格，陈列和导购推荐保持常规。店长观察到顾客更愿意试穿。",
    "价格促销", 90,
    {
        "title": (r"羽绒服|冬装|促销|滞销|折扣",),
        "product": (r"羽绒服",),
        "trigger": (r"连续[七7]|[七7]天连", r"销量|日销", r"低于[五5]|少于[五5]|不足[五5]", r"库存", r"超过(?:一百|100)|多于(?:一百|100)"),
        "action": (r"折|促销|优惠|调价",),
        "limitations": (r"新品|新款", r"不|排除|除外"),
        "outcome": (r"顾客|客人", r"试穿|试衣", r"更|增加|意愿|愿意"),
    },
)
DISPLAY = ExtractionCase(
    "华南雨季。遇到连续下雨就调整入口陈列。我把防泼水外套放到入口模特上，搭配速干裤。"
    "晴天仍用常规陈列。店长观察到顾客更容易看到面料卖点。",
    "商品陈列", None,
    {
        "title": (r"雨|陈列|外套|模特",),
        "product": (r"外套",),
        "trigger": (r"雨", r"连续|连日|持续|连着"),
        "action": (r"入口|进门", r"模特", r"外套"),
        "limitations": (r"晴天|天气晴朗", r"常规|原有|日常|照常|不调整|无需调整|不适用"),
        "outcome": (r"顾客|客人", r"面料", r"看到|注意|发现|识别|了解"),
    },
)
MULTI = ExtractionCase(
    "去年冬天厚羽绒服滞销。库存超过一百件才做促销。我给积压的旧款厚羽绒服打折。"
    "新品不参加。店长观察到顾客更愿意试穿。我们已执行该策略，现在仍适用。",
    "价格促销", 90,
    {**COMPLETE.facts, "trigger": (r"库存", r"超过(?:一百|100)|多于(?:一百|100)")},
)


def question_issues(question, discount_only=False):
    if not question or not QUESTION_SHAPE.search(question):
        return ["未提出明确的追问。"]
    text = re.sub(r"\s+", "", question)
    if DISCOUNT_QUESTION.search(text) or (not discount_only and OTHER_MISSING.search(text)):
        return []
    return ["追问没有针对本场景缺失的折扣或执行条件。"]


def extraction_issues(case, fields, transcript, short_turn=None):
    """按样本已有事实验收字段及来源，允许保留含义的自然改写。"""
    if not fields:
        return ["未生成经验卡片。"]
    try:
        experience = Experience.model_validate(fields)
    except ValidationError as error:
        return [
            "经验卡片缺少核心字段或结构非法：" + ".".join(map(str, item["loc"]))
            for item in error.errors(include_input=False, include_context=False)
        ]
    issues = verify(experience, transcript, require_grounding=True)
    if case is MULTI and experience.execution_status != "active":
        issues.append("AI 原始执行状态与明确原文不符。")
    if experience.category != case.category:
        issues.append("经验类型与样本不符。")
    if experience.discount_pct != case.discount or experience.markdown_amount is not None:
        issues.append("折扣或降价参数与样本不符。")
    for field, patterns in case.facts.items():
        value = getattr(experience, field) or ""
        if not all(re.search(pattern, value) for pattern in patterns):
            issues.append(f"{LABELS[field]}缺少样本的关键信息。")
        if field in ("product", "trigger", "action", "limitations", "outcome"):
            quotes = " ".join(item.quote for item in experience.evidence.get(field, []))
            proof = patterns
            if field == "action" and case.category == "价格促销":
                proof = (r"折|促销",)
            if not all(re.search(pattern, quotes) for pattern in proof):
                issues.append(f"{LABELS[field]}的引文没有覆盖样本中的事实。")
    if short_turn is not None and not any(
        ref.turn == short_turn and "九折" in ref.quote for ref in experience.evidence.get("discount_pct", [])
    ):
        issues.append("折扣未引用店长的简短回复。")
    return issues


class AuditedDeepSeek(DeepSeek):
    def __init__(self, directory):
        super().__init__(directory, response_observer=self.capture_output)
        self.calls = []

    def capture_output(self, content, finish_reason):
        self.calls[-1].update({"model_content": content, "finish_reason": finish_reason})

    def complete(self, messages):
        self.calls.append({"input": json.loads(messages[1]["content"]), "model_content": None})
        if len(messages) > 2:
            self.calls[-1]["retry_feedback"] = messages[-1]["content"]
        try:
            return super().complete(messages)
        except ModelError as error:
            self.calls[-1]["provider_error"] = {"status": error.status, "message": str(error)}
            raise


def interview(client, draft, text):
    return client.post(f"/api/drafts/{draft['id']}/interview", json={
        "scope": SCOPE, "revision": draft["revision"], "operation": "reply", "message": text,
    })


def review_multiturn_scenario(fields, raw_issues):
    """演示店长确认环节只清除依据不足的可选场景，模型核心字段仍须原样通过验收。"""
    if not raw_issues or not all(issue.startswith("适用场景：") for issue in raw_issues):
        return fields
    evidence = {key: value for key, value in fields["evidence"].items() if key != "scenario"}
    return {**fields, "scenario": None, "evidence": evidence}


def run_case(client, name, first_text, case=None, multi=False):
    result = {"name": name, "inputs": [first_text], "field_issues": [], "stages": [], "raw_model_pass": False}
    issues, stages = result["field_issues"], result["stages"]
    start = client.post("/api/drafts", json={"scope": SCOPE, "mode": "interview"})
    stages.append({"stage": "start", "status": start.status_code})
    if start.status_code != 201:
        issues.append("访谈草稿创建失败。")
        return result

    turn = interview(client, start.json(), first_text)
    stages.append({"stage": "first_turn", "status": turn.status_code, "body": turn.json()})
    if turn.status_code != 200:
        issues.append("首轮模型请求失败：" + turn.json()["detail"])
        return result
    draft = turn.json()
    if multi or case is None:
        if draft["state"] != "open" or draft["questions"] != 1:
            issues.append("首轮应生成一次主动追问。")
            return result
        issues.extend(question_issues(draft["transcript"][-1]["text"], discount_only=multi))
        if not multi or issues:
            result["raw_model_pass"] = not issues
            return result
        answer = "九折"
        result["inputs"].append(answer)
        turn = interview(client, draft, answer)
        stages.append({"stage": "short_reply", "status": turn.status_code, "body": turn.json()})
        if turn.status_code != 200:
            issues.append("第二轮模型请求失败：" + turn.json()["detail"])
            return result
        draft = turn.json()

    if draft["state"] != "review":
        issues.append("信息充分时应生成待确认卡片。")
        return result
    fields = draft["experience"]
    raw_issues = extraction_issues(case, fields, draft["transcript"], short_turn=3 if multi else None)
    result["raw_model_pass"] = not raw_issues
    result["raw_model_issues"] = raw_issues
    reviewed_fields = review_multiturn_scenario(fields, raw_issues) if multi else fields
    if reviewed_fields is not fields:
        stages.append({"stage": "manager_review", "changed_fields": ["scenario"], "raw_issues": raw_issues})
        issues.extend(extraction_issues(case, reviewed_fields, draft["transcript"], short_turn=3))
    else:
        issues.extend(raw_issues)
    if issues or not multi:
        return result
    stages.append({"stage": "manager_execution_confirmation", "ai_suggestion": reviewed_fields.get("execution_status"),
                   "confirmed_status": "active", "source": "我们已执行该策略，现在仍适用。"})
    reviewed_fields = {**reviewed_fields, "execution_status": "active", "strategy_type": "unit_discount"}
    before = client.get("/api/regions/south/progress").json()
    saved = client.post(f"/api/drafts/{draft['id']}/confirm", json={
        "scope": SCOPE, "revision": draft["revision"], "confirmed": True, "experience": reviewed_fields,
    })
    stages.append({"stage": "confirm", "status": saved.status_code, "body": saved.json()})
    if saved.status_code != 201:
        issues.append("人工确认未成功入库。")
        return result
    entry = saved.json()
    fetched = client.get("/api/regions/south/experiences/" + entry["id"])
    after = client.get("/api/regions/south/progress").json()
    stages.append({"stage": "read_confirmed_version", "status": fetched.status_code,
                   "counts_before": before, "counts_after": after})
    if (fetched.status_code != 200 or fetched.json()["experience"]["discount_pct"] != 90
            or entry["experience"]["execution_status"] != "active"
            or entry["verification"] != "待验证" or not entry["supports_simulation"]
            or [item["count"] for item in after["criteria"]] != [1, 1, 1]
            or any(item["count"] for item in before["criteria"])):
        issues.append("确认后的版本、价格或区域统计不符合预期。")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    parser.add_argument("--report", type=Path, default=ROOT / "review" / f"deepseek-run-{stamp}.json")
    parser.add_argument("--case", choices=("incomplete", "complete", "display", "multiturn"))
    args = parser.parse_args()
    if args.report.exists() or args.report.name.casefold() == "deepseek-real.json":
        parser.error("Choose a new report path; the historical audit is read-only.")
    provider = AuditedDeepSeek(ROOT)
    if not provider.configured:
        count = 1 if args.case else 4
        print(f"SKIPPED: DEEPSEEK_API_KEY is not configured. {count} cases unverified; actual requests: 0.")
        return 0
    plan = [
        ("incomplete", "不完整促销 · 追问", INCOMPLETE, None, False),
        ("complete", "完整促销 · 结构化", COMPLETE.sample, COMPLETE, False),
        ("display", "非价格陈列 · 结构化", DISPLAY.sample, DISPLAY, False),
        ("multiturn", "多轮促销 · 九折短答及确认", MULTI.sample, MULTI, True),
    ]
    results = []
    with TemporaryDirectory(prefix="parallelstore-model-") as directory:
        with TestClient(create_app(Path(directory) / "model-check.sqlite3", provider)) as client:
            for key, name, first_text, case, multi in plan:
                if args.case and key != args.case:
                    continue
                provider.calls = []
                result = run_case(client, name, first_text, case, multi)
                result["case_id"] = key
                result["real_calls"] = provider.calls
                result["status"] = "FAIL" if result["field_issues"] else "PASS"
                results.append(result)

    count = sum(len(result["real_calls"]) for result in results)
    report = json.dumps({"actual_requests": count, "cases": results}, ensure_ascii=False, indent=2)
    # 输入使用虚构样本，只记录业务内容与最终回复。严禁写入密钥和 Authorization。
    safe_key = json.dumps(provider.key, ensure_ascii=False)[1:-1]
    report = report.replace(safe_key, "[REDACTED]")
    report = re.sub(r"(?i)\b(?:bearer\s+[a-z\d._~+/=-]{16,}|sk-[a-z\d_-]{18,})", "[REDACTED]", report)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    with args.report.open("x", encoding="utf-8") as output:
        output.write(report + "\n")
    for result in results:
        print(result["status"], "|", result["name"], "|", "；".join(result["field_issues"]))
    print("Actual DeepSeek requests:", count)
    return int(any(result["status"] == "FAIL" for result in results))


if __name__ == "__main__":
    raise SystemExit(main())
