
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from statistics import mean

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.db import Database, dump, insert_version
from backend.enterprise import product_catalog, store_info
from backend.enterprise_seed import initialize_enterprise
from backend.models import BusinessContext, Experience
from backend.seed import initialize_demo, initialize_simulation_demo
from backend.smart import advice, experience_data, project
from backend.smart_conditions import compile_conditions, conditions_at, resolve_sku
from backend.smart_estimates import active_days, baseline, relative_change, weighted_quantile
from backend.smart_seed import initialize_history_demo, initialize_smart
from backend.weather import LOCAL, TIMEZONE, Weather
from scripts.backup_database import prepare_backup

DAY = date(2026,12,26)
CLOCK = datetime(2026,12,27,4,tzinfo=timezone.utc)
BEIJING = {"region":"beijing","store_id":"bj-xidan","manager_id":"m-linqiao","role":"regional"}
EAST = {"region":"east","store_id":"ec-xujiahui","manager_id":"m-shennan","role":"regional"}
SOUTH = {"region":"south","store_id":"sc-tianhe","manager_id":"m-hean","role":"regional"}
TRENCH = "PS-SMART-TRENCH"
SUN = "PS-SMART-SUN"


class SampleProvider:
    configured = True

    def complete(self,messages):
        data = json.loads(messages[1]["content"])
        return dump({"strategy":data["strategy"],"recommendation":data["context"]["decision"],
                     "activity_ids":[x["activity"] for x in data["context"]["activities"][:1]],
                     "focus":["margin","compare"],"explanation":list(data["local_facts"])})


def timeout(url,**kwargs):
    raise httpx.ConnectTimeout("simulated",request=httpx.Request("GET",url))


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    db = Database(tmp_path_factory.mktemp("smart")/"seed.db")
    initialize_demo(db)
    initialize_simulation_demo(db)
    initialize_enterprise(db,DAY)
    initialize_smart(db)
    initialize_history_demo(db)
    with db.connect() as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return db.path


@pytest.fixture
def smart(tmp_path, template):
    path = tmp_path/"isolated.db"
    path.write_bytes(template.read_bytes())
    with TestClient(create_app(path,SampleProvider(),Weather(timeout,lambda:CLOCK))) as client:
        yield client,Database(path)


def request_for(scope=BEIJING,store=None,identity=TRENCH,day=DAY.isoformat(),mode="replay",version=1):
    return {"scope":scope,"target_store":store or scope["store_id"],"mode":mode,
            "strategy_id":identity,"version":version,"day":day}


def run(client, **options):
    return client.post("/api/smart/run",json=request_for(**options))


def weather_payload(at):
    local = at.astimezone(LOCAL)
    return {"timezone":TIMEZONE,
            "current":{"time":local.strftime("%Y-%m-%dT%H:%M"),"weather_code":61,"temperature_2m":7,"precipitation":.1},
            "daily":{"time":[local.date().isoformat()],"temperature_2m_max":[11],"temperature_2m_min":[3],
                     "precipitation_sum":[.4],"precipitation_probability_max":[77]}}


def test_weather_live_and_cache_isolated_by_store():
    invocations = []
    def response(url,**kwargs):
        invocations.append(kwargs["params"])
        return httpx.Response(200,json=weather_payload(CLOCK),request=httpx.Request("GET",url))
    weather = Weather(response,lambda:CLOCK)
    live = weather.get_weather("bj-xidan")
    assert [live[k] for k in ("status","description","local_date","weekday","rain_probability","temperature")]==[
        "live","小雨","2026-12-27",7,77,7]
    assert weather.get_weather("bj-xidan")["status"]=="cache"
    assert weather.get_weather("ec-xujiahui")["status"]=="live"
    assert len(invocations)==2 and invocations[0]["latitude"]!=invocations[1]["latitude"]


def test_timeouts_cache_fallback_and_expired():
    elapsed = [0]
    def transport(url,**kwargs):
        if elapsed[0]:
            return timeout(url,**kwargs)
        return httpx.Response(200,json=weather_payload(CLOCK),request=httpx.Request("GET",url))
    weather = Weather(transport,lambda:CLOCK+timedelta(minutes=elapsed[0]))
    first = weather.get_weather("bj-xidan")
    elapsed[0] = 20
    fallback = weather.get_weather("bj-xidan")
    assert fallback["status"]=="fallback_cache" and fallback["fetched_at"]==first["fetched_at"] and fallback["attempts"]==2
    elapsed[0] = 61
    failed = weather.get_weather("bj-xidan")
    assert failed["status"]=="unavailable" and failed["attempts"]==2 and "temperature" not in failed


def test_weather_rejects_foreign_day_and_bad_response():
    def yesterday(url,**kw):
        return httpx.Response(200,json=weather_payload(CLOCK-timedelta(days=1)),request=httpx.Request("GET",url))
    assert Weather(yesterday,lambda:CLOCK).get_weather("sc-tianhe")["status"]=="unavailable"


def test_live_and_replay_are_separate(smart):
    client,_ = smart
    assert run(client,mode="live",day="2026-12-26").status_code==422
    live = run(client,mode="live",day=None).json()
    assert live["day"]=="2026-12-27" and live["cutoff"]=="2026-12-26"
    assert live["environment"]["status"]=="unavailable" and live["environment"].get("temperature") is None
    assert any(t["tool"]=="get_weather" and t["status"]=="unavailable" for t in live["tools"])
    prior = run(client).json()
    assert prior["cutoff"]=="2026-12-25" and prior["environment"]["status"]=="historical"
    assert not any(t["tool"]=="get_weather" for t in prior["tools"])
    assert prior["environment"]["source"]=="合成历史天气"
    assert all(row["end"]<=prior["cutoff"] for row in prior["cases"])
    assert all(d<prior["day"] for d in prior["baseline"]["dates"])
    assert prior["inventory"]["day"]<=prior["cutoff"]


def test_demo_coverage_projections_and_negative_cases(smart):
    client,_ = smart
    a = run(client).json()
    b = run(client,scope=EAST).json()
    c = run(client,identity=SUN).json()
    assert a["decision"]=="trial" and b["decision"]=="hold"
    assert b["projection"] is not None and b["projection"]["scenarios"][1]["changes"]["sales"]==2
    assert any(reason["code"]=="inventory_target" for reason in b["decision_reasons"])
    assert a["projection"]["baseline"]["price"]==299 and a["projection"]["scenarios"][1]["metrics"]["price"]==269
    assert a["fit"]["score"]!=b["fit"]["score"] and a["strategy"]["id"]==b["strategy"]["id"]
    assert c["estimate"]["count"]==0 and c["decision"]=="insufficient" and c["projection"] is None
    assert a["estimate"]["count"]>=3
    assert len({sample["cohort"] for sample in a["cases"]})==len(a["cases"])
    for result in (a,b):
        assert any(case["rate"]<0 for case in result["cases"])
        assert any(case["rate"]>0 for case in result["cases"])
        for case in result["cases"]:
            t0,c0,t1,c1 = (mean(case[name]) for name in
                           ("treated_pre","control_pre","treated_during","control_during"))
            assert case["rate"]==pytest.approx(t1/t0-c1/c0)
            assert case["pre_dates"][-1]<case["start"] and case["treatment_store"]!=case["control_store"]


def test_open_region_not_inherited_from_shared_source(smart):
    client,_ = smart
    data = run(client,scope=SOUTH).json()
    assert data["region_progress"]["open"] is False and data["projection"] is None
    assert data["fit"] and data["decision"]=="insufficient"


def test_cutoff_target_store_and_denied_cross_region(smart):
    client,_ = smart
    assert run(client,store=EAST["store_id"]).status_code==404
    assert run(client,scope={**EAST,"role":"manager"}).status_code==404
    assert run(client,scope=EAST,identity=SUN).status_code==404
    assert run(client,day="2027-01-01").status_code==422
    request = request_for(EAST)
    options = client.post("/api/smart/options",json={k:v for k,v in request.items() if k not in ("strategy_id","version")}).json()
    assert TRENCH in [v["id"] for v in options["strategies"]]
    assert SUN not in [v["id"] for v in options["strategies"]]
    assert all("transcript" not in v and "evidence" not in v["context"] for v in options["strategies"])


def test_version_revocation_and_immutable_history(smart):
    client,db = smart
    data = run(client,scope=EAST).json()
    context = {"scope":EAST,"target_store":EAST["store_id"]}
    path = "/api/smart/"+data["id"]
    analyzed = client.post(path+"/analyze",json=context)
    assert analyzed.status_code==200 and analyzed.json()["strategy"]==TRENCH+"@1"
    saved = client.post(path+"/save",json=context).json()
    assert saved["analysis"]==analyzed.json() and saved["saved_at"]
    assert client.post(path+"/save",json=context).json()==saved
    with db.connect(write=True) as conn:
        v1 = conn.execute("SELECT data FROM experience_versions WHERE experience_id=?",(TRENCH,)).fetchone()
        insert_version(conn,TRENCH,2,Experience.model_validate_json(v1[0]),[],"demo","2026-12-27T04:00:00+00:00")
        conn.execute("UPDATE experiences SET current_version=2 WHERE id=?",(TRENCH,))
    assert run(client,scope=EAST).status_code==404
    assert len(client.post("/api/smart/history",json=context).json())==1
    assert client.post("/api/smart/history",json={**context,"run_id":data["id"]}).json()==saved
    assert client.post(path+"/analyze",json=context).status_code==404
    assert client.post("/api/smart/history",json={"scope":BEIJING,"target_store":BEIJING["store_id"],"run_id":data["id"]}).status_code==404


def test_old_seed_and_migration_are_idempotent(tmp_path, template):
    path=tmp_path/"legacy.db"
    path.write_bytes(template.read_bytes())
    database=Database(path)
    with database.connect(write=True) as conn:
        conn.execute("DROP TABLE smart_runs")
        conn.execute("DELETE FROM experience_sharing WHERE experience_id=?",(TRENCH,))
        conn.execute("DELETE FROM experience_versions WHERE experience_id IN (?,?)",(TRENCH,SUN))
        conn.execute("DELETE FROM experiences WHERE id IN (?,?)",(TRENCH,SUN))
        conn.execute("DELETE FROM initialization WHERE name='smart_demo_v1'")
        campaigns=[tuple(row) for row in conn.execute("SELECT * FROM enterprise_marketing ORDER BY id")]
    previous = prepare_backup(path,smart=True)
    assert previous and previous.is_file()
    database.initialize()
    assert initialize_smart(database)==2 and initialize_smart(database)==0
    with database.connect() as conn:
        assert campaigns==[tuple(row) for row in conn.execute("SELECT * FROM enterprise_marketing ORDER BY id")]
        assert conn.execute("SELECT count(*) FROM smart_runs").fetchone()[0]==0
        assert conn.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
    assert prepare_backup(path,smart=True) is None


@pytest.mark.parametrize("field,value,expected",[
    ("trigger","周末","fail"),("trigger","工作日","pass"),("required_conditions","工作日且仅晴天","pass"),
    ("required_conditions","仅雨天或工作日","pass"),("exclusions","周末且晴天","pass"),
    ("exclusions","工作日且晴天","fail"),("exclusions","周末或晴天","fail"),
    ("exclusions","周末或晴天且工作日","unknown"),("required_conditions","仅晴天且限会员","unknown"),
    ("preferences","仅雨天","pass"),("exclusions","冬季","fail"),
    ("required_conditions","库存超过50件","fail"),("required_conditions","库存超过10件","pass"),
    ("required_conditions","气温不超过零下三十度","fail"),("trigger","近7天销量不超过50件","pass"),
])
def test_conditions_keep_boolean_scope(smart,field,value,expected):
    _,database = smart
    with database.connect() as conn:
        row = conn.execute("SELECT * FROM experience_versions WHERE experience_id=?",(TRENCH,)).fetchone()
        item = experience_data(row)
        if field=="trigger":
            item=item.model_copy(update={field:value})
        else:
            item=item.model_copy(update={"business_context":item.business_context.model_copy(update={field:value})})
        sku,_ = resolve_sku(item,product_catalog(conn))
        store = store_info(conn,"bj-xidan")
    env={"weather":"晴","season":"冬","calendar_verified":True,"day_type":"workday","temperature":-4}
    got=conditions_at(item,sku,store,env,20,compile_conditions(item,[],"demo"),recent_sales=30)
    assert ("fail" if any(x["state"]=="fail" for x in got) else "unknown" if any(x["state"]=="unknown" for x in got)
            else "pass")==expected,got


def test_weather_requirement_without_live_weather_blocks_projection(smart):
    client,database = smart
    with database.connect(write=True) as db:
        version = db.execute("SELECT * FROM experience_versions WHERE experience_id=?",(TRENCH,)).fetchone()
        item = experience_data(version)
        item.business_context.weather, item.business_context.weather_requirement = "sunny","required"
        db.execute("UPDATE experience_versions SET data=? WHERE experience_id=?",(item.model_dump_json(),TRENCH))
    result = run(client,mode="live",day=None).json()
    assert result["decision"]=="review" and result["projection"] is None and result["fit"]["coverage"]<1
    assert any(x["state"]=="unknown" and "天气" in x["condition"] for x in result["conditions"])


@pytest.mark.parametrize("values,expected",[((100,120,100,105),.15),((100,95,100,105),-.10),((0,120,100,105),None),((3,5,9,8),None)])
def test_relative_change_small_bases_and_negative(values,expected):
    actual=relative_change(*values)
    assert actual is None if expected is None else actual==pytest.approx(expected)


def test_weighted_quantiles_are_ordered_and_keep_negative():
    samples=[(.40,2),(-.2,2),(.10,1)]
    assert [weighted_quantile(samples,q) for q in (.25,.50,.75)]==[-.2,.10,.40]


def test_stock_cap_money_and_daily_cost():
    source={"strategy_type":"unit_discount","discount_pct":90,"id":"TEST"}
    p={"name":"羽绒服","list_cents":20000,"cost_cents":12000}
    cost=BusinessContext(executed_from=DAY,executed_to=DAY,extra_cost=25.25)
    a=project(p,source,100,50,{"P25":-.3,"P50":.20,"P75":2.5},cost)
    center=a["scenarios"][1]
    assert center["metrics"]=={"price":180,"sales":60,"revenue":10800,"gross_profit":3600,"margin":33.33,"remaining":40,"sell_through":60}
    assert center["changes"]["revenue"]==800 and center["changes"]["gross_profit"]==-400
    assert center["contribution"]==-425.25 and a["scenarios"][2]["metrics"]["sales"]==100
    assert a["breakeven"]=={"state":"reachable","units":67,"uplift":34}
    unknown=project(p,source,60,50,{"P50":.20},BusinessContext(executed_from=DAY,executed_to=DAY+timedelta(days=2),extra_cost=25.25))
    assert unknown["scenarios"][0]["contribution"] is None and unknown["breakeven"]["state"]=="insufficient_stock"


@pytest.mark.parametrize("override",[
    {"activity_ids":["fake"]},{"activity_ids":["x","x"]},{"strategy":"WRONG@2"},{"recommendation":"hold"},
    {"sales":2000},{"focus":["margin","margin"]},{"focus":["保证利润","margin"]},
])
def test_invalid_model_claims_cannot_enter_snapshot(smart,override):
    client,_=smart
    result=run(client).json()
    class Incorrect(SampleProvider):
        def complete(self,messages):
            return dump({**json.loads(super().complete(messages)),**override})
    from backend.db import ProjectError
    with pytest.raises(ProjectError) as error:
        advice(result,Incorrect())
    assert error.value.status==502
