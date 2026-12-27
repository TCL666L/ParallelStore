import json

import pytest

from backend.db import Database
from test_experiences import confirm, extracted, progress, record, start, submit, system


def quoted_card(source, field, value, action="调整外套促销", turn=1, first=None, **fields):
    ref = [{"turn": turn, "quote": source}]
    return record(action=action, **{field: value}, **fields, evidence={
        "title": [{"turn": 1, "quote": first or source}],
        "category": [{"turn": 1, "quote": first or source}],
        "action": [{"turn": 1, "quote": first or source}],
        field: ref,
        **({"outcome": ref} if "outcome" in fields else {}),
    })


def ai_draft(client, model, source, card):
    model.responses = [extracted(card)]
    return submit(client, start(client, mode="interview"), "interview",
                  operation="reply", message=source).json()


@pytest.mark.parametrize("source,field,value", [
    ("这次没给外套打九折。", "discount_pct", 90),
    ("我不想给羽绒服打九折。", "discount_pct", 90),
    ("商场要求打九折，我们没有执行。", "discount_pct", 90),
    ("外套打九折，后来改为八折。", "discount_pct", 90),
    ("这次给外套打十折。", "discount_pct", 10),
    ("原先给针织衫打8.5折，活动后来取消了。", "discount_pct", 85),
    ("下个月计划给外套打八五折。", "discount_pct", 85),
    ("羽绒服打九折，棉服打八折。", "discount_pct", 90),
    ("门店考虑给库存外套直接降价30元。", "markdown_amount", 30),
    ("给旧款外套打10折。", "discount_pct", 10),
], ids=["negated", "unwilling", "not-executed", "superseded", "ten-fold",
        "cancelled", "planned", "ambiguous", "planned-amount", "ascii-ten-fold"])
def test_invalid_transcript_prices_cannot_unlock(system, source, field, value):
    client, fake, _ = system
    ready = ai_draft(client, fake, source, quoted_card(source, field, value))
    assert ready["issues"] and "复核" in " ".join(ready["issues"])
    assert confirm(client, ready, ready["experience"]).status_code == 422
    assert progress(client) == (False, [1, 1, 0])


@pytest.mark.parametrize("source,quote,field,value", [
    ("我们给外套打九折。", "我们给外套打九折", "discount_pct", 90),
    ("我给外套打八五折。", "我给外套打八五折", "discount_pct", 85),
    ("给旧款打8.5折。", "给旧款打8.5折", "discount_pct", 85),
    ("外套每件直降30元。", "外套每件直降30元", "markdown_amount", 30),
    ("外套打九折，后来改为八折。", "后来改为八折", "discount_pct", 80),
], ids=["nine", "eight-five", "decimal-fold", "markdown", "confirmed-revision"])
def test_explicit_and_final_prices_can_unlock(system, source, quote, field, value):
    client, fake, _ = system
    card = quoted_card(quote, field, value, first=source)
    ready = ai_draft(client, fake, source, card)
    assert ready["issues"] == []
    saved = confirm(client, ready, ready["experience"])
    assert saved.status_code == 201 and saved.json()["supports_simulation"]
    assert progress(client) == (True, [2, 2, 1])


@pytest.mark.parametrize("answer,question,field,value,valid", [
    ("九折。", "当时打的是几折？", "discount_pct", 90, True),
    ("八五折。", "当时打的是几折？", "discount_pct", 85, True),
    ("8.5折。", "当时打的是几折？", "discount_pct", 85, True),
    ("降价30元。", "当时每件降价多少？", "markdown_amount", 30, True),
    ("九折。", "当时库存一共有多少件？", "discount_pct", 90, False),
    ("没打九折。", "当时打的是几折？", "discount_pct", 90, False),
    ("九十。", "当时打的是几折？", "discount_pct", 90, False),
    ("九折或八五折。", "当时打的是几折？", "discount_pct", 90, False),
], ids=["nine", "eight-five", "decimal-fold", "amount",
        "unrelated-question", "negated", "no-price-unit", "conflicting"])
def test_short_multiturn_prices_require_matching_context(system, answer, question, field, value, valid):
    client, fake, _ = system
    first = "去年冬天羽绒服卖不动，做了促销。"
    card = quoted_card(answer, field, value, turn=3, first=first, product="羽绒服")
    card["evidence"]["product"] = [{"turn": 1, "quote": first}]
    fake.responses = [{"action": "ask", "question": question}, extracted(card)]
    active = submit(client, start(client, mode="interview"), "interview", operation="reply", message=first).json()
    ready = submit(client, active, "interview", operation="reply", message=answer).json()
    response = confirm(client, ready, ready["experience"])
    assert response.status_code == (201 if valid else 422), response.text
    assert bool(ready["issues"]) is not valid
    assert progress(client)[0] is valid


@pytest.mark.parametrize("price,expected", [
    ({"discount_pct": 85}, "经营动作"),
    ({"discount_pct": 90, "markdown_amount": 30}, "二选一"),
    ({"markdown_amount": 30}, "经营动作"),
], ids=["wrong-discount", "dual-strategy", "wrong-strategy"])
def test_manual_price_conflict_stays_locked(system, price, expected):
    client, _, _ = system
    active = start(client)
    invalid = confirm(client, active, record(action="外套打九折", **price))
    assert invalid.status_code == 422 and expected in invalid.json()["detail"]
    assert progress(client) == (False, [1, 1, 0])
    response = confirm(client, active, record(action="外套打九折", discount_pct=90))
    assert response.status_code == 201 and response.json()["supports_simulation"]
    assert progress(client) == (True, [2, 2, 1])


def test_ai_action_must_match_even_with_grounded_price(system):
    client, fake, _ = system
    source = "雨天给外套打九折，后来改为八折。"
    card = quoted_card("后来改为八折", "discount_pct", 80, action="雨天给外套打九折", first=source)
    ready = ai_draft(client, fake, source, card)
    assert any("经营动作" in issue for issue in ready["issues"])
    assert confirm(client, ready, ready["experience"]).status_code == 422
    assert progress(client) == (False, [1, 1, 0])


@pytest.mark.parametrize("outcome", ["销售额破万", "毛利翻了一番", "营业额超过三万元", "转化率提升两成",
                                    "销量较之前显著提升", "成交超过数百单", "销量涨了百分之三十"])
def test_hallucinated_results_with_genuine_quotes_stay_blocked(system, outcome):
    client, fake, _ = system
    source = "外套打九折，效果不错。"
    ready = ai_draft(client, fake, source, quoted_card(source, "discount_pct", 90, outcome=outcome))
    assert any("经营结果" in issue for issue in ready["issues"])
    assert confirm(client, ready, ready["experience"]).status_code == 422
    assert progress(client) == (False, [1, 1, 0])


@pytest.mark.parametrize("outcome", ["效果不错", "销售额突破一万元", "周末成交翻了一番"])
def test_supported_store_result_is_preserved(system, outcome):
    client, fake, _ = system
    source = "外套打九折，" + outcome + "。"
    ready = ai_draft(client, fake, source, quoted_card(source, "discount_pct", 90, outcome=outcome))
    assert ready["issues"] == []
    assert confirm(client, ready, ready["experience"]).status_code == 201


def test_unpriced_manual_experience_can_be_saved_without_unlocking(system):
    client, _, _ = system
    result = confirm(client, start(client), record(action="外套打九折，后来取消促销。", execution_status="cancelled"))
    assert result.status_code == 201 and not result.json()["supports_simulation"]
    assert progress(client) == (False, [2, 2, 0])


@pytest.mark.parametrize("action", ["外套降价30%", "外套打八折至九折"])
def test_unparsed_or_range_price_requires_review(system, action):
    client, _, _ = system
    result = confirm(client, start(client), record(action=action, discount_pct=80))
    assert result.status_code == 422 and "经营动作" in result.json()["detail"]
    assert progress(client) == (False, [1, 1, 0])


@pytest.mark.parametrize("provenance", ["manual", "ai"])
def test_startup_rechecks_legacy_price_flags_without_overwriting_versions(system, provenance):
    client, _, path = system
    saved = confirm(client, start(client), record(discount_pct=90)).json()
    assert progress(client) == (True, [2, 2, 1])

    database = Database(path)
    legacy_data = saved["experience"]
    legacy_transcript = saved["transcript"]
    if provenance == "manual":
        legacy_data["markdown_amount"] = 30
    else:
        message = "店长没有给外套打九折。"
        legacy_transcript = [{"role": "manager", "text": message}]
        legacy_data["evidence"]["discount_pct"] = [{"turn": 1, "quote": message}]
    with database.connect(write=True) as db:
        db.execute("DELETE FROM initialization WHERE name='stage02_2_price_eligibility'")
        db.execute("UPDATE experience_versions SET data=?,transcript=?,provenance=? WHERE experience_id=?",
                   (json.dumps(legacy_data), json.dumps(legacy_transcript), provenance, saved["id"]))

    database.initialize()
    database.initialize()
    detail = client.get("/api/regions/south/experiences/" + saved["id"]).json()
    assert detail["experience"] == legacy_data and detail["transcript"] == legacy_transcript
    assert detail["version"] == 1 and detail["verification"] == "待验证"
    assert detail["supports_simulation"] is False
    assert progress(client) == (False, [2, 2, 0])
    assert progress(client, "beijing") == (True, [2, 2, 1])


@pytest.mark.parametrize("action,valid", [("给羽绒服打九折", True), ("库存超过200件就给羽绒服打九折", False)])
def test_short_answer_can_support_action_but_not_new_inventory_numbers(system, action, valid):
    client, fake, _ = system
    first, answer = "去年冬天羽绒服卖不动，做了促销。", "九折"
    card = quoted_card(answer, "discount_pct", 90, action=action, turn=3, first=first)
    fake.responses = [{"action": "ask", "question": "当时打的是几折？"}, extracted(card)]
    active = submit(client, start(client, mode="interview"), "interview", operation="reply", message=first).json()
    ready = submit(client, active, "interview", operation="reply", message=answer).json()
    saved = confirm(client, ready, ready["experience"])
    assert saved.status_code == (201 if valid else 422), saved.text
    assert progress(client)[0] is valid


@pytest.mark.parametrize("title,valid", [("滞销厚羽绒服九折促销", True), ("销量翻番的羽绒服九折促销", False)])
def test_title_can_reuse_verified_price_but_not_add_other_numbers(system, title, valid):
    client, fake, _ = system
    text = "去年冬天厚羽绒服滞销。给厚羽绒服打九折。"
    card = quoted_card("给厚羽绒服打九折", "discount_pct", 90, first=text)
    card["title"] = title
    card["evidence"]["title"] = [{"turn": 1, "quote": "去年冬天厚羽绒服滞销"}]
    ready = ai_draft(client, fake, text, card)
    saved = confirm(client, ready, ready["experience"])
    assert saved.status_code == (201 if valid else 422), saved.text
    assert progress(client)[0] is valid


@pytest.mark.parametrize("trigger,valid", [("库存超过一百件", True), ("库存低于一百件", False)])
def test_trigger_keeps_original_threshold_without_repeating_the_action(system, trigger, valid):
    client, fake, _ = system
    source = "库存超过一百件才做促销。给厚羽绒服打九折。"
    card = quoted_card("给厚羽绒服打九折", "discount_pct", 90, first=source)
    card["trigger"] = trigger
    card["evidence"]["trigger"] = [{"turn": 1, "quote": "库存超过一百件才做促销"}]
    ready = ai_draft(client, fake, source, card)
    saved = confirm(client, ready, ready["experience"])
    assert saved.status_code == (201 if valid else 422), saved.text
    assert progress(client)[0] is valid
