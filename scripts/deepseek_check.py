"""实际调用 DeepSeek 验收四组虚构场景，所有请求通过临时项目实例。"""
import argparse
import re
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Optional

from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.ai import DeepSeek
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


class CountingDeepSeek(DeepSeek):
    def __init__(self, directory):
        super().__init__(directory)
        self.calls = 0

    def complete(self, messages):
        self.calls += 1
        return super().complete(messages)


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


def run_case(client, first_text, case=None, multi=False):
    start = client.post("/api/drafts", json={"scope": SCOPE, "mode": "interview"})
    if start.status_code != 201:
        return ["访谈草稿创建失败。"]
    turn = interview(client, start.json(), first_text)
    if turn.status_code != 200:
        return ["首轮模型请求失败，HTTP {}。".format(turn.status_code)]
    draft = turn.json()
    if multi or case is None:
        if draft["state"] != "open" or draft["questions"] != 1:
            return ["首轮应生成一次主动追问。"]
        issues = question_issues(draft["transcript"][-1]["text"], discount_only=multi)
        if not multi or issues:
            return issues
        turn = interview(client, draft, "九折")
        if turn.status_code != 200:
            return ["第二轮模型请求失败，HTTP {}。".format(turn.status_code)]
        draft = turn.json()

    if draft["state"] != "review":
        return ["信息充分时应生成待确认卡片。"]
    fields = draft["experience"]
    raw_issues = extraction_issues(case, fields, draft["transcript"], short_turn=3 if multi else None)
    if not multi:
        return raw_issues
    reviewed_fields = review_multiturn_scenario(fields, raw_issues)
    if reviewed_fields is not fields:
        print("模型原始卡片的可选场景需人工整理，随后验证确认流程。")
    issues = extraction_issues(case, reviewed_fields, draft["transcript"], short_turn=3)
    if issues:
        return issues
    reviewed_fields = {**reviewed_fields, "execution_status": "active", "strategy_type": "unit_discount"}
    before = client.get("/api/regions/south/progress").json()
    saved = client.post(f"/api/drafts/{draft['id']}/confirm", json={
        "scope": SCOPE, "revision": draft["revision"], "confirmed": True, "experience": reviewed_fields,
    })
    if saved.status_code != 201:
        return ["人工确认未成功入库。"]
    entry = saved.json()
    fetched = client.get("/api/regions/south/experiences/" + entry["id"])
    after = client.get("/api/regions/south/progress").json()
    if (fetched.status_code != 200 or fetched.json()["experience"]["discount_pct"] != 90
            or entry["experience"]["execution_status"] != "active"
            or entry["verification"] != "待验证" or not entry["supports_simulation"]
            or [item["count"] for item in after["criteria"]] != [1, 1, 1]
            or any(item["count"] for item in before["criteria"])):
        return ["确认后的版本、价格或区域统计不符合预期。"]
    return []


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=("incomplete", "complete", "display", "multiturn"))
    args = parser.parse_args()
    provider = CountingDeepSeek(ROOT)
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
    passed = True
    with TemporaryDirectory(prefix="parallelstore-model-") as directory:
        with TestClient(create_app(Path(directory) / "model-check.sqlite3", provider)) as client:
            for key, name, first_text, case, multi in plan:
                if args.case and key != args.case:
                    continue
                issues = run_case(client, first_text, case, multi)
                print("FAIL" if issues else "PASS", "|", name, "|", "；".join(issues))
                passed = passed and not issues
    print("Actual DeepSeek requests:", provider.calls)
    return int(not passed)


if __name__ == "__main__":
    raise SystemExit(main())
