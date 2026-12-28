
import json
import sqlite3
from datetime import date

import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.db import Database, ProjectError
from backend.enterprise import (get_environment_history, get_inventory, get_marketing_history,
                                get_product_history, get_store_history, get_store_profile, get_strategy)
from backend.enterprise_seed import initialize_enterprise
from backend.experience_context import verify_context
from backend.models import BusinessContext
from backend.seed import initialize_demo, initialize_simulation_demo
from scripts.backup_database import prepare_backup
from test_stage01 import BJ, M1, FakeModel, extracted, progress, record, start, submit, system
from test_stage02 import north, operation, pilot


CUTOFF = date(2026, 12, 26)
PERIOD = "实际执行从2026年12月10日至2026年12月12日"
ORIGINAL = ("轻薄外套用于入口陈列。仅晴天执行。优先考虑社区居民。"
            + PERIOD + "。同时叠加会员券活动。额外活动成本80元。")


def create_history(path):
    db = Database(path)
    initialize_demo(db)
    initialize_simulation_demo(db)
    initialize_enterprise(db, CUTOFF)
    return db


@pytest.fixture
def history(tmp_path):
    return create_history(tmp_path / "enterprise.sqlite3")


@pytest.fixture
def enterprise_client(history):
    model = FakeModel()
    with TestClient(create_app(history.path, model)) as client:
        yield client, model


def test_seed_shape_reproducible_and_idempotent(history, tmp_path):
    peer = create_history(tmp_path / "repro.sqlite3")
    before = initialize_enterprise(history, date(2026, 12, 20))
    assert before["last_day"] == "2026-12-26" and before["first_day"] == "2025-12-27"
    with history.connect() as db, peer.connect() as other:
        sizes = {"enterprise_stores": 6, "enterprise_products": 6, "enterprise_calendar": 365,
                 "enterprise_weather": 1825, "enterprise_store_days": 2190, "enterprise_product_days": 13140}
        for table, n in sizes.items():
            sql = f"SELECT * FROM {table} ORDER BY rowid"
            a, b = db.execute(sql).fetchall(), other.execute(sql).fetchall()
            assert len(a) == n and a == b, table
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert {r[0] for r in db.execute("SELECT DISTINCT data_source FROM enterprise_dataset")} == {"synthetic"}
        for table in ("enterprise_marketing", "enterprise_strategy_versions"):
            assert db.execute(f"SELECT * FROM {table} ORDER BY id").fetchall() == other.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()


def test_inventory_continuity_and_cents_at_all_product_days(history):
    with history.connect() as db:
        rows = db.execute("SELECT * FROM enterprise_product_days ORDER BY store_id,product_id,day")
        previous = {}
        count = 0
        for row in rows:
            key = row["store_id"], row["product_id"]
            assert previous.get(key, row["opening"]) == row["opening"]
            assert 0 <= row["returns"] <= row["units"] <= row["opening"]+row["replenished"]
            assert row["closing"] == row["opening"]+row["replenished"]-row["units"]+row["returns"]
            net = row["units"]-row["returns"]
            assert row["revenue_cents"] == net*row["price_cents"]
            assert row["profit_cents"] == net*(row["price_cents"]-row["cost_cents"])
            count += row["stockout"]
            previous[key] = row["closing"]
        assert count > 0
        assert db.execute("SELECT COUNT(*) FROM enterprise_product_days WHERE price_cents=list_cents").fetchone()[0] > 9000
        assert db.execute("SELECT COUNT(*) FROM enterprise_store_days WHERE anomaly IS NOT NULL").fetchone()[0] > 0


@pytest.mark.parametrize("day,weekday,kind,statutory", [
    ("2026-01-01", 4, "holiday", 1), ("2026-01-03", 6, "holiday", 0),
    ("2026-01-04", 7, "workday", 0), ("2026-04-05", 7, "holiday", 1),
    ("2026-12-26", 6, "weekend", 0),
])
def test_calendar_is_exact(history, day, weekday, kind, statutory):
    with history.connect() as db:
        row = db.execute("SELECT weekday,day_type,statutory FROM enterprise_calendar WHERE day=?", (day,)).fetchone()
        assert tuple(row) == (weekday, kind, statutory)
        assert date.fromisoformat(day).isoweekday() == weekday


@pytest.mark.parametrize("store,days", [
    ("bj-xidan", 7), ("bj-wangjing", 30), ("ec-xujiahui", 90),
    ("ec-hubin", 365), ("sc-tianhe", 30), ("sc-nanshan", 90),
])
def test_profile_matches_independent_sql(history, store, days):
    with history.connect() as db:
        view = get_store_profile(db, store, days, CUTOFF)
        visits = db.execute("SELECT day,footfall,buyers FROM enterprise_store_days WHERE store_id=? ORDER BY day DESC LIMIT ?",
                            (store, days)).fetchall()
        window = [row["day"] for row in visits]
        data = db.execute("""SELECT (units-returns)*price_cents,(units-returns)*(price_cents-cost_cents),
                           product_id,closing,day FROM enterprise_product_days
                           WHERE store_id=? AND day>=? ORDER BY day""", (store, min(window))).fetchall()
    assert len(visits) == len(view["trend"]) == view["metrics"]["days"] == days
    assert view["metrics"]["daily_footfall"] == sum(row["footfall"] for row in visits)/days
    buyers, footfall = (sum(row[key] for row in visits) for key in ("buyers","footfall"))
    revenue, profit = sum(row[0] for row in data), sum(row[1] for row in data)
    assert view["metrics"]["conversion"] == buyers/footfall
    assert view["metrics"]["margin"] == profit/revenue
    assert view["metrics"]["daily_revenue_cents"] == revenue/days
    assert view["metrics"]["basket_cents"] == revenue/buyers
    assert sum(row["days"] for row in view["by_weather"]) == days
    assert sum(row["days"] for row in view["by_day_type"]) == days
    assert sum(row["revenue_cents"] for row in view["products"]) == revenue
    assert {row["product_id"]: row["closing"] for row in view["products"]} == {
        row[2]:row[3] for row in data if row[4] == max(window)
    }


def test_store_profiles_differ_with_climate_season_and_footfall(history):
    with history.connect() as db:
        profiles = [get_store_profile(db, key, 365) for key in ("bj-xidan","bj-wangjing","sc-tianhe")]
    assert len({round(p["metrics"]["daily_footfall"]) for p in profiles}) == 3
    north, _, south = profiles
    winter = lambda p: [r["temperature"] for r in p["trend"] if r["season"] == "冬"]
    assert sum(winter(north))/len(winter(north)) + 12 < sum(winter(south))/len(winter(south))
    sales = lambda p, category: next(r["net_units"] for r in p["products"] if r["category"] == category)
    assert sales(north, "down") > sales(south, "down") and sales(south, "sunscreen") > sales(north, "sunscreen")


def test_marketing_cutoff_comparison_and_strategy_availability(history):
    low = date(2026, 1, 1)
    with history.connect() as db:
        ix = db.execute("""SELECT a.*,b.store_id AS control_store FROM enterprise_marketing a
                        JOIN enterprise_marketing b ON a.cohort=b.cohort AND b.implemented=0
                        WHERE a.implemented=1 AND a.starts_on>=? ORDER BY a.starts_on""", (low.isoformat(),)).fetchone()
        cutoff = date.fromisoformat(ix["starts_on"])
        treated = next(r for r in get_marketing_history(db, ix["store_id"], as_of=cutoff) if r["id"] == ix["id"])
        untreated = get_marketing_history(db, ix["control_store"], start=cutoff, as_of=cutoff)
        assert treated["ends_on"] == cutoff.isoformat() and treated["observed_days"] == 1
        assert treated["extra_cost_cents"] is None
        assert treated["implemented"] and treated["has_control"]
        assert any(not row["implemented"] and row["cohort"] == treated["cohort"] for row in untreated)
        assert get_strategy(db, treated["strategy_id"], 1, cutoff)["available_from"] <= treated["starts_on"]
        with pytest.raises(ProjectError):
            get_strategy(db, treated["strategy_id"], 1, date(2020, 1, 1))
        assert get_marketing_history(db, ix["store_id"], start=cutoff, as_of=date(2025, 1, 1)) == []
        special = next(r for r in get_marketing_history(db, "sc-nanshan") if r["id"] == "SYN-SHELL-LOCAL-1")
        assert special["concurrent"] and not special["has_control"]
        assert db.execute("SELECT count(DISTINCT store_id) FROM enterprise_marketing WHERE strategy_id='SYN-DOWN-90'").fetchone()[0] == 6


def test_history_endpoint_scope_and_as_of(enterprise_client):
    client, _ = enterprise_client
    route = "/api/regions/south/stores/sc-nanshan"
    cutoff = "2026-12-10"
    query = dict(start="2026-12-08", end="2026-12-12", as_of=cutoff, product_id="SKU-SHELL")
    for kind, expected in (("product", 3), ("environment", 3), ("store", 3)):
        rows = client.get(route + "/history/" + kind, params=query).json()
        assert len(rows) == expected and all(r["day"] <= cutoff for r in rows)
    assert client.get(route + "/history/inventory", params={**query,"day":"2026-12-11"}).json() == []
    assert len(client.get(route + "/history/inventory", params={**query,"day":cutoff}).json()) == 1
    assert client.get(route + "/history/store", params={"start":"2026-12-11","end":cutoff}).status_code == 422
    assert client.get(route + "/profile", params={"days": 31}).status_code == 422
    assert client.get("/api/regions/east/stores/sc-nanshan/profile").status_code == 404
    assert client.get(route + "/profile", params={"days":7,"as_of":cutoff}).json()["end"] == cutoff


def supported_context():
    weather = [{"turn":1,"quote":"仅晴天执行"}]
    dates = [{"turn":1,"quote":PERIOD}]
    return {"product_id": "SKU-SHELL", "category_id":"shell", "weather":"sunny", "weather_requirement":"required",
            "executed_from":"2026-12-10","executed_to":"2026-12-12", "combined_marketing":True, "extra_cost":80,
            "evidence":{"product_id":[{"turn":1,"quote":"轻薄外套用于入口陈列"}],
                        "category_id":[{"turn":1,"quote":"轻薄外套用于入口陈列"}],
                        "weather":weather,"weather_requirement":weather,"executed_from":dates,"executed_to":dates,
                        "combined_marketing":[{"turn":1,"quote":"同时叠加会员券活动"}],
                        "extra_cost":[{"turn":1,"quote":"额外活动成本80元"}]}}


def test_ai_extension_grounded_linkable_and_read_only_sharing(enterprise_client):
    client, model = enterprise_client
    draft = start(client, mode="interview")
    context = supported_context()
    activity = "轻薄外套用于入口陈列"
    fields = record("商品陈列", title="轻薄外套陈列", product="轻薄外套", action=activity, business_context=context,
                    evidence={key:[{"turn":1,"quote":activity}] for key in ("title","product","category","action")})
    model.responses = [extracted(fields)]
    reply = submit(client, draft, "interview", operation="reply", message=ORIGINAL)
    assert reply.status_code == 200 and not reply.json()["issues"], reply.text
    assert json.loads(model.calls[0][1]["content"])["known_store"]["city"] == "深圳"
    assert reply.json()["experience"]["business_context"]["audience"] is None
    preview = client.post("/api/experience-history-preview", json={"scope":M1,"business_context":context})
    assert preview.json()["days"] == 3 and preview.json()["data_source"] == "synthetic"
    confirmed = submit(client, reply.json(), "confirm", confirmed=True, experience=fields, allow_share=True, link_history=True)
    assert confirmed.status_code == 201, confirmed.text
    saved = confirmed.json()
    assert saved["historical_link"]["days"] == 3 and saved["verification"] == "待验证"
    identifier = saved["id"]
    assert client.post("/api/shared-strategies", json={"scope":BJ}).status_code == 403
    foreign = {**BJ, "role":"regional"}
    assert client.post("/api/shared-strategies", json={"scope":foreign,"category":"denim"}).json() == []
    assert client.post("/api/shared-strategies", json={"scope":foreign,"as_of":"2020-01-01"}).json() == []
    results = client.post("/api/shared-strategies", json={"scope":foreign,"region":"south","category":"shell","store_id":M1["store_id"]}).json()
    assert [row["id"] for row in results] == [identifier]
    assert not {"historical_link","transcript","evidence"} & results[0].keys()
    assert not {"executed_from","executed_to","extra_cost","evidence"} & results[0]["business_context"].keys()
    assert results[0]["business_context"]["weather_requirement"] == "required"
    assert results[0]["marketing_type"] == "display"
    assert client.post("/api/shared-strategies", json={"scope":foreign,"strategy_type":"display"}).json() == results
    assert client.post("/api/shared-strategies", json={"scope":foreign,"strategy_type":"unit_discount"}).json() == []
    assert client.post(f"/api/experiences/{identifier}/edit", json=BJ).status_code == 404
    assert client.get(f"/api/regions/beijing/experiences/{identifier}").status_code == 404
    assert progress(client, "beijing")[1] == [2,3,2]
    update = client.post(f"/api/experiences/{identifier}/edit", json=M1).json()
    assert update["allow_share"] is False and update["link_history"]
    revised = submit(client, update, "confirm", confirmed=True, experience=fields, allow_share=False)
    assert revised.status_code == 201 and revised.json()["version"] == 2
    assert client.post("/api/shared-strategies", json={"scope":foreign}).json() == []
    assert client.get(f"/api/regions/south/experiences/{identifier}?version=1").json()["historical_link"]["days"] == 3


@pytest.mark.parametrize("key,value", [("goal","profit"),("weather","rain"),("weather_requirement","preference"),
                                    ("extra_cost",100),("combined_marketing",False),("executed_to","2026-12-19")])
def test_context_cannot_train_on_fabricated_field(key, value):
    context = supported_context()
    context[key] = value
    if key not in context["evidence"]:
        context["evidence"][key] = [{"turn":1,"quote":"仅晴天执行"}]
    issues = verify_context(BusinessContext.model_validate(context), [{"role":"manager","text":ORIGINAL}], True)
    assert any("缺少支持" in issue for issue in issues)


def test_combination_can_be_kept_without_opening_simulation(enterprise_client):
    client, _ = enterprise_client
    fields = record(discount_pct=90, execution_status="active", strategy_type="unit_discount",
                    business_context={"combined_marketing":True})
    confirmed = submit(client, start(client), "confirm", confirmed=True, experience=fields)
    assert confirmed.status_code == 201
    assert not confirmed.json()["supports_simulation"] and not progress(client)[0]
    assert "组合营销" in confirmed.json()["simulation_reason"]


def test_manual_link_requires_coverage_and_uses_own_store(enterprise_client):
    client, _ = enterprise_client
    draft = start(client)
    fields = record(business_context={"product_id":"SKU-SHELL","executed_from":"2025-12-23","executed_to":"2025-12-30"},
                    execution_status="active", strategy_type="unit_discount")
    assert submit(client, draft, "confirm", confirmed=True, experience=fields, link_history=True).status_code == 422
    saved = submit(client, draft, "confirm", confirmed=True, experience=fields, link_history=False)
    assert saved.status_code == 201 and saved.json()["verification"] == "待验证" and not saved.json()["historical_link"]


def test_migration_backup_preserves_all_previous_history(north):
    client, _, path = north
    sim = operation(client, "save").json()["id"]
    assert pilot(client, sim).status_code == 200
    database = Database(path)
    enterprise_tables = ("experience_history_links","experience_sharing","enterprise_marketing","enterprise_strategy_versions",
                         "enterprise_product_days","enterprise_store_days","enterprise_weather","enterprise_calendar",
                         "enterprise_products","enterprise_stores","enterprise_dataset")
    legacy_tables = ("experiences","experience_versions","simulations","simulation_strategies","pilots")
    with database.connect(write=True) as db:
        for table in enterprise_tables:
            db.execute("DROP TABLE " + table)
        data = {table:[tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")] for table in legacy_tables}
    backup = prepare_backup(path)
    assert backup.is_file()
    initialize_enterprise(database, CUTOFF)
    assert prepare_backup(path) is None
    with database.connect() as db, Database(backup).connect() as old:
        for table, original in data.items():
            assert [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")] == original
            assert [tuple(row) for row in old.execute(f"SELECT * FROM {table} ORDER BY rowid")] == original
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert client.get("/api/regions/beijing/simulations/" + sim).json()["result"]["stores"][1]["gross_profit"] == 3600


@pytest.mark.parametrize("question,answer,accepted", [
    ("具体是几折？日期是否仍适用？", "九折。这个单件折扣已经实际执行，现在仍适用。", True),
    ("具体是几折？", "九折。但恢复原价了。", False),
    ("想核对执行日期。", "九折。这个活动已经实际执行。", False),
    ("具体是几折？", "九折。八五折。这个活动已经执行。", False),
])
def test_short_discount_followed_by_status_keeps_original_evidence_checks(question, answer, accepted):
    from backend.evidence import price_evidence_supported
    transcript = [{"role":"manager","text":"我们给旧款打折。"},
                  {"role":"assistant","text":question},{"role":"manager","text":answer}]
    assert price_evidence_supported("discount_pct", 90, transcript, {(3,"九折")}) is accepted


def test_unstructured_concurrent_campaign_and_workday_calendar(enterprise_client):
    from backend.enterprise_seed import calendar_row
    client, _ = enterprise_client
    for limitation, eligible in (("同时叠加会员券活动", False), ("未同时叠加会员券活动", True)):
        draft = start(client)
        card = record(discount_pct=90, execution_status="active", strategy_type="unit_discount", limitations=limitation)
        response = submit(client, draft, "confirm", confirmed=True, experience=card)
        assert response.status_code == 201
        assert response.json()["supports_simulation"] is eligible
    assert calendar_row(date(2027, 2, 6))[4:8] == ("holiday","春节",1,1)
    assert calendar_row(date(2027, 2, 14))[4:8] == ("workday",None,0,1)
