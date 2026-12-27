import json
from decimal import Decimal
from random import Random

import pytest

from backend.ai import ModelError
from backend.db import Database, ProjectError
from backend.seed import OLD_BEIJING_TRIGGER, SAMPLES, correct_beijing_demo, demo_snapshot
from backend.simulation import SimulationInput, simulate
from test_experiences import BJ, confirm, progress, record, start, submit, system
from test_operations import POLICY, explanation, north, operation, request


@pytest.mark.parametrize("field,value", [
    ("action", "外套四件九折"), ("action", "外套满300九折"),
    ("trigger", "单笔消费达到300元"), ("trigger", "订单金额不低于500元"),
    ("limitations", "该活动已取消"), ("scenario", "后来已恢复原价"),
    ("action", "外套移到入口陈列"),
    ("title", "买赠促销"),
    ("scenario", "购物单笔达到800元"),
    ("limitations", "外套五件八折"),
])
def test_original_qualification_cases_refuse_counting(system, field, value):
    client, _, _ = system
    response = confirm(client, start(client), record(discount_pct=90, **{field: value}))
    if field == "scenario" and "原价" in value or field == "limitations" and "已取消" in value:
        assert response.status_code == 422
    else:
        assert response.status_code == 201, response.text
        assert response.json()["supports_simulation"] is False
        assert response.json()["simulation_reason"]
    assert not progress(client)[0]


@pytest.mark.parametrize("trigger,action,price", [
    ("库存超过100件", "外套打九折", {"discount_pct": 90}),
    ("库存超过100件打九折", "外套打九折", {"discount_pct": 90}),
    ("库存满100件", "外套打八五折", {"discount_pct": 85}),
    ("销量低于50件", "按原价的90%出售", {"discount_pct": 90}),
    ("连续七天销量低于50件", "直接降价30元", {"markdown_amount": 30}),
    ("库存超过100件", "旧款打九折，新品不参加", {"discount_pct": 90}),
])
def test_inventory_and_sales_conditions_do_not_become_purchase_thresholds(system, trigger, action, price):
    client, _, _ = system
    saved = confirm(client, start(client), record(trigger=trigger, action=action, **price))
    assert saved.status_code == 201, saved.text
    assert saved.json()["supports_simulation"] and progress(client)[0]


def test_active_supplement_and_cross_field_prices_checked(system):
    client, _, _ = system
    card = record(discount_pct=90, execution_status="active", strategy_type="unit_discount")
    rejected = submit(client, start(client), "confirm", confirmed=True, experience=card, note="后来已恢复原价")
    assert rejected.status_code == 422 and "恢复原价" in rejected.json()["detail"]
    mismatched = confirm(client, start(client), {**card, "scenario": "按八五折执行"}).json()
    assert not mismatched["supports_simulation"]
    list_price = confirm(client, start(client), {**card, "limitations": "该款外套无折扣"}).json()
    assert not list_price["supports_simulation"]



def test_old_manual_flag_is_recomputed_without_rewriting_versions(system):
    client, _, path = system
    payload = confirm(client, start(client), record(discount_pct=90)).json()
    identifier = payload["id"]
    old = {**payload["experience"], "action": "外套四件九折"}
    database = Database(path)
    with database.connect(write=True) as db:
        db.execute("UPDATE experience_versions SET data=? WHERE experience_id=?", (json.dumps(old), identifier))
        db.execute("DELETE FROM initialization WHERE name='stage02_2_price_eligibility'")
    database.initialize()
    view = client.get("/api/regions/south/experiences/" + identifier).json()
    assert view["experience"] == old and not view["supports_simulation"]
    assert not progress(client)[0]


def test_product_and_demand_mismatch_requires_explicit_exploration(north):
    client, model, _ = north
    stale = request(parameters={"product": "牛仔裤"})
    stale["demand"] = "北京羽绒服尾货"
    for action in ("preview", "analyze", "save"):
        reply = operation(client, action, stale)
        assert reply.status_code == 422 and "探索风险" in reply.json()["detail"]
    assert model.calls == []
    stale["strategies"][0]["exploration_confirmed"] = True
    allowed = operation(client, "save", stale)
    assert allowed.status_code == 200
    assert "不匹配" in allowed.json()["result"]["stores"][1]["source"]["exploration_risk"]


@pytest.mark.parametrize("params", [
    {"product": "新品羽绒服"},
    {"product": "羽绒服", "demand": "对新品试用折扣"},
    {"product": "牛仔裤", "demand": "对羽绒服库存做促销"},
])
def test_restricted_or_inconsistent_queries_are_not_recommended(north, params):
    client, _, _ = north
    options = client.get("/api/regions/beijing/strategies", params=params).json()
    assert len(options) == 2 and not any(item["matched"] for item in options)


def test_invalid_inventory_and_precise_cap(north):
    client, _, _ = north
    assert operation(client, payload=request(parameters={"stock": 100, "baseline_sales": 200})).status_code == 422
    assert operation(client, payload=request(parameters={"stock": 0, "baseline_sales": 1})).status_code == 422
    zero = operation(client, payload=request(parameters={"stock": 0, "baseline_sales": 0})).json()["result"]
    assert zero["stores"][1]["margin"] is None and zero["stores"][1]["sell_through"] is None
    before = operation(client, payload=request([{**POLICY, "uplift": "65.83"}], parameters={"baseline_sales": 60})).json()["result"]
    after = operation(client, payload=request([{**POLICY, "uplift": "65.84"}], parameters={"baseline_sales": 60})).json()["result"]
    assert before["sensitivity"]["inventory_cap_at"] == after["sensitivity"]["inventory_cap_at"] == 65.84
    assert before["stores"][1]["sales"] == 99 and after["stores"][1]["sales"] == 100
    points = after["sensitivity"]["series"][0]["points"]
    assert any(point["uplift"] == 65.84 and point["sales"] == 100 for point in points)
    classic = operation(client).json()["result"]
    assert classic["stores"][1]["threshold"]["uplift"] == 34
    assert classic["sensitivity"]["series"][0]["target_at"] == 33
    assert "销售额增加 ¥800" in classic["facts"]["strategies"]["PS-BJ-001@1"]


def test_contradictory_text_and_unverified_output_never_persist(north):
    client, model, path = north
    bad = explanation()
    bad["scenarios"][0]["tradeoff"] = "本次降价后销售额下降，商品毛利润上升。"
    model.responses = [bad]
    assert operation(client, "analyze").status_code == 502
    record_id = operation(client, "save").json()["id"]
    database = Database(path)
    # 模拟上一版已落盘的冲突分析；读取时屏蔽，但历史正文原样保留。
    raw = json.dumps(bad, ensure_ascii=False)
    with database.connect(write=True) as db:
        db.execute("UPDATE simulations SET analysis=? WHERE id=?", (raw, record_id))
    view = client.get("/api/regions/beijing/simulations/" + record_id).json()
    assert view["analysis"] is None and view["result"]["stores"][1]["gross_profit"] == 3600
    with database.connect() as db:
        assert db.execute("SELECT analysis FROM simulations WHERE id=?", (record_id,)).fetchone()[0] == raw


@pytest.mark.parametrize("field,value", [
    ("risk", "实际销量已经上升。"),
    ("risk", "只需要66件就能持平。"),
    ("trial", "请核对 PS-FAKE V9。"),
])
def test_advice_cannot_carry_facts_or_unverified_references(north, field, value):
    client, model, _ = north
    model.responses = [{"scenarios": [{"key": "PS-BJ-001@1", "risk": "客流结构需要进一步确认。",
                                        "trial": "核对营业时间及顾客结构。", field: value}]}]
    assert operation(client, "analyze").status_code == 502
    assert operation(client, "save").json()["analysis"] is None


def test_model_timeout_keeps_computation_and_snapshot_usable(north, monkeypatch):
    client, model, _ = north

    def timed_out(_messages):
        raise ModelError("AI 调用超时", 504)

    monkeypatch.setattr(model, "complete", timed_out)
    assert operation(client, "analyze").status_code == 504
    saved = operation(client, "save").json()
    assert saved["result"]["stores"][1]["revenue"] == 10800 and saved["analysis"] is None


def test_demo_update_idempotent_keeps_v1_and_simulation_snapshot(north):
    client, _, path = north
    old_record = operation(client, "save").json()
    database = Database(path)
    original, transcript = demo_snapshot({**SAMPLES[0][2], "trigger": OLD_BEIJING_TRIGGER})
    with database.connect(write=True) as db:
        db.execute("UPDATE experience_versions SET data=?,transcript=? WHERE experience_id=? AND version=1",
                   (original.model_dump_json(), json.dumps(transcript), POLICY["experience_id"]))
    assert correct_beijing_demo(database) == 1
    assert correct_beijing_demo(database) == 0
    before = client.get("/api/regions/beijing/experiences/PS-BJ-001?version=1").json()
    after = client.get("/api/regions/beijing/experiences/PS-BJ-001").json()
    assert before["experience"]["trigger"] == OLD_BEIJING_TRIGGER and after["version"] == 2
    assert "50件" in after["experience"]["trigger"] and "100件" in after["experience"]["trigger"]
    snapshot = client.get("/api/regions/beijing/simulations/" + old_record["id"]).json()
    assert snapshot["result"]["stores"][1]["source"] == old_record["result"]["stores"][1]["source"]


def test_demo_migration_never_overwrites_edited_card(north):
    client, _, path = north
    draft = client.post("/api/experiences/PS-BJ-001/edit", json=BJ).json()
    saved = confirm(client, draft, {**draft["experience"], "trigger": OLD_BEIJING_TRIGGER}, BJ)
    assert saved.status_code == 201 and saved.json()["version"] == 2
    assert correct_beijing_demo(Database(path)) == 0
    current = client.get("/api/regions/beijing/experiences/PS-BJ-001").json()
    assert current["version"] == 2 and current["experience"]["trigger"] == OLD_BEIJING_TRIGGER


def test_1200_independent_random_integer_reference_cases():
    generator = Random(202121)
    validated = 0
    for index in range(1200):
        stock = 0 if index % 13 == 0 else generator.randint(1, 1300)
        base = generator.randint(0, stock)
        retail = generator.randint(1, 950000)
        cost = generator.randint(0, 950000)
        basis_points = generator.randint(-10000, 15000)
        if index % 2:
            paid = generator.randint(1, 9999)
            reference_price = (retail * paid + 5000) // 10000
            source = {"strategy_type": "unit_discount", "discount_pct": Decimal(paid) / 100}
        else:
            markdown = generator.randint(1, retail + 8)
            reference_price = retail - markdown
            source = {"strategy_type": "unit_markdown", "markdown_amount": Decimal(markdown) / 100}
        source.update({"id": "P", "version": 1, "title": "测试策略"})
        inputs = SimulationInput.model_validate({
            "goal": "profit", "parameters": {"product": "测试商品", "days": 7, "stock": stock,
                "baseline_sales": base, "original_price": Decimal(retail) / 100, "unit_cost": Decimal(cost) / 100},
            "strategies": [{"experience_id": "P", "version": 1, "uplift": Decimal(basis_points) / 100}],
        })
        if reference_price <= 0:
            with pytest.raises(ProjectError) as error:
                simulate(inputs, [source])
            assert error.value.status == 422
            validated += 1
            continue
        reference_sales = min(stock, (base * (10000 + basis_points) + 5000) // 10000)
        actual = simulate(inputs, [source])
        row = actual["stores"][1]
        assert row["sales"] == reference_sales and row["remaining"] == stock - reference_sales
        assert Decimal(str(row["price"])) * 100 == reference_price
        assert Decimal(str(row["revenue"])) * 100 == reference_price * reference_sales
        assert Decimal(str(row["gross_profit"])) * 100 == (reference_price - cost) * reference_sales
        target = (retail - cost) * base
        unit = reference_price - cost
        if target > 0 and unit > 0:
            assert row["threshold"]["units"] == -(-target // unit)
            assert row["threshold"]["state"] == ("reachable" if row["threshold"]["units"] <= stock else "insufficient_stock")
        if base:
            # 独立以整数分子/分母验证达到库存件数时的最小输入基点。
            cap = -(-((2 * stock - 1) * 10000 - (2 * base * 10000)) // (2 * base))
            assert Decimal(str(actual["sensitivity"]["inventory_cap_at"])) * 100 == cap
        else:
            assert actual["sensitivity"]["inventory_cap_at"] is None
        validated += 1
    assert validated == 1200


def test_reference_binding_uses_only_the_selected_version(north):
    client, model, _ = north
    scenario = {"key": "PS-BJ-001", "risk": "统一折扣可能造成尺码错配。",
                "assumption": "货品尺码应与对照相近。", "trial": "记录成交及退货后复核。"}
    model.responses = [{"scenarios": [scenario]}, {"scenarios": [{**scenario, "key": "PS-BJ-001@2"}]}]
    accepted = operation(client, "analyze")
    assert accepted.status_code == 200
    item = accepted.json()["analysis"]["scenarios"][0]
    assert item["key"] == "PS-BJ-001@1" and set(item) == {"key", "risk", "assumption", "trial"}
    assert operation(client, "analyze").status_code == 502
    assert operation(client, "save").json()["analysis"] == accepted.json()["analysis"]
