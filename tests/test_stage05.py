
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction

import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.db import Database
from backend.models import Experience, Scope
from backend.pilot_effect import estimate, goal_achieved
from backend.pilot_seed import initialize_pilot_demo, prepare_demo_adoption
from backend.pilot_trials import REWARD_CAP_CENTS, REWARD_RATE_BP, reliability, reward
from backend.smart_seed import initialize_history_demo, initialize_smart
from backend.weather import Weather
from scripts.enterprise_check import new_database

TODAY=datetime(2026,12,28,6,tzinfo=timezone.utc)
TRENCH="PS-SMART-TRENCH"
XUJIAHUI={"region":"east","store_id":"ec-xujiahui","manager_id":"m-shennan","role":"regional"}
XIDAN={"region":"beijing","store_id":"bj-xidan","manager_id":"m-linqiao","role":"regional"}
WANGJING={"region":"beijing","store_id":"bj-wangjing","manager_id":"m-chengxu","role":"regional"}
TIANHE={"region":"south","store_id":"sc-tianhe","manager_id":"m-hean","role":"regional"}
URL="/api/verified-pilots"


@pytest.fixture(scope="module")
def template05(tmp_path_factory):
    path=tmp_path_factory.mktemp("pilot-template")/"demo.db"
    db,_=new_database(path,date(2026,12,26))
    initialize_smart(db)
    initialize_history_demo(db)
    weather=Weather(clock=lambda:TODAY)
    with db.connect(write=True) as sql:
        for idx, (user,planned,start,end) in enumerate((
            (XUJIAHUI,"2026-03-31","2026-04-01","2026-04-03"),
            (WANGJING,"2026-05-08","2026-05-10","2026-05-12"),
            (WANGJING,"2026-10-24","2026-10-26","2026-10-28"),
            (XUJIAHUI,"2026-09-16","2026-09-17","2026-09-19"),
        )):
            assert prepare_demo_adoption(sql,Scope(**user),date.fromisoformat(planned),start,end,TRENCH,1,weather,"PYTEST-"+str(idx))
    with db.connect() as sql:
        sql.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return path


@pytest.fixture
def connection05(tmp_path,template05):
    path=tmp_path/"pilot.db"
    path.write_bytes(template05.read_bytes())
    with TestClient(create_app(path,weather=Weather(clock=lambda:TODAY))) as client:
        yield client,Database(path)


def save(client,scope,planned,identity=TRENCH):
    context={"scope":scope,"target_store":scope["store_id"]}
    resp=client.post("/api/smart/run",json={**context,"mode":"replay","day":planned,"strategy_id":identity,"version":1})
    assert resp.status_code==200,resp.text
    result=resp.json()
    saved=client.post("/api/smart/"+result["id"]+"/save",json=context)
    assert saved.status_code==200
    return {"kind":"smart","run_id":result["id"]}


def create(client,scope,planned,start,end,control,**extra):
    source=extra.pop("source",None) or save(client,scope,planned)
    return client.post(URL,json={"scope":scope,"source":source,"start":start,"end":end,
                                 "control_id":control,**extra})


def review(client,identifier,scope,state):
    return client.post(f"{URL}/{identifier}/review",json={"scope":scope,"decision":{
        "state":state,"note":"完成台账与经营目标人工复核。"}})


def test_positive_end_to_end_attribution_feedback_and_duplicate(connection05):
    client,db=connection05
    source=save(client,XUJIAHUI,"2026-04-01")
    assert client.post(URL+"/options",json={"scope":XUJIAHUI,"source":source}).status_code==200
    assert client.post(URL+"/options",json={"scope":XIDAN,"source":source}).status_code==404
    assert client.post(URL+"/options",json={"scope":{**XUJIAHUI,"role":"manager"},"source":source}).status_code==403
    response=create(client,XUJIAHUI,"2026-04-01","2026-04-01","2026-04-03","ec-hubin",source=source,note="内部补充EX-05")
    assert response.status_code==201,response.text
    t=response.json()
    key=t["id"]
    assert t["status"]=="awaiting_validation" and t["suggested_cents"]==0 and t["validation"] is None
    assert t["contributor_name"]=="林乔" and t["sku"]=="SKU-TRENCH" and t["version"]==1
    assert create(client,XUJIAHUI,"2026-04-01","2026-04-02","2026-04-05","ec-hubin",source=source).status_code==409
    assert review(client,key,XUJIAHUI,"effective").status_code==422
    assert client.post(f"{URL}/{key}/nominate",json=XUJIAHUI).status_code==422
    found=client.post(f"{URL}/{key}/verify",json=XUJIAHUI).json()
    expected=found["validation"]
    assert found["status"]=="pending_review" and expected["evidence"]=="ready" and found["suggested_cents"]==0
    assert expected["effect"]["incremental_units"]==pytest.approx(33.7143)
    assert expected["effect"]["incremental_revenue_cents"]==768057
    assert expected["effect"]["incremental_gross_cents"]==208400 and expected["effect"]["net_cents"]==200200
    assert expected["observations"]["treated_during"]["returns"]>0
    assert review(client,key,XIDAN,"effective").status_code==404
    assert review(client,key,XUJIAHUI,"effective").json()["suggested_cents"]==10010
    assert review(client,key,XUJIAHUI,"effective").status_code==409
    nomination=client.post(f"{URL}/{key}/nominate",json=XUJIAHUI).json()
    assert nomination["nomination"]["amount_cents"]==10010 and nomination["nomination"]["basis_cents"]==200200
    assert client.post(f"{URL}/{key}/nominate",json=XUJIAHUI).json()["duplicate"]
    restricted=client.post(f"{URL}/{key}/detail",json=XIDAN).json()
    assert "validation" not in restricted and "review_note" not in restricted and "EX-05" not in str(restricted)
    assert client.post(f"{URL}/{key}/detail",json=TIANHE).status_code==404
    east=client.post(URL+"/overview",json={"scope":XUJIAHUI}).json()
    north=client.post(URL+"/overview",json={"scope":{**XIDAN,"role":"manager"}}).json()
    assert east["totals"]["synthetic"]["reward_cents"]==0 and len(east["trials"])==1
    assert north["totals"]["synthetic"]["reward_cents"]==10010 and len(north["rankings"])==1
    assert north["rankings"][0]["trials"][0]["experience_id"]==TRENCH
    exp=client.get("/api/regions/beijing/experiences/"+TRENCH).json()
    assert exp["reliability"]["success_rate"]==1 and exp["reliability"]["net_cents"]==200200
    options=client.post("/api/smart/options",json={"scope":XUJIAHUI,"target_store":"ec-xujiahui","mode":"replay","day":"2026-12-26"}).json()
    old=next(entry for entry in options["strategies"] if entry["id"]==TRENCH)
    assert old["reliability"]["cross_store_trials"]==0 and old["reliability"]["success_rate"] is None
    with db.connect() as sql:
        assert sql.execute("SELECT count(*) FROM pilot_nominations").fetchone()[0]==1


def test_clearance_with_negative_profit_and_revenue_tradeoff_gets_no_money(connection05):
    client,_=connection05
    pilot=create(client,WANGJING,"2026-05-10","2026-05-10","2026-05-12","bj-xidan").json()
    key=pilot["id"]
    result=client.post(f"{URL}/{key}/verify",json=WANGJING).json()["validation"]
    assert result["goal_met"] and result["effect"]["incremental_units"]>0
    assert result["effect"]["incremental_revenue_cents"]>0>result["effect"]["incremental_gross_cents"]
    assert review(client,key,WANGJING,"effective").json()["suggested_cents"]==0
    assert client.post(f"{URL}/{key}/nominate",json=WANGJING).status_code==422


def test_ineffective_trial_is_visible_and_in_denominator(connection05):
    client,_=connection05
    key=create(client,WANGJING,"2026-10-24","2026-10-26","2026-10-28","bj-xidan").json()["id"]
    result=client.post(f"{URL}/{key}/verify",json=WANGJING).json()["validation"]
    assert result["evidence"]=="ready" and not result["goal_met"]
    assert review(client,key,WANGJING,"effective").status_code==422
    assert review(client,key,WANGJING,"ineffective").status_code==200
    evidence=client.get("/api/regions/beijing/experiences/"+TRENCH).json()["reliability"]
    assert evidence["effective"]==0 and evidence["ineffective"]==1 and evidence["success_rate"]==0


@pytest.mark.parametrize("tamper,excluded",[
    ("UPDATE enterprise_product_days SET stockout=1 WHERE store_id='ec-xujiahui' AND product_id='SKU-TRENCH' AND day='2026-04-02'","缺货"),
    ("DELETE FROM enterprise_product_days WHERE store_id='ec-hubin' AND product_id='SKU-TRENCH' AND day='2026-04-02'","缺少门店"),
    ("UPDATE enterprise_product_days SET price_cents=list_cents WHERE store_id='ec-xujiahui' AND product_id='SKU-TRENCH' AND day='2026-04-02'","实际成交"),
    ("UPDATE enterprise_product_days SET price_cents=list_cents-100 WHERE store_id='ec-hubin' AND product_id='SKU-TRENCH' AND day='2026-04-02'","对照店"),
    ("UPDATE enterprise_marketing SET concurrent=1 WHERE id='SYN-TRENCH-30-2-1-2'","执行活动"),
])
def test_contaminated_data_cannot_be_approved(connection05,tamper,excluded):
    client,db=connection05
    trial=create(client,XUJIAHUI,"2026-04-01","2026-04-01","2026-04-03","ec-hubin").json()
    key=trial["id"]
    with db.connect(write=True) as conn:
        conn.execute(tamper)
    result=client.post(f"{URL}/{key}/verify",json=XUJIAHUI).json()["validation"]
    assert result["evidence"]=="insufficient" and any(excluded in row["reason"] for row in result["excluded"])
    assert review(client,key,XUJIAHUI,"effective").status_code==422
    assert review(client,key,XUJIAHUI,"insufficient").status_code==200
    assert client.get("/api/regions/beijing/experiences/"+TRENCH).json()["reliability"]["success_rate"] is None


def test_trial_permission_after_share_revocation_and_foreign_result(connection05):
    client,db=connection05
    source=save(client,XUJIAHUI,"2026-04-01")
    existing=create(client,XUJIAHUI,"2026-04-01","2026-04-01","2026-04-03","ec-hubin",source=source).json()
    with db.connect(write=True) as conn:
        conn.execute("DELETE FROM experience_sharing WHERE experience_id=? AND version=1",(TRENCH,))
    assert client.post(URL+"/options",json={"scope":XUJIAHUI,"source":source}).status_code==404
    assert client.post(f"{URL}/{existing['id']}/verify",json=XUJIAHUI).status_code==200


def test_readiness_gate_invalid_control_and_unfinished(connection05):
    client,_=connection05
    hold=save(client,XIDAN,"2026-12-23")
    assert create(client,XIDAN,"2026-12-23","2026-12-24","2026-12-28","bj-wangjing",source=hold).status_code==422
    ready=save(client,XIDAN,"2026-12-26")
    assert create(client,XIDAN,"2026-12-26","2026-12-28","2026-12-30","bj-xidan",source=ready).status_code==422
    assert create(client,XIDAN,"2026-12-26","2026-12-25","2026-12-26","bj-wangjing",source=ready).status_code==422
    t=create(client,XIDAN,"2026-12-26","2026-12-28","2026-12-30","bj-wangjing",source=ready).json()
    assert t["status"]=="in_progress"
    assert client.post(f"{URL}/{t['id']}/verify",json=XIDAN).status_code==409


def observation(units,returns,price=26900,cost=16600,footfall=100):
    net=units-returns
    return [{"net_units":net,"returns":returns,"revenue_cents":net*price,
             "profit_cents":net*(price-cost),"footfall":footfall,"opening":90,"closing":90-net,"replenished":0}]


def test_independent_ratio_reference_costs_traffic_and_zero_baseline():
    before=observation(105,5,29900)
    after=observation(123,3,26900,footfall=95)
    control=observation(210,10,29900)
    during=observation(221,11,29900,footfall=105)
    values=estimate(before,after,control,during,3000)
    ref=Fraction(100)*Fraction(210,200)
    assert values["reference_units"]==ref and values["incremental_units"]==15
    assert values["incremental_revenue_cents"]==120*26900-ref*29900
    assert values["incremental_gross_cents"]==120*10300-ref*13300
    assert values["net_cents"]==values["incremental_gross_cents"]-3000
    assert values["incremental_footfall"]==-10 and not goal_achieved("traffic",values)
    assert estimate(before,after,observation(0,0),during,None) is None
    assert estimate(before,after,control,during,None)["net_cents"] is None
    assert estimate(before,after,observation(10,0,footfall=0),during,None)["incremental_footfall"] is None


@pytest.mark.parametrize("net,own,ready,expected",[
    (0,False,True,0),(-1000,False,True,0),(None,False,True,0),(10000,True,True,0),(10000,False,False,0),
    (10000,False,True,500),(99999999,False,True,50000),
])
def test_reward_rules_and_cap(net,own,ready,expected):
    import json
    data={"state":"effective","reviewed_by":"tester","store_id":"a","source_store":"a" if own else "b",
          "adoption_id":"test-adoption","claim_activity":"test-activity",
          "validation":json.dumps({"evidence":"ready" if ready else "insufficient","goal_met":True,"effect":{"net_cents":net},
                                   "coverage_complete":True,"activity":"test-activity","attribution":"confirmed"})}
    assert REWARD_RATE_BP==500 and REWARD_CAP_CENTS==50000
    assert reward(data)==expected


def test_demo_idempotent_and_version_specific(connection05):
    client,db=connection05
    with db.connect() as conn:
        before=[tuple(row) for row in conn.execute("SELECT * FROM enterprise_product_days ORDER BY rowid")]
    assert initialize_pilot_demo(db,lambda:TODAY)==7
    assert initialize_pilot_demo(db,lambda:TODAY)==0
    with db.connect() as conn:
        assert before==[tuple(row) for row in conn.execute("SELECT * FROM enterprise_product_days ORDER BY rowid")]
        assert conn.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall()==[]
        v1=reliability(conn,"PS-PILOT-TRENCH",1)
        v2=reliability(conn,"PS-PILOT-TRENCH",2)
        assert v1["effective"]==v2["effective"]==1 and v1["latest"]!=v2["latest"]
        assert reliability(conn,"PS-PILOT-TRENCH",2,"2026-06-01")["success_rate"] is None
    data=client.post(URL+"/overview",json={"scope":XIDAN}).json()
    assert data["totals"]["synthetic"]["nominations"]==1 and data["totals"]["operational"]["reward_cents"]==0


def test_manual_snapshot_integrates_with_verified_workflow_and_legacy_overlap(connection05):
    _,db=connection05
    from backend.weather import LOCAL
    day=datetime.now(timezone.utc).astimezone(LOCAL).date()
    expected=[(day+timedelta(days=offset)).isoformat() for offset in (1,2,3,4)]
    with TestClient(create_app(db.path)) as client:
        simulation={"goal":"profit",
                    "parameters":{"product":"羽绒服","original_price":200,"unit_cost":120,"stock":100,"baseline_sales":50,"days":7},
                    "strategies":[{"experience_id":"PS-BJ-001","version":1,"uplift":20}]}
        response=client.post("/api/operations/save",json={"scope":XIDAN,"simulation":simulation})
        assert response.status_code==200,response.text
        record=response.json()
        selection=next(item["key"] for item in record["result"]["stores"] if item["source"])
        source={"kind":"manual","run_id":record["id"],"target_store":"bj-wangjing","strategy_key":selection}
        created=create(client,XIDAN,"2026-12-26",expected[0],expected[2],"bj-xidan",source=source)
        assert created.status_code==201 and created.json()["simulation_id"]==record["id"]
        assert created.json()["sku"]=="SKU-DOWN"
        legacy=client.post("/api/pilots",json={"scope":XIDAN,"trial":{"simulation_id":record["id"],"strategy_key":selection,
                            "store_id":"bj-wangjing","start":expected[1],"end":expected[3]}})
        assert legacy.status_code==409
        history=client.get("/api/regions/beijing/contributions").json()
        assert not history["trials"]


def test_actual_cost_takes_precedence_and_partial_window_cost_can_remain_unknown(connection05):
    client,_=connection05
    source=save(client,XUJIAHUI,"2026-04-01")
    trial=create(client,XUJIAHUI,"2026-04-01","2026-04-02","2026-04-03","ec-hubin",source=source).json()
    checked=client.post(f"{URL}/{trial['id']}/verify",json=XUJIAHUI).json()["validation"]
    assert checked["evidence"]=="ready" and checked["effect"]["net_cents"] is None
    assert not checked["coverage_complete"]
    assert review(client,trial["id"],XUJIAHUI,"effective").status_code==422
    assert client.post(f"{URL}/{trial['id']}/nominate",json=XUJIAHUI).status_code==422
    case=create(client,XUJIAHUI,"2026-09-16","2026-09-17","2026-09-19","ec-hubin",extra_cost=0).json()
    computed=client.post(f"{URL}/{case['id']}/verify",json=XUJIAHUI).json()["validation"]
    assert computed["evidence"]=="ready" and computed["effect"]["extra_cents"]==8200


def test_current_reliability_does_not_merge_reward_amounts_across_sources(connection05):
    client,db=connection05
    initialize_pilot_demo(db,lambda:TODAY)
    data=client.get("/api/regions/beijing/experiences/"+TRENCH).json()["reliability"]
    assert set(data["by_source"])=={"synthetic"}
    assert "reward_cents" not in data and "reward_cents" not in data["by_source"]["synthetic"]
