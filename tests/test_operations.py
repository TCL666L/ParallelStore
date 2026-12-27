import json

import pytest

from backend.db import Database
from backend.seed import initialize_simulation_demo
from scripts.deepseek_check import MULTI, extraction_issues
from test_deepseek_check import full_price_card
from test_experiences import BJ, M1, confirm, progress, record, start, submit, system

REGIONAL = {**BJ, "role": "regional"}
POLICY = {"experience_id": "PS-BJ-001", "version": 1, "uplift": 20}
SECOND = {"experience_id": "PS-BJ-003", "version": 1, "uplift": 20}
BASE = {"product": "羽绒服", "days": 7, "original_price": 200, "unit_cost": 120, "stock": 100, "baseline_sales": 50}


def request(policies=None, *, goal="profit", parameters=None):
    return {"goal": goal, "demand": "", "parameters": {**BASE, **(parameters or {})},
            "strategies": [POLICY.copy()] if policies is None else policies}


def operation(client, name="preview", payload=None, scope=REGIONAL):
    return client.post("/api/operations/" + name, json={"scope": scope, "simulation": payload or request()})


@pytest.fixture
def north(system):
    client, fake, path = system
    assert initialize_simulation_demo(Database(path)) == 1
    assert initialize_simulation_demo(Database(path)) == 0
    return client, fake, path


def test_nine_fold_reference_and_sensitivity(north):
    client, _, _ = north
    response = operation(client, payload=request([POLICY, SECOND]))
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    base, promo, other = result["stores"]
    assert (base["revenue"], base["gross_profit"], base["remaining"]) == (10000, 4000, 50)
    assert (promo["price"], promo["sales"], promo["revenue"], promo["gross_profit"], promo["remaining"]) == (180, 60, 10800, 3600, 40)
    assert promo["delta"]["revenue"] == 800 and promo["delta"]["gross_profit"] == -400
    assert promo["threshold"] == {"state": "reachable", "units": 67, "uplift": 34.0}
    assert promo["source"]["id"] == "PS-BJ-001" and other["source"]["discount_pct"] == 85
    curve = result["sensitivity"]["series"][0]["points"]
    assert any(point["uplift"] == 34 and point["sales"] == 67 and point["gross_profit"] == 4020 for point in curve)
    assert curve[-1]["sales"] == 100 and curve[-1]["gross_profit"] == 6000
    assert result["sensitivity"]["inventory_cap_at"] == 99
    assert result["ranked"][0] == "baseline"
    assert operation(client, payload=request(goal="revenue")).json()["result"]["ranked"][0] == "PS-BJ-001@1"


def test_fixed_markdown_and_decimal_half_up(north):
    client, _, _ = north
    east = {"region": "east", "store_id": "ec-xujiahui", "manager_id": "m-shennan", "role": "regional"}
    candidate = {"experience_id": "PS-EC-001", "version": 1, "uplift": 50}
    payload = request([candidate], parameters={"product": "通勤风衣", "original_price": "50.01", "unit_cost": "10.01", "baseline_sales": 3})
    response = operation(client, payload=payload, scope=east)
    assert response.status_code == 200, response.text
    item = response.json()["result"]["stores"][1]
    assert (item["price"], item["sales"], item["revenue"], item["gross_profit"]) == (20.01, 5, 100.05, 50)
    rounded = operation(client, payload=request(parameters={"original_price": "100.05"}))
    assert rounded.json()["result"]["stores"][1]["price"] == 90.05


@pytest.mark.parametrize("params,expected", [
    ({"stock": 0, "baseline_sales": 0}, "zero_target"),
    ({"baseline_sales": 0}, "zero_target"),
    ({"unit_cost": 210}, "negative_baseline"),
    ({"unit_cost": 185}, "nonpositive_unit_profit"),
    ({"stock": 55}, "insufficient_stock"),
])
def test_profit_boundaries(north, params, expected):
    client, _, _ = north
    result = operation(client, payload=request(parameters=params))
    assert result.status_code == 200
    data = result.json()["result"]
    other = data["stores"][1]
    assert other["threshold"]["state"] == expected
    assert other["sales"] <= request(parameters=params)["parameters"]["stock"]
    assert "NaN" not in result.text and "Infinity" not in result.text
    if expected == "zero_target":
        assert other["margin"] is None and other["revenue"] == 0


@pytest.mark.parametrize("params", [{"stock": -1}, {"days": 0}, {"original_price": "NaN"}, {"unit_cost": "5.555"}])
def test_invalid_params_are_rejected(north, params):
    client, _, _ = north
    assert operation(client, payload=request(parameters=params)).status_code == 422


def test_bad_discount_requests_and_wrong_region(north):
    client, _, _ = north
    assert operation(client, payload=request([{**POLICY, "uplift": 151}])).status_code == 422
    assert operation(client, payload=request([POLICY, POLICY])).status_code == 422
    assert operation(client, payload=request([{**POLICY, "experience_id": "PS-EC-001"}])).status_code == 404
    assert operation(client, scope=M1).status_code == 409
    assert client.get("/api/regions/south/strategies").status_code == 409
    east = {"region": "east", "store_id": "ec-xujiahui", "manager_id": "m-shennan", "role": "regional"}
    assert operation(client, payload=request([{**POLICY, "experience_id": "PS-EC-001"}],
                                            parameters={"product": "通勤风衣", "original_price": 20}), scope=east).status_code == 422


@pytest.mark.parametrize("field,text", [
    ("action", "满两件打九折"),
    ("action", "满300元打九折"),
    ("action", "外套两件九折"),
    ("action", "订单满500元享九折"),
    ("scenario", "购买两件才参加"),
    ("limitations", "仅买两件才打九折"),
    ("scenario", "顾客需购买多件才适用"),
    ("limitations", "限满额优惠"),
])
def test_purchase_conditions_never_become_unit_offer(system, field, text):
    client, _, _ = system
    fields = {"action": "外套打九折", field: text}
    saved = confirm(client, start(client), record(discount_pct=90, strategy_type="unit_discount", **fields))
    assert saved.status_code == 201, saved.text
    assert not saved.json()["supports_simulation"] and "购买条件" in saved.json()["simulation_reason"]
    assert progress(client) == (False, [2, 2, 0])


def test_original_price_exclusion_scope_and_payable_percentage(system):
    client, _, _ = system
    refused = confirm(client, start(client), record(action="新品不打折", discount_pct=90))
    assert refused.status_code == 422
    for action in ("按原价的90%出售", "旧款外套打九折，新品不参加"):
        passed = confirm(client, start(client), record(action=action, discount_pct=90))
        assert passed.status_code == 201 and passed.json()["supports_simulation"]


def test_restored_original_price_in_supplement_blocks_active(system):
    client, _, _ = system
    draft = start(client)
    passed = submit(client, draft, "confirm", confirmed=True, note="这款已恢复原价。",
                    experience=record(discount_pct=90, execution_status="active", strategy_type="unit_discount"))
    assert passed.status_code == 422 and "恢复原价" in passed.json()["detail"]
    assert progress(client) == (False, [1, 1, 0])


def test_declared_complex_and_legacy_type_gate(system):
    client, _, path = system
    complex_card = confirm(client, start(client), record(discount_pct=90, strategy_type="threshold")).json()
    assert complex_card["experience"]["strategy_type"] == "threshold" and not complex_card["supports_simulation"]
    valid = confirm(client, start(client), record(discount_pct=90)).json()
    old = valid["experience"]
    old.pop("strategy_type")
    database = Database(path)
    with database.connect(write=True) as db:
        db.execute("DELETE FROM initialization WHERE name='stage02_2_price_eligibility'")
        db.execute("UPDATE experience_versions SET data=? WHERE experience_id=?", (json.dumps(old), valid["id"]))
    database.initialize()
    detail = client.get("/api/regions/south/experiences/" + valid["id"]).json()
    assert detail["experience"] == old and not detail["supports_simulation"]
    assert "确认" in detail["simulation_reason"]


def test_candidates_and_server_share_eligibility(north):
    client, _, _ = north
    excluded = confirm(client, start(client, BJ), record(discount_pct=90, action="满300元打九折"), BJ).json()
    found = client.get("/api/regions/beijing/strategies", params={"demand": "希望消化羽绒服库存", "goal": "inventory"}).json()
    assert {item["id"] for item in found if item["matched"]} == {"PS-BJ-001", "PS-BJ-003"}
    assert excluded["id"] not in [item["id"] for item in found]
    assert operation(client, payload=request([{"experience_id": excluded["id"], "version": 1, "uplift": 20}])).status_code == 422
    unmatched = client.get("/api/regions/beijing/strategies", params={"product": "雨靴"}).json()
    assert unmatched and not any(item["matched"] for item in unmatched)


def test_saved_snapshot_duplicates_and_version_trace(north):
    client, _, _ = north
    saved = operation(client, "save")
    assert saved.status_code == 200, saved.text
    first = saved.json()
    repeated = operation(client, "save").json()
    assert first["id"] == repeated["id"] and repeated["duplicate"]
    assert client.get("/api/regions/east/simulations/" + first["id"]).status_code == 404
    edit = client.post("/api/experiences/PS-BJ-001/edit", json=BJ).json()
    data = edit["experience"]
    data["action"] = "羽绒服按原价的85%出售"
    data["discount_pct"] = 85
    assert confirm(client, edit, data, BJ).status_code == 201
    assert operation(client, "save").status_code == 409
    historical = client.get("/api/regions/beijing/simulations/" + first["id"]).json()
    assert historical["result"]["stores"][1]["source"]["version"] == 1
    assert historical["result"]["stores"][1]["gross_profit"] == 3600
    assert operation(client, payload=request([{**POLICY, "version": 2}])).json()["result"]["stores"][1]["price"] == 170
    scoreboard = client.get("/api/regions/beijing/contributions").json()["contributors"]
    assert sum(person["adopted"] for person in scoreboard) == 1


def pilot(client, sim, key="PS-BJ-001@1", start_day="2026-01-01"):
    trial = {"simulation_id": sim, "strategy_key": key, "store_id": "bj-wangjing",
             "start": start_day, "end": "2026-01-07"}
    return client.post("/api/pilots", json={"scope": REGIONAL, "trial": trial})


def post_trial(client, path, **fields):
    route = path.rsplit("/", 1)[-1]
    section = {"outcome": "result", "review": "decision"}
    body = {"scope": REGIONAL, section[route]: fields} if route in section else REGIONAL
    return client.post(path, json=body)


def test_pilot_manual_review_attribution_and_duplicate_nomination(north):
    client, _, _ = north
    assert operation(client, "save", scope=BJ).status_code == 403
    sim = operation(client, "save").json()["id"]
    assert pilot(client, sim, "baseline").status_code == 422
    first = pilot(client, sim).json()
    assert pilot(client, sim).json()["id"] == first["id"]
    path = "/api/pilots/" + first["id"]
    assert post_trial(client, path + "/nominate").status_code == 422
    assert post_trial(client, path + "/review", state="effective", note="核对了对照条件").status_code == 422
    feedback = post_trial(client, path + "/outcome", control_profit=4000, trial_profit=4750,
                          extra_cost=100, return_impact=70, other_factors="天气相近")
    assert feedback.json()["net_benefit"] == 580
    assert post_trial(client, path + "/nominate").status_code == 422
    assert post_trial(client, path + "/review", state="effective", note="对照期可比").json()["eligible"]
    assert not post_trial(client, path + "/nominate").json()["duplicate"]
    assert post_trial(client, path + "/nominate").json()["duplicate"]
    overview = client.get("/api/regions/beijing/contributions").json()
    assert len(overview["trials"]) == 1 and overview["trials"][0]["is_demo"]
    contributor = next(item for item in overview["contributors"] if item["id"] == "bj-xidan")
    assert [contributor[key] for key in ("adopted", "pilots", "effective", "nominations")] == [1, 1, 1, 1]


@pytest.mark.parametrize("state,trial_profit", [("effective", 4100), ("ineffective", 4500), ("insufficient", 4500)])
def test_ineligible_outcome_never_nominates(north, state, trial_profit):
    client, _, _ = north
    sim = operation(client, "save").json()["id"]
    path = "/api/pilots/" + pilot(client, sim).json()["id"]
    assert post_trial(client, path + "/outcome", control_profit=4000, trial_profit=trial_profit,
                      extra_cost=100, return_impact=10).status_code == 200
    assert post_trial(client, path + "/review", state=state, note="复核了门店活动").status_code == 200
    assert post_trial(client, path + "/nominate").status_code == 422


def explanation(key="PS-BJ-001@1", profit="down", summary="原价组毛利润更高，优先保住商品毛利。"):
    return {"recommendation_key": "baseline", "summary": summary,
            "scenarios": [{"key": key, "revenue_change": "up", "profit_change": profit,
                           "tradeoff": "销量放大销售额，单件毛利减少。", "risk": "实际客流响应尚未验证。",
                           "trial": "小范围试点并比较同类门店。"}]}


@pytest.mark.parametrize("raw", ["garbage", explanation(key="UNKNOWN@4"), explanation(profit="up"),
                                 explanation(summary="销售额提升20%且没有风险。")])
def test_ai_analysis_rejects_bad_structure_claim_or_source(north, raw):
    client, model, _ = north
    model.responses = [raw]
    assert operation(client, "analyze").status_code == 502
    assert operation(client).json()["result"]["stores"][1]["revenue"] == 10800


def test_analysis_bound_to_parameters_and_saved_snapshot(north):
    client, model, _ = north
    model.responses = [explanation()]
    generated = operation(client, "analyze")
    assert generated.status_code == 200, generated.text
    assert len(model.calls) == 1
    different = request([{**POLICY, "uplift": 30}])
    next_record = operation(client, "save", different).json()
    assert next_record["analysis"] is None
    assert operation(client, "save").json()["analysis"] == generated.json()["analysis"]
    assert len(model.calls) == 1


@pytest.mark.parametrize("status", ["cancelled", None])
def test_original_ai_status_error_cannot_pass_extraction_grader(status):
    card = {**full_price_card(), "execution_status": status}
    transcript = [{"role": "manager", "text": MULTI.sample}]
    assert "AI 原始执行状态与明确原文不符。" in extraction_issues(MULTI, card, transcript)
