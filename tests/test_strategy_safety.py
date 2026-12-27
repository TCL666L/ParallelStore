
import json

import pytest

from backend.db import Database
from backend.evidence import simulation_exclusion
from backend.models import Experience
from test_experiences import confirm, progress, record, start, submit, system
from test_operations import explanation, north, operation, request


@pytest.mark.parametrize("field,text,code", [
    ("trigger", "每单至少两件", 201),
    ("scenario", "消费满300", 201),
    ("limitations", "满300才可使用", 201),
    ("action", "外套两件及以上打九折", 201),
    ("title", "活动已结束", 422),
    ("scenario", "该优惠已经失效", 422),
    ("limitations", "促销已到期", 422),
    ("trigger", "订单需满五百", 201),
    ("title", "外套4件以上享九折", 201),
    ("trigger", "每单购买至少3件", 201),
    ("scenario", "满三百即可立减", 201),
    ("limitations", "买三送一", 201),
    ("scenario", "阶梯优惠", 201),
])
def test_purchase_conditions_and_expired_strategies_are_not_current_unit_prices(system, field, text, code):
    client, _, _ = system
    draft = start(client)
    experience = record(discount_pct=90, **{field: text})
    reply = confirm(client, draft, experience)
    assert reply.status_code == code, reply.text
    if code == 422:
        assert "复核执行状态" in reply.json()["detail"]
        saved = confirm(client, draft, {**experience, "execution_status": "cancelled"})
        assert saved.status_code == 201, saved.text
    else:
        saved = reply
    assert saved.json()["supports_simulation"] is False and saved.json()["simulation_reason"]
    assert not progress(client)[0]


@pytest.mark.parametrize("trigger", [
    "换季库存满100件才打九折", "连日销量达到两件才调整陈列", "库存满三百",
    "日销少于两件，库存至少100件",
])
def test_inventory_and_sales_are_not_purchase_thresholds(system, trigger):
    client, _, _ = system
    saved = confirm(client, start(client), record(discount_pct=90, trigger=trigger))
    assert saved.status_code == 201 and saved.json()["supports_simulation"]
    assert progress(client)[0]


@pytest.mark.parametrize("role,note,text", [
    ("manager", False, "每单至少两件"),
    ("note", True, "消费满300"),
    ("note", True, "满300才可使用"),
    ("manager", False, "促销活动已结束"),
])
def test_source_passages_count_even_if_the_card_omits_them(role, note, text):
    experience = Experience.model_validate(record(discount_pct=90, execution_status="active",
                                                  strategy_type="unit_discount"))
    transcript = [{"role": role, "text": text, "manager_supplement": note}]
    assert simulation_exclusion(experience, transcript, "manual")
    assert simulation_exclusion(experience, transcript, "ai")


@pytest.mark.parametrize("product,demand,expected", [
    ("新品羽绒服", "", False),
    ("羽绒服", "只处理旧款，新品不参与", True),
    ("非断码旧款羽绒服", "", True),
    ("断码羽绒服", "", False),
    ("牛仔裤", "", False),
    ("羽绒服", "排除新款及断码款不参加", True),
    ("新品羽绒服", "只处理旧款，新品不参与", False),
    ("羽绒服", "只处理旧款，新品不参与；断码羽绒服也要折扣", False),
])
def test_current_target_and_excluded_items_agree_in_candidates_and_operations(north, product, demand, expected):
    client, model, _ = north
    candidates = client.get("/api/regions/beijing/strategies", params={"product": product, "demand": demand}).json()
    assert next(item for item in candidates if item["id"] == "PS-BJ-001")["matched"] is expected
    payload = request(parameters={"product": product})
    payload["demand"] = demand
    if expected:
        assert operation(client, payload=payload).status_code == 200
    else:
        for action in ("preview", "analyze", "save"):
            blocked = operation(client, action, payload)
            assert blocked.status_code == 422 and "探索风险" in blocked.json()["detail"]
        assert not model.calls
        payload["strategies"][0]["exploration_confirmed"] = True
        assert operation(client, "save", payload).json()["result"]["stores"][1]["source"]["exploration_risk"]


BAD_ADVICE = ("本次模拟销售额下跌，毛利润反而上升。", "实际经营已经盈利。",
              "方案一定赚钱，无需复核。", "营业额减少，毛利增加。")


@pytest.mark.parametrize("text", BAD_ADVICE)
@pytest.mark.parametrize("field", ["risk", "assumption", "trial", "tradeoff", "summary"])
def test_factual_pollution_in_any_advice_field_never_saves(north, field, text):
    client, model, _ = north
    output = explanation()
    target = output if field == "summary" else output["scenarios"][0]
    target[field] = text
    model.responses = [output]
    assert operation(client, "analyze").status_code == 502
    saved = operation(client, "save").json()
    assert saved["analysis"] is None
    assert saved["result"]["stores"][1]["revenue"] == 10800


def test_qualified_risk_still_works_and_is_sanitized_for_historical_reads(north):
    client, model, path = north
    scenario = {"key": "PS-BJ-001", "risk": "若客流不足，可能存在毛利受损风险。",
                "assumption": "顾客对促销的响应仍需验证。",
                "trial": "建议选择同类门店进行小范围对照试点。"}
    source = {"scenarios": [scenario]}
    model.responses = [source]
    analyzed = operation(client, "analyze").json()["analysis"]
    assert analyzed == {"scenarios": [{**scenario, "key": "PS-BJ-001@1"}]}
    saved = operation(client, "save").json()
    route = "/api/regions/beijing/simulations/" + saved["id"]
    assert client.get(route).json()["analysis"] == analyzed
    bad = json.dumps({"scenarios": [{**scenario, "assumption": "实际经营已经盈利。"}]}, ensure_ascii=False)
    database = Database(path)
    with database.connect(write=True) as db:
        db.execute("UPDATE simulations SET analysis=? WHERE id=?", (bad, saved["id"]))
    historical = client.get(route).json()
    assert historical["analysis"] is None
    assert historical["result"]["stores"][1]["gross_profit"] == 3600
    with database.connect() as db:
        assert db.execute("SELECT analysis FROM simulations WHERE id=?", (saved["id"],)).fetchone()[0] == bad


@pytest.mark.parametrize("bad_keys", [("PS-BJ-001", "PS-BJ-001@1"), ("PS-BJ-001@2", "PS-BJ-003@1"),
                                      ("PS-BJ-001@1", "PS-BJ-999"), ("PS-BJ-001", "PS-BJ-003")])
def test_sources_in_two_scenarios_must_bind_once_to_each_version(north, bad_keys):
    client, model, _ = north
    payload = request()
    payload["strategies"].append({"experience_id": "PS-BJ-003", "version": 1, "uplift": 20})
    model.responses = [{"scenarios": [{"key": key, "risk": "顾客响应有待验证。",
                                      "trial": "选择同类型门店做对照。"} for key in bad_keys]}]
    answer = operation(client, "analyze", payload)
    if bad_keys == ("PS-BJ-001", "PS-BJ-003"):
        assert answer.status_code == 200
        assert [item["key"] for item in answer.json()["analysis"]["scenarios"]] == ["PS-BJ-001@1", "PS-BJ-003@1"]
    else:
        assert answer.status_code == 502


def test_old_db_recheck_only_changes_derived_flags_and_keeps_snapshot(north):
    client, _, path = north
    saved = operation(client, "save").json()
    database = Database(path)
    with database.connect(write=True) as db:
        old = db.execute("SELECT data FROM experience_versions WHERE experience_id='PS-BJ-001'").fetchone()[0]
        old = json.dumps({**json.loads(old), "trigger": "每单至少两件"}, ensure_ascii=False)
        db.execute("UPDATE experience_versions SET data=? WHERE experience_id='PS-BJ-001'", (old,))
        db.execute("DELETE FROM initialization WHERE name='stage02_2_price_eligibility'")
        originals = tuple(db.execute("SELECT data, transcript, version, provenance, updated_at FROM experience_versions "
                                     "WHERE experience_id='PS-BJ-001'").fetchone())
        original_snapshot = tuple(db.execute("SELECT * FROM simulations WHERE id=?", (saved["id"],)).fetchone())
    for _ in range(2):
        database.initialize()
        with database.connect() as db:
            row = db.execute("SELECT data, transcript, version, provenance, updated_at, supports_simulation FROM "
                             "experience_versions WHERE experience_id='PS-BJ-001'").fetchone()
            assert tuple(row) == (*originals, 0)
            assert tuple(db.execute("SELECT * FROM simulations WHERE id=?", (saved["id"],)).fetchone()) == original_snapshot
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert not any(item["id"] == "PS-BJ-001" for item in client.get(
        "/api/regions/beijing/strategies", params={"product": "羽绒服"}).json())
    for action in ("preview", "analyze", "save"):
        assert operation(client, action).status_code == 422
    historical = client.get("/api/regions/beijing/simulations/" + saved["id"]).json()
    assert historical["result"] == saved["result"]
