
"""隔离复现四种不利经营情景、原文标记、历史时钟及库存跨日。"""
import argparse
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.db import dump, insert_version
from backend.models import Experience
from backend.smart_seed import initialize_smart
from backend.weather import Weather
from scripts.enterprise_check import new_database

AS_OF = date(2026, 12, 26)
SCOPE = {
    "bj-xidan": ("beijing", "m-linqiao"), "bj-wangjing": ("beijing", "m-chengxu"),
    "ec-xujiahui": ("east", "m-shennan"), "ec-hubin": ("east", "m-yuyun"),
    "sc-tianhe": ("south", "m-hean"),
}
PRIVATE = "内部备注S041Z7甲乙丙且请留档"


def scope(store):
    region, manager = SCOPE[store]
    return {"region":region, "store_id":store, "manager_id":manager, "role":"regional"}


class Recorder:
    configured = True
    payload = ""

    def complete(self, messages):
        self.payload = messages[-1]["content"]
        user = json.loads(self.payload)
        return dump({"strategy":user["strategy"],"recommendation":user["context"]["decision"],
                     "focus":["compare","margin"],"activity_ids":[],
                     **({"explanation":list(user["local_facts"])} if "local_facts" in user else {})})


def weather_fixture(url, **kwargs):
    local = weather_fixture.clock
    return httpx.Response(200,request=httpx.Request("GET",url),json={
        "timezone":"Asia/Shanghai",
        "current":{"time":local.date().isoformat()+"T12:00","weather_code":0,"temperature_2m":8},
        "daily":{"time":[local.date().isoformat()],"temperature_2m_max":[12],"temperature_2m_min":[2]},
    })


def post(client,store,day=None,identity="PS-SMART-TRENCH",mode="replay"):
    response=client.post("/api/smart/run",json={"scope":scope(store),"target_store":store,"mode":mode,
                                              "day":day,"strategy_id":identity,"version":1})
    response.raise_for_status()
    return response.json()


def add_card(db, identity, region, store, manager, stamp, share=False, private=False):
    card=Experience(title="虚构风衣单件直降",category="价格促销",product="通勤风衣",action="对通勤风衣每件减三十元",
                    strategy_type="unit_markdown",markdown_amount=30,execution_status="active",
                    business_context={"goal":"inventory","product_id":"SKU-TRENCH","category_id":"trench"})
    db.execute("INSERT INTO experiences VALUES (?,?,?,?,1,1,?)",(identity,region,store,manager,stamp))
    transcript=[{"role":"note","manager_supplement":True,"text":PRIVATE}] if private else []
    insert_version(db,identity,1,card,transcript,"manual",stamp)
    if share:
        db.execute("INSERT INTO experience_sharing VALUES (?,?,?)",(identity,1,stamp))


def collect(database, client, model, clock, revised=False):
    report={"unfavorable":[],"privacy":{},"future":{},"dates":{}}
    for store,day in (("bj-xidan","2026-12-23"),("ec-xujiahui","2026-12-13"),
                      ("bj-wangjing","2026-12-18"),("ec-hubin","2026-12-04")):
        run=post(client,store,day)
        report["unfavorable"].append({"store":store,"date":day,"decision":run["decision"],"stock":run["inventory"]["units"],
             "baseline":run["projection"]["baseline"]["sales"],
             "sales":[x["changes"]["sales"] for x in run["projection"]["scenarios"]],
             "profit":[x["changes"]["gross_profit"] for x in run["projection"]["scenarios"]],
             "decision_reasons":run.get("decision_reasons")})
    with database.connect(write=True) as db:
        add_card(db,"PS-PRIVATE-TEST","beijing","bj-xidan","m-linqiao","2026-12-01T10:00:00+00:00",share=True,private=True)
    run=post(client,"ec-xujiahui","2026-12-26","PS-PRIVATE-TEST")
    view={"scope":scope("ec-xujiahui"),"target_store":"ec-xujiahui"}
    path="/api/smart/"+run["id"]
    analyze=client.post(path+"/analyze",json=view)
    saved=client.post(path+"/save",json=view)
    history=client.post("/api/smart/history",json={**view,"run_id":run["id"]})
    for name,obj in (("run",dump(run)),("model_request",model.payload),("save",saved.text),("history",history.text)):
        report["privacy"][name]=PRIVATE in obj
    report["privacy"]["analysis_status"]=analyze.status_code
    old=post(client,"sc-tianhe","2026-12-26")
    with database.connect(write=True) as db:
        add_card(db,"PS-FUTURE-TEST","south","sc-nanshan","m-xucheng","2026-12-28T01:00:00+00:00")
    new=post(client,"sc-tianhe","2026-12-26")
    for name,run in (("before",old),("after",new)):
        report["future"][name]={"open":run["region_progress"]["open"],
                                "has_projection":run["projection"] is not None,
                                "counts":[c["count"] for c in run["region_progress"]["criteria"]]}
    for offset in range(3):
        day=date(2026,12,28)+timedelta(days=offset)
        clock[0]=datetime.combine(day,datetime.min.time(),tzinfo=timezone.utc)+timedelta(hours=4)
        weather_fixture.clock=clock[0]
        if revised:
            from scripts.refresh_demo import refresh
            refresh(database, clock=lambda:clock[0])
        run=post(client,"bj-xidan",mode="live")
        report["dates"][day.isoformat()]={"inventory_date":run["inventory"]["day"],"fresh":run["inventory"]["fresh"],
                                          "weather":run["environment"]["status"],"projected":bool(run["projection"])}
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revised",action="store_true")
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    with TemporaryDirectory(prefix="stage041-comparison-") as directory:
        path=Path(directory)/"demo.db"
        db,_=new_database(path,AS_OF)
        initialize_smart(db)
        if args.revised:
            from backend.smart_seed import initialize_history_demo
            initialize_history_demo(db)
        model=Recorder()
        clock=[datetime(2026,12,28,4,tzinfo=timezone.utc)]
        weather_fixture.clock=clock[0]
        with TestClient(create_app(path,model,Weather(weather_fixture,lambda:clock[0]))) as client:
            report=collect(db,client,model,clock,args.revised)
        args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        print(dump(report))


if __name__=="__main__":
    main()
