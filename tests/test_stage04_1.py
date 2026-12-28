
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.db import Database, dump, insert_version, region_progress
from backend.models import Experience
from backend.smart_decision import decide
from backend.weather import Weather
from scripts.refresh_demo import refresh
from scripts.stage041_check import PRIVATE, Recorder, add_card, scope, weather_fixture
from test_stage04 import BEIJING, DAY, EAST, TRENCH, request_for, run, smart, template


def scenario(goal, sales=(1,2,5), gross=(-40,-15,40), revenue=(-30,20,90), cost=None, stock=60):
    changes = [{"label":key,"changes":{"sales":n,"gross_profit":p,"revenue":r,"sell_through":n/stock if stock else 0},
                "contribution":p-cost if cost is not None else None,"metrics":{"sales":min(stock,20+n)}}
               for key,n,p,r in zip(("P25","P50","P75"),sales,gross,revenue)]
    return {"goal":goal,"conditions":[],"region_progress":{"open":True},"fit":{"score":80},
            "estimate":{"level":"有限"},"projection":{"scenarios":changes,"baseline":{"sales":20,"gross_profit":200},
                                                       "parameters":{"stock":stock},"daily_extra_cost":cost}}


@pytest.mark.parametrize("goal,expected",[
    ("inventory","trial"),("profit","hold"),("revenue","trial"),("traffic","insufficient"),
])
def test_target_specific_tradeoff(goal,expected):
    decision,reasons=decide(scenario(goal))
    assert decision==expected
    if goal!="traffic":
        assert any(reason["code"]=="profit_risk" and reason["metrics"]["p50_profit_change"]==-15 for reason in reasons)
    else:
        assert reasons[-1]["code"]=="no_traffic_effect"


@pytest.mark.parametrize("goal,sales,gross,revenue,cost,expected",[
    ("profit",(1,2,5),(-20,15,40),(-30,20,90),25,"hold"),
    ("profit",(1,2,5),(-20,30,40),(-30,20,90),10,"trial"),
    ("inventory",(0,2,5),(-100,-15,30),(-30,20,90),None,"hold"),
    ("revenue",(1,2,5),(-25,-55,-65),(20,40,90),None,"hold"),
    ("revenue",(1,2,5),(-25,35,55),(-30,-20,90),None,"hold"),
    ("inventory",(0,0,0),(-60,-60,-60),(-60,-60,-60),None,"hold"),
])
def test_risk_guardrail_and_cost(goal,sales,gross,revenue,cost,expected):
    assert decide(scenario(goal,sales,gross,revenue,cost))[0]==expected


def test_hard_gate_and_inventory_dominance_have_priority():
    sample=scenario("inventory",sales=(0,0,0),gross=(-60,-60,-60),stock=20)
    decision,reasons=decide(sample)
    assert decision=="hold" and {r["code"] for r in reasons}=={"inventory_cap","dominated"}
    sample["conditions"]=[{"state":"unknown"},{"state":"fail"}]
    assert decide(sample)[0]=="hold"
    sample["conditions"].pop()
    assert decide(sample)[0]=="review"
    sample["conditions"].clear()
    sample["region_progress"]["open"]=False
    assert decide(sample)[0]=="insufficient"


@pytest.mark.parametrize("store,area,day,sales,profit",[
    ("bj-xidan",BEIJING,"2026-12-23",[0,0,0],[-60,-60,-60]),
    ("ec-xujiahui",EAST,"2026-12-13",[-2,0,0],[-566,-360,-360]),
    ("bj-wangjing",BEIJING,"2026-12-18",[-1,0,0],[-343,-240,-240]),
    ("ec-hubin",EAST,"2026-12-04",[-1,0,0],[-343,-240,-240]),
])
def test_reported_cases_keep_projection_but_hold(smart,store,area,day,sales,profit):
    client,_=smart
    data=run(client,scope=area,store=store,day=day).json()
    assert data["decision"]=="hold"
    assert [x["changes"]["sales"] for x in data["projection"]["scenarios"]]==sales
    assert [x["changes"]["gross_profit"] for x in data["projection"]["scenarios"]]==profit
    assert "dominated" in [x["code"] for x in data["decision_reasons"]]


def test_as_of_replay_ignores_future_contributions_and_new_versions(smart):
    client,database=smart
    with database.connect(write=True) as db:
        add_card(db,"PS-SOUTH-EARLY","south","sc-tianhe","m-hean","2026-12-01T08:00:00+00:00")
    with database.connect() as db:
        prior_total=region_progress(db,"south")["criteria"][1]["count"]
        visible_total=region_progress(db,"south",date(2026,12,27))["criteria"][1]["count"]
    south=scope("sc-tianhe")
    old=run(client,scope=south).json()
    assert [item["count"] for item in old["region_progress"]["criteria"]]==[1,1,1]
    with database.connect(write=True) as db:
        add_card(db,"PS-SOUTH-FUTURE","south","sc-nanshan","m-xucheng","2026-12-26T16:01:00+00:00")
        item=Experience.model_validate_json(db.execute("SELECT data FROM experience_versions WHERE experience_id='PS-SOUTH-EARLY'").fetchone()[0])
        item.execution_status="cancelled"
        insert_version(db,"PS-SOUTH-EARLY",2,item,[],"manual","2026-12-28T00:00:00+00:00")
        db.execute("UPDATE experiences SET current_version=2 WHERE id='PS-SOUTH-EARLY'")
    after=run(client,scope=south).json()
    assert after["region_progress"]==old["region_progress"]
    assert after["projection"]==old["projection"] is None
    assert after["baseline"]==old["baseline"] and after["estimate"]==old["estimate"]
    with database.connect() as db:
        assert [x["count"] for x in region_progress(db,"south")["criteria"]]==[2,prior_total+1,1]
        assert [x["count"] for x in region_progress(db,"south",date(2026,12,27))["criteria"]]==[2,visible_total+1,2]


def test_private_originals_not_sent_to_model_or_archived(tmp_path,template):
    path=tmp_path/"private.db"
    path.write_bytes(template.read_bytes())
    database=Database(path)
    with database.connect(write=True) as db:
        add_card(db,"PS-PRIVATE-TEST","beijing","bj-xidan","m-linqiao","2026-12-03T10:00:00+00:00",share=True,private=True)
    recorder=Recorder()
    with TestClient(create_app(path,recorder)) as client:
        request=request_for(EAST,identity="PS-PRIVATE-TEST")
        result=client.post("/api/smart/run",json=request)
        assert result.status_code==200 and PRIVATE not in result.text
        assert "存在未核实的必要条件" in result.text
        foreign={"scope":EAST,"target_store":EAST["store_id"]}
        route="/api/smart/"+result.json()["id"]
        response=client.post(route+"/analyze",json=foreign)
        assert response.status_code==200 and PRIVATE not in recorder.payload
        assert len(response.json()["local_explanation"])==5 and PRIVATE not in response.text
        assert client.post(route+"/analyze",json=foreign).status_code==200 and PRIVATE not in recorder.payload
        saved=client.post(route+"/save",json=foreign)
        assert saved.status_code==200 and PRIVATE not in saved.text
        with database.connect() as db:
            assert PRIVATE not in db.execute("SELECT snapshot FROM smart_runs WHERE id=?",(result.json()["id"],)).fetchone()[0]
        with database.connect(write=True) as db:
            data=db.execute("SELECT data FROM experience_versions WHERE experience_id='PS-PRIVATE-TEST'").fetchone()[0]
            insert_version(db,"PS-PRIVATE-TEST",2,Experience.model_validate_json(data),[],"manual","2026-12-28T00:00:00+00:00")
            db.execute("UPDATE experiences SET current_version=2 WHERE id='PS-PRIVATE-TEST'")
        assert client.post("/api/smart/run",json=request).status_code==404
        last=client.post("/api/smart/history",json={**foreign,"run_id":result.json()["id"]})
        assert last.status_code==200 and last.json()==saved.json() and PRIVATE not in last.text


def test_old_cross_snapshot_projection_leaves_raw_bytes_untouched(smart):
    client,database=smart
    data=run(client,scope=EAST).json()
    identity=data["id"]
    context={"scope":EAST,"target_store":EAST["store_id"]}
    data["rule_version"]="PS-MATCH-1"
    data["strategy"]["context"]["evidence"]={"inventory_condition":[{"quote":PRIVATE}]}
    data["facts"]=[PRIVATE]
    data["blocks"]=[PRIVATE]
    data["tools"][0]["summary"]["note"]=PRIVATE
    data["tools"][0]["purpose"]=PRIVATE
    data["conditions"].append({"condition":PRIVATE,"state":"unknown","reason":PRIVATE})
    data["decision_reasons"]=[{"text":PRIVATE}]
    old=dump(data)
    with database.connect(write=True) as db:
        db.execute("UPDATE smart_runs SET snapshot=?,saved_at='2026-12-27' WHERE id=?",(old,identity))
    fetched=client.post("/api/smart/history",json={**context,"run_id":identity})
    assert fetched.status_code==200 and PRIVATE not in fetched.text
    assert fetched.json()["projection"]==data["projection"] and fetched.json()["decision"]=="review"
    with database.connect() as db:
        assert db.execute("SELECT snapshot FROM smart_runs WHERE id=?",(identity,)).fetchone()[0]==old


def copied_db(tmp_path,template,name):
    path=tmp_path/name
    path.write_bytes(template.read_bytes())
    return Database(path)


def dates_through(database, after):
    with database.connect() as db:
        return {table:[tuple(r) for r in db.execute(f"SELECT * FROM {table} WHERE day<=? ORDER BY rowid",(after,))]
                for table in ("enterprise_calendar","enterprise_weather","enterprise_store_days","enterprise_product_days")}


def test_refresh_three_days_continuity_and_repeat(smart):
    client,database=smart
    old=run(client).json()
    original=dates_through(database,"2026-12-26")
    with database.connect() as db:
        campaigns=[tuple(r) for r in db.execute("SELECT * FROM enterprise_marketing ORDER BY id")]
    for offset in range(3):
        day=date(2026,12,28)+timedelta(days=offset)
        clock=lambda:datetime.combine(day,datetime.min.time(),tzinfo=timezone.utc)+timedelta(hours=4)
        before=day-timedelta(days=1)
        result=refresh(database,clock=clock)
        assert result["appended_days"]==1 and result["last_day"]==before.isoformat()
        backup=database.path.parent/"backups"/result["backup"]
        assert backup.is_file()
        assert refresh(database,clock=clock)["appended_days"]==0
        weather_fixture.clock=clock()
        with TestClient(create_app(database.path,weather=Weather(weather_fixture,clock))) as online:
            live=run(online,mode="live",day=None).json()
            assert live["inventory"]["fresh"] and live["inventory"]["day"]==before.isoformat()
            assert live["projection"] is not None
    assert original==dates_through(database,"2026-12-26")
    new=run(client).json()
    for key in ("projection","baseline","cases","estimate","decision"):
        assert new[key]==old[key]
    with database.connect() as db:
        assert campaigns==[tuple(r) for r in db.execute("SELECT * FROM enterprise_marketing ORDER BY id")]
        assert db.execute("""SELECT count(*) FROM enterprise_product_days a
            JOIN enterprise_product_days b ON a.store_id=b.store_id AND a.product_id=b.product_id
            AND a.day=date(b.day,'+1 day') WHERE a.day>'2026-12-26' AND a.opening!=b.closing""").fetchone()[0]==0
        assert db.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
        assert db.execute("PRAGMA foreign_key_check").fetchall()==[]


def test_refresh_batch_is_reproducible_without_rewriting_catalog(tmp_path,template):
    one=copied_db(tmp_path,template,"batch.db")
    two=copied_db(tmp_path,template,"daily.db")
    clock=lambda:datetime(2026,12,30,3,tzinfo=timezone.utc)
    refresh(one,clock=clock)
    for day in (27,28,29):
        refresh(two,date(2026,12,day),clock)
    assert dates_through(one,"2026-12-29")==dates_through(two,"2026-12-29")
    with two.connect(write=True) as db:
        db.execute("UPDATE enterprise_products SET cost_cents=cost_cents+1 WHERE id='SKU-DOWN'")
    later=lambda:datetime(2027,1,1,10,tzinfo=timezone.utc)
    assert refresh(two,clock=later)["status"]=="not_managed"
    with pytest.raises(ValueError):
        refresh(one,date(2027,1,2),later)


def test_refresh_refuses_unmanaged_database(tmp_path):
    database=Database(tmp_path/"external.db")
    with database.connect(write=True) as db:
        db.execute("CREATE TABLE enterprise_dataset (id INTEGER, data_source TEXT)")
        db.execute("INSERT INTO enterprise_dataset VALUES (1,'imported')")
    assert refresh(database)["status"]=="not_managed"
    assert not (tmp_path/"backups").exists()
