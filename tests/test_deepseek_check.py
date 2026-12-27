import pytest

from scripts.deepseek_check import COMPLETE, DISPLAY, extraction_issues, question_issues, review_multiturn_scenario


def transcript(case):
    return [{"role": "manager", "text": case.sample}]


@pytest.mark.parametrize("case,partial", [
    (COMPLETE, {"category": "价格促销", "discount_pct": 90}),
    (DISPLAY, {"category": "商品陈列"}),
], ids=["category-and-price-only", "category-only"])
def test_real_acceptance_rejects_partial_cards(case, partial):
    fields = {**partial, "title": None, "product": None, "action": None, "outcome": None}
    fields["evidence"] = {field: [{"turn": 1, "quote": case.sample}] for field in partial}
    assert extraction_issues(case, fields, transcript(case))


def full_price_card():
    parts = {
        "title": ("羽绒服积压促销", "去年冬天厚羽绒服滞销"),
        "category": ("价格促销", "我给厚羽绒服打九折"),
        "product": ("厚羽绒服", "我给厚羽绒服打九折"),
        "trigger": ("连续七天每天销量低于五件且库存超过一百件", "连续七天每天销量低于五件且库存超过一百件"),
        "action": ("我给厚羽绒服打九折", "我给厚羽绒服打九折"),
        "limitations": ("新款不参与", "新品不参加"),
        "outcome": ("顾客试穿意愿更强", "店长观察到顾客更愿意试穿"),
        "discount_pct": (90, "我给厚羽绒服打九折"),
    }
    return {**{key: value for key, (value, _) in parts.items()}, "evidence": {
        key: [{"turn": 1, "quote": quote}] for key, (_, quote) in parts.items()
    }}


def test_real_acceptance_allows_supported_paraphrase_and_missing_unspecified_fields():
    assert extraction_issues(COMPLETE, full_price_card(), transcript(COMPLETE)) == []


@pytest.mark.parametrize("mutation", ["no-evidence", "unrelated-quote", "missing-trigger", "missing-result", "unsupported-quantity"])
def test_real_acceptance_requires_core_facts_and_supporting_evidence(mutation):
    card = full_price_card()
    if mutation == "no-evidence":
        card["evidence"].pop("limitations")
    elif mutation == "unrelated-quote":
        card["evidence"]["outcome"][0]["quote"] = "新品不参加"
    elif mutation == "missing-trigger":
        card.pop("trigger")
        card["evidence"].pop("trigger")
    elif mutation == "missing-result":
        card.pop("outcome")
        card["evidence"].pop("outcome")
    else:
        card["outcome"] = "顾客更愿意试穿，销售额破万"
    assert extraction_issues(COMPLETE, card, transcript(COMPLETE))


def full_display_card():
    values = {
        "title": ("雨天入口陈列", "遇到连续下雨就调整入口陈列"),
        "category": ("商品陈列", "遇到连续下雨就调整入口陈列"),
        "product": ("防泼水外套", "我把防泼水外套放到入口模特上"),
        "trigger": ("连日降雨", "遇到连续下雨就调整入口陈列"),
        "action": ("把防泼水外套摆到入口模特上", "我把防泼水外套放到入口模特上"),
        "limitations": ("天气晴朗时仍采用日常陈列", "晴天仍用常规陈列"),
        "outcome": ("顾客更易注意到面料", "店长观察到顾客更容易看到面料卖点"),
    }
    return {**{key: value for key, (value, _) in values.items()}, "evidence": {
        key: [{"turn": 1, "quote": quote}] for key, (_, quote) in values.items()
    }}


def test_real_acceptance_accepts_non_price_facts_with_no_price():
    assert extraction_issues(DISPLAY, full_display_card(), transcript(DISPLAY)) == []


def test_real_acceptance_rejects_discount_on_non_price_card():
    fields = {**full_display_card(), "discount_pct": 90}
    assert extraction_issues(DISPLAY, fields, transcript(DISPLAY))


@pytest.mark.parametrize("question,discount_only,valid", [
    ("当时具体打了几折？", True, True),
    ("当时打了多少折扣？", True, True),
    ("库存积压到多少件时采用促销？", False, True),
    ("库存积压到多少件时采用促销？", True, False),
    ("这些羽绒服是什么颜色？", False, False),
    ("请再详细说明一下。", False, False),
])
def test_real_acceptance_checks_question_targets_missing_facts(question, discount_only, valid):
    assert bool(question_issues(question, discount_only=discount_only)) is not valid


def test_multiturn_manual_review_clears_only_optional_scenario_issues():
    fields = {**full_price_card(), "scenario": "库存超过一百件"}
    fields["evidence"]["scenario"] = [{"turn": 1, "quote": "新品不参加"}]
    raw = extraction_issues(COMPLETE, fields, transcript(COMPLETE))
    reviewed = review_multiturn_scenario(fields, raw)
    assert reviewed["scenario"] is None and reviewed["discount_pct"] == 90
    assert reviewed["action"] == fields["action"] and "scenario" not in reviewed["evidence"]
    assert extraction_issues(COMPLETE, reviewed, transcript(COMPLETE)) == []
    assert review_multiturn_scenario(fields, raw + ["经营结果缺少样本的关键信息。"]) is fields
