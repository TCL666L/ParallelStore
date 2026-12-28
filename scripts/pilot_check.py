
"""独立台账复算与原版 Stage 04.2 SQLite 兼容验收。"""
import argparse
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import date, datetime, timezone
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.db import Database
from backend.smart_seed import initialize_history_demo, initialize_smart
from backend.weather import Weather
from scripts.backup_database import check, prepare_backup
from scripts.enterprise_check import new_database

ANCHOR=date(2026,12,26)
NOW=datetime(2026,12,28,3,tzinfo=timezone.utc)
BEIJING={"region":"beijing","store_id":"bj-xidan","manager_id":"m-linqiao","role":"regional"}
SUMMARIES=("regions","stores","experiences","experience_versions","experience_sharing","enterprise_marketing",
           "enterprise_product_days","simulations","simulation_strategies","smart_runs","pilots")


def call(client,path,body):
    response=client.post("/api"+path,json=body)
    response.raise_for_status()
    return response.json()


def legacy_seed(path,logfile):
    assert not path.exists()
    database,_=new_database(path,ANCHOR)
    initialize_smart(database)
    initialize_history_demo(database)
    with TestClient(create_app(path,weather=Weather(clock=lambda:NOW))) as client:
        assert client.get("/openapi.json").json()["info"]["version"]=="4.2.0"
        context={"scope":BEIJING,"target_store":"bj-xidan"}
        forecast=call(client,"/smart/run",{**context,"strategy_id":"PS-SMART-TRENCH","version":1,
                                          "mode":"replay","day":"2026-12-26"})
        call(client,"/smart/"+forecast["id"]+"/save",context)
        payload={"goal":"profit","parameters":{"product":"羽绒服","days":7,"original_price":200,"unit_cost":120,
                  "stock":100,"baseline_sales":50},
                 "strategies":[{"experience_id":"PS-BJ-001","version":1,"uplift":20}]}
        legacy=call(client,"/operations/save",{"scope":BEIJING,"simulation":payload})
        key=next(row["key"] for row in legacy["result"]["stores"] if row["source"])
        trial=call(client,"/pilots",{"scope":BEIJING,"trial":{"simulation_id":legacy["id"],"strategy_key":key,
                   "store_id":"bj-wangjing","start":"2026-01-01","end":"2026-01-07"}})
        endpoint="/pilots/"+trial["id"]
        call(client,endpoint+"/outcome",{"scope":BEIJING,"result":{
            "control_profit":500,"trial_profit":800,"extra_cost":30,"return_impact":0}})
        call(client,endpoint+"/review",{"scope":BEIJING,"decision":{"state":"effective","note":"旧版手填兼容夹具。"}})
        nomination=call(client,endpoint+"/nominate",BEIJING)
        assert nomination["nominated_at"] and nomination["net_benefit"]==270
    logfile.write_text(json.dumps({"trial":trial["id"],"smart":forecast["id"],"version":"4.2.0"}),encoding="utf-8")


def legacy_check(directory,archive):
    old=directory/"legacy"
    old.mkdir()
    with ZipFile(archive) as packed:
        assert packed.testzip() is None
        packed.extractall(old)
    path=directory/"legacy.db"
    receipt=directory/"legacy.json"
    env={key:value for key,value in os.environ.items() if not key.startswith(("PARALLELSTORE_","DEEPSEEK_"))}
    env.update(PYTHONPATH=str(old),PYTHONDONTWRITEBYTECODE="1",PYTHONIOENCODING="utf-8")
    subprocess.run([sys.executable,str(Path(__file__).resolve()),"--seed-legacy",str(path),str(receipt)],cwd=old,env=env,check=True)
    planted=json.loads(receipt.read_text(encoding="utf-8"))
    def rows():
        with closing(sqlite3.connect(str(path))) as db:
            check(db)
            return {table:db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() for table in SUMMARIES}
    previous=rows()
    assert prepare_backup(path,smart=True,history=True,pilots=True)
    with TestClient(create_app(path,weather=Weather(clock=lambda:NOW))) as client:
        restored=call(client,"/smart/history",{"scope":BEIJING,"target_store":"bj-xidan","run_id":planted["smart"]})
        assert restored["projection"] and restored["goal"]=="inventory"
        old=client.get("/api/regions/beijing/contributions").json()["trials"]
        assert old[0]["id"]==planted["trial"] and old[0]["nominated_at"]
        totals=call(client,"/verified-pilots/overview",{"scope":BEIJING})["totals"]["synthetic"]
        assert totals["adopted"]==totals["reward_cents"]==0
    assert previous==rows()
    assert prepare_backup(path,smart=True,history=True,pilots=True) is None
    return {"version":"4.2.0","old_tables_unchanged":len(previous),"legacy_nomination_preserved":True,
            "smart_snapshot_preserved":True,"verified_rewards_from_legacy":0,"integrity":"ok"}


def independently_calculate(db,trial,result):
    def panel(store,dates):
        parts=[db.execute("""SELECT units,returns,price_cents,cost_cents FROM enterprise_product_days
             WHERE store_id=? AND day=? AND product_id=?""",(store,day,trial["sku"])).fetchone() for day in dates]
        stats=[(units-returns,price,cost) for units,returns,price,cost in parts]
        return (len(parts),sum(n for n,p,c in stats),sum(n*p for n,p,c in stats),sum(n*(p-c) for n,p,c in stats))
    t0,t1,c0,c1=(panel(trial[key],result[period]) for key,period in
                 (("store_id","pre_days"),("store_id","trial_days"),("control_id","pre_days"),("control_id","trial_days")))
    daily=(Fraction(t0[1],t0[0]),Fraction(t1[1],t1[0]),Fraction(c0[1],c0[0]),Fraction(c1[1],c1[0]))
    old=daily[0]*daily[3]/daily[2]*t1[0]
    def cents(value):
        scaled=Fraction(value)
        return int(scaled+Fraction(1,2)) if scaled>=0 else -int(-scaled+Fraction(1,2))
    new_units=t1[1]-old
    revenue=cents(t1[2]-old*Fraction(t0[2],t0[1]))
    gross=cents(t1[3]-old*Fraction(t0[3],t0[1]))
    cost=db.execute("SELECT extra_cost_cents FROM enterprise_marketing WHERE id=?",(result["activity"],)).fetchone()[0]
    net=gross-cost
    own=trial["source_store"]==trial["store_id"]
    reward=min(50000,cents(Fraction(net,20))) if net>0 and trial["state"]=="effective" and not own else 0
    check=result["effect"]
    assert check["incremental_units"]==round(float(new_units),4)
    assert (revenue,gross,cost,net)==tuple(check[k] for k in ("incremental_revenue_cents","incremental_gross_cents","extra_cents","net_cents"))
    return {"means":[float(x) for x in daily],"valid_days":t1[0],"reference_units":round(float(old),4),
            "incremental_units":round(float(new_units),4),"revenue_cents":revenue,"gross_cents":gross,
            "extra_cost_cents":cost,"net_cents":net,"suggested_reward_cents":reward}


def independently_check(directory):
    from backend.pilot_seed import initialize_pilot_demo
    from backend.pilot_trials import reward,row_for
    database,_=new_database(directory/"stage05.db",ANCHOR)
    initialize_smart(database)
    initialize_history_demo(database)
    assert initialize_pilot_demo(database,lambda:NOW)==7 and initialize_pilot_demo(database,lambda:NOW)==0
    details=[]
    with database.connect() as db:
        check(db)
        for item in db.execute("SELECT id FROM verified_pilots ORDER BY rowid"):
            row=row_for(db,item["id"])
            verified=json.loads(row["validation"]) if row["validation"] else {}
            data={key:row[key] for key in ("id","experience_id","version","source_name","target_name","start","end","state","data_source")}
            if verified.get("evidence")=="ready":
                proof=independently_calculate(db,row,verified)
                assert proof["suggested_reward_cents"]==reward(row)
                data["independent_result"]=proof
            else:
                data["warnings"]=verified.get("issues",[])
            details.append(data)
    return {"trials":details,"legitimate_nomination_count":sum(item.get("independent_result",{}).get("suggested_reward_cents",0)>0 for item in details),
            "independently_recalculated":sum("independent_result" in item for item in details),"deepseek_count":0}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed-legacy",nargs=2,type=Path)
    parser.add_argument("--legacy-archive",type=Path)
    parser.add_argument("--output",type=Path,default=Path("review/pilot-stage05.json"))
    args=parser.parse_args()
    if args.seed_legacy:
        legacy_seed(*args.seed_legacy)
    else:
        with TemporaryDirectory(prefix="ps05-audit-") as temp:
            folder=Path(temp)
            report=independently_check(folder)
            if args.legacy_archive:
                report["migration"]=legacy_check(folder,args.legacy_archive)
            args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
            print("Independently recalculated:",report["independently_recalculated"],"legacy:",report.get("migration"))
