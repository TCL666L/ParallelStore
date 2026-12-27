import json

import pytest

from backend.db import Database
from test_experiences import M1, confirm, extracted, progress, record, start, submit, system

MANUAL_CONFLICTS = [
    ("外套不打折", 85),
    ("外套按原价销售", 85),
    ("外套不参加促销", 90),
    ("全场不降价", 80),
    ("商品维持原价，无折扣", 90),
    ("外套优惠20%", 90),
]

INACTIVE_SOURCES = [
    ("外套打九折，但最终没有做。", "planned"),
    ("外套打九折，后来恢复原价。", "cancelled"),
    ("活动还未开始，外套打九折。", "planned"),
    ("外套打九折，但只是讨论，没实行。", "planned"),
    ("我们打九折，但最后没做。", "cancelled"),
]


def ai_price_draft(client, model, source, status, percent=90, action=None):
    ref = [{"turn": 1, "quote": source}]
    card = record(action=action or source, discount_pct=percent, execution_status=status,
                  evidence={key: ref for key in ("title", "category", "action", "discount_pct")})
    model.responses = [extracted(card)]
    turn = submit(client, start(client, mode="interview"), "interview", operation="reply", message=source)
    assert turn.status_code == 200, turn.text
    return turn.json()


@pytest.mark.parametrize("action,discount", MANUAL_CONFLICTS)
def test_manual_conflict_cannot_be_counted(system, action, discount):
    client, _, _ = system
    draft = start(client)
    invalid = record(action=action, discount_pct=discount)
    reply = confirm(client, draft, invalid)
    assert reply.status_code == 422 and "经营动作" in reply.json()["detail"]
    assert progress(client) == (False, [1, 1, 0])
    ordinary = confirm(client, draft, {**invalid, "discount_pct": None, "execution_status": "unknown"})
    assert ordinary.status_code == 201 and ordinary.json()["supports_simulation"] is False
    assert progress(client) == (False, [2, 2, 0])


@pytest.mark.parametrize("action,price", [
    ("外套打九折", {"discount_pct": 90}),
    ("外套打八五折", {"discount_pct": 85}),
    ("外套直接降价30元", {"markdown_amount": 30}),
    ("外套优惠20%", {"discount_pct": 80}),
    ("给旧款外套打九折，新品不参加促销。", {"discount_pct": 90}),
])
def test_confirmed_simple_current_price_unlocks(system, action, price):
    client, _, _ = system
    reply = confirm(client, start(client), record(action=action, execution_status="active", **price))
    assert reply.status_code == 201 and reply.json()["supports_simulation"]
    assert reply.json()["experience"]["execution_status"] == "active"
    assert progress(client) == (True, [2, 2, 1])


@pytest.mark.parametrize("source,status", INACTIVE_SOURCES)
def test_model_active_claim_is_blocked_but_inactive_record_is_preserved(system, source, status):
    client, model, _ = system
    # 模型把取消或未执行的细节漏出动作栏，仍须检查访谈原文。
    draft = ai_price_draft(client, model, source, "active", action="对外套执行九折")
    assert draft["issues"] and "复核执行状态" in " ".join(draft["issues"])
    assert confirm(client, draft, draft["experience"]).status_code == 422
    assert progress(client) == (False, [1, 1, 0])

    corrected = {**draft["experience"], "execution_status": status, "action": source}
    saved = confirm(client, draft, corrected)
    assert saved.status_code == 201, saved.text
    assert saved.json()["experience"]["discount_pct"] == 90
    assert saved.json()["experience"]["execution_status"] == status
    assert saved.json()["supports_simulation"] is False
    assert progress(client) == (False, [2, 2, 0])


@pytest.mark.parametrize("status", ["planned", "cancelled", "unknown"])
def test_manual_status_excludes_otherwise_consistent_price(system, status):
    client, _, _ = system
    saved = confirm(client, start(client), record(discount_pct=90, execution_status=status))
    assert saved.status_code == 201
    assert saved.json()["supports_simulation"] is False
    assert progress(client) == (False, [2, 2, 0])


def test_explicit_selection_required_and_nonprice_unaffected(system):
    client, _, _ = system
    draft = start(client)
    for price in ({}, {"discount_pct": 90}):
        response = submit(client, draft, "confirm", confirmed=True, experience=record(**price))
        assert response.status_code == 422 and "执行状态" in response.json()["detail"]
    nonprice = submit(client, draft, "confirm", confirmed=True, experience=record("商品陈列"))
    assert nonprice.status_code == 201 and nonprice.json()["experience"]["execution_status"] is None
    assert progress(client) == (False, [2, 2, 0])


def test_ai_allowed_to_leave_execution_unknown_and_human_confirmation_required(system):
    client, model, _ = system
    draft = ai_price_draft(client, model, "外套打九折。", None)
    assert draft["experience"]["execution_status"] is None
    response = submit(client, draft, "confirm", confirmed=True, experience=draft["experience"])
    assert response.status_code == 422 and "执行状态" in response.json()["detail"]
    saved = confirm(client, draft, {**draft["experience"], "execution_status": "unknown"})
    assert saved.status_code == 201 and saved.json()["supports_simulation"] is False


@pytest.mark.parametrize("action", ["外套第二件半价。", "外套采用促销优惠"])
def test_ai_actual_second_item_discount_is_not_a_uniform_discount(system, action):
    client, model, _ = system
    draft = ai_price_draft(client, model, "外套第二件半价。", "active", percent=50, action=action)
    saved = confirm(client, draft, draft["experience"])
    assert saved.status_code == 201, saved.text
    assert saved.json()["experience"]["discount_pct"] == 50
    assert saved.json()["supports_simulation"] is False
    assert progress(client) == (False, [2, 2, 0])


@pytest.mark.parametrize("action,price", [
    ("外套第二件打五折", {"discount_pct": 50}),
    ("外套满300减30元", {"markdown_amount": 30}),
    ("外套买赠，赠送围巾", {}),
    ("阶梯促销，买两件打九折", {"discount_pct": 90}),
    ("外套每件减30元，任选两件才参加", {"markdown_amount": 30}),
])
def test_complex_offer_can_be_recorded_without_unlocking(system, action, price):
    client, _, _ = system
    saved = confirm(client, start(client), record(action=action, execution_status="active", **price))
    assert saved.status_code == 201, saved.text
    assert saved.json()["supports_simulation"] is False
    assert progress(client) == (False, [2, 2, 0])


def test_old_price_missing_status_retains_version_and_requires_new_confirmation(system):
    client, _, path = system
    initial = confirm(client, start(client), record(discount_pct=90)).json()
    old = initial["experience"]
    old.pop("execution_status")
    database = Database(path)
    with database.connect(write=True) as db:
        db.execute("DELETE FROM initialization WHERE name='stage02_2_price_eligibility'")
        db.execute("UPDATE experience_versions SET data=? WHERE experience_id=?",
                   (json.dumps(old), initial["id"]))
    database.initialize()
    version_path = f"/api/regions/south/experiences/{initial['id']}"
    first = client.get(version_path).json()
    assert first["experience"] == old and first["transcript"] == initial["transcript"]
    assert first["created_at"] == initial["created_at"] and not first["supports_simulation"]
    assert progress(client) == (False, [2, 2, 0])

    edit = client.post(f"/api/experiences/{initial['id']}/edit", json=M1).json()
    chosen = {**edit["experience"], "execution_status": "active"}
    new = confirm(client, edit, chosen).json()
    assert new["version"] == 2 and new["supports_simulation"]
    original = client.get(version_path + "?version=1").json()
    assert original["experience"] == old and not original["supports_simulation"]
    assert progress(client) == (True, [2, 2, 1])


def test_old_seed_can_keep_explicit_demo_eligibility_without_rewriting_snapshot(system):
    client, _, path = system
    database = Database(path)
    with database.connect(write=True) as db:
        old = db.execute("SELECT experience_id,data FROM experience_versions WHERE provenance='demo' AND supports_simulation=1").fetchone()
        contents = json.loads(old["data"])
        contents.pop("execution_status")
        serialized = json.dumps(contents)
        db.execute("UPDATE experience_versions SET data=? WHERE experience_id=?", (serialized, old["experience_id"]))
        db.execute("DELETE FROM initialization WHERE name='stage02_2_price_eligibility'")
    database.initialize()
    assert progress(client, "beijing") == (True, [2, 2, 1])
    assert progress(client, "east") == (True, [2, 2, 1])
    with database.connect() as db:
        saved = db.execute("SELECT data FROM experience_versions WHERE experience_id=?", (old["experience_id"],)).fetchone()
        assert saved["data"] == serialized


def test_manual_new_execution_does_not_promote_or_inherit_old_cancelled_version(system):
    client, _, _ = system
    planned = record(action="外套打九折，后来恢复原价。", discount_pct=90, execution_status="cancelled")
    before = confirm(client, start(client), planned).json()
    assert before["supports_simulation"] is False
    draft = client.post(f"/api/experiences/{before['id']}/edit", json=M1).json()
    action = {**draft["experience"], "action": "现对外套打九折", "execution_status": "active"}
    response = confirm(client, draft, action)
    assert response.status_code == 201 and response.json()["supports_simulation"]
    history = client.get(f"/api/regions/south/experiences/{before['id']}?version=1").json()
    assert history["experience"]["execution_status"] == "cancelled" and not history["supports_simulation"]
    assert progress(client) == (True, [2, 2, 1])
