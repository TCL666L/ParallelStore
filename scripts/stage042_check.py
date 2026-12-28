
"""从原版 Stage 04 审核包生成真实旧库，复验升级后的快照和权限。"""
import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path
from zipfile import ZipFile

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.db import Database, dump, insert_version
from backend.models import Experience
from backend.smart import RULES_VERSION
from backend.weather import Weather
from scripts.enterprise_check import new_database
from backend.smart_seed import initialize_smart

DAY = date(2026,12,26)
TRENCH = "PS-SMART-TRENCH"
PRIVATE = "合成内测标记MIG042私密备注且仅内部使用"
CLOCK = datetime(2026,12,28,2,tzinfo=timezone.utc)
CAPTIONS = {"inventory":"消化库存","profit":"提高毛利润","revenue":"提高销售额","traffic":"增加客流"}
STORES = {
    "bj-xidan": ("beijing","m-linqiao"),
    "ec-xujiahui": ("east","m-shennan"),
}


def context(store):
    region,manager = STORES[store]
    return {"scope":{"region":region,"store_id":store,"manager_id":manager,"role":"regional"},"target_store":store}


class Recorder:
    """只返回结构化测试响应，不访问真实接口。"""
    configured = True

    def __init__(self):
        self.payloads = []

    def complete(self,messages):
        data=json.loads(messages[-1]["content"])
        self.payloads.append(data)
        fields={"strategy":data["strategy"],"recommendation":data["context"]["decision"],
                "focus":["stock","margin"],"activity_ids":[]}
        if "local_facts" in data:
            fields["explanation"]=list(data["local_facts"])
        return dump(fields)


def write(file,record):
    file.write_text(json.dumps(record,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")


def old_strategy(db, identity, goal, private=False):
    stamp="2026-12-01T02:00:00+00:00"
    context_fields={"product_id":"SKU-TRENCH","category_id":"trench","goal":goal}
    card=Experience(title="迁移样例 "+identity,category="价格促销",product="通勤风衣",action="通勤风衣每件减三十元",
                    strategy_type="unit_markdown",markdown_amount=30,execution_status="active",business_context=context_fields)
    notes=[{"role":"note","manager_supplement":True,"text":PRIVATE}] if private else []
    db.execute("INSERT INTO experiences VALUES (?,?,?,?,1,1,?)",(identity,"beijing","bj-xidan","m-linqiao",stamp))
    insert_version(db,identity,1,card,notes,"manual",stamp)
    db.execute("INSERT INTO experience_sharing VALUES (?,?,?)",(identity,1,stamp))


def create_old(path,manifest):
    assert RULES_VERSION=="PS-MATCH-1" and not path.exists()
    db,_=new_database(path,DAY)
    initialize_smart(db)
    with db.connect(write=True) as conn:
        for code in ("profit","revenue","traffic","missing","private"):
            old_strategy(conn,"PS-MIG-"+code.upper(),None if code in ("missing","private") else code,private=code=="private")
    record={}
    provider=Recorder()
    cases=(
        ("beijing_saved","bj-xidan",TRENCH,"2026-12-26","inventory",True,True),
        ("shanghai_saved","ec-xujiahui",TRENCH,"2026-12-26","inventory",True,True),
        ("without_analysis","bj-xidan",TRENCH,"2026-12-23","inventory",True,False),
        ("beijing_draft","bj-xidan",TRENCH,"2026-12-26","inventory",False,False),
        ("shanghai_draft","ec-xujiahui",TRENCH,"2026-12-26","inventory",False,False),
        ("goal_profit","bj-xidan","PS-MIG-PROFIT","2026-12-26","profit",True,True),
        ("goal_revenue","bj-xidan","PS-MIG-REVENUE","2026-12-26","revenue",True,False),
        ("goal_traffic","bj-xidan","PS-MIG-TRAFFIC","2026-12-26","traffic",True,True),
        ("missing_goal","ec-xujiahui","PS-MIG-MISSING","2026-12-26","profit",True,False),
        ("private","ec-xujiahui","PS-MIG-PRIVATE","2026-12-26","profit",True,True),
        ("revoked_draft","ec-xujiahui",TRENCH,"2026-12-26","inventory",False,False),
    )
    with TestClient(create_app(path,provider=provider,weather=Weather(clock=lambda:CLOCK))) as client:
        for name,store,strategy,day,goal,saved,analysis in cases:
            scope=context(store)
            response=client.post("/api/smart/run",json={**scope,"mode":"replay","day":day,"strategy_id":strategy,"version":1})
            response.raise_for_status()
            run=response.json()
            assert "goal" not in run and "source_store" not in run and all("code" not in row for row in run["conditions"])
            base="/api/smart/"+run["id"]
            if analysis:
                client.post(base+"/analyze",json=scope).raise_for_status()
            if saved:
                client.post(base+"/save",json=scope).raise_for_status()
            record[name]={"id":run["id"],"store":store,"goal":goal,"saved":saved,"analyzed":analysis}
    write(manifest,record)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest() if value else None


def snapshot_rows(path):
    with closing(sqlite3.connect(str(path))) as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        return {key:(saved,raw,analysis) for key,saved,raw,analysis in db.execute(
            "SELECT id,saved_at,snapshot,analysis FROM smart_runs"
        )}


def probe(path, manifest, strict=False):
    database=Database(path)
    records=json.loads(manifest.read_text(encoding="utf-8"))
    original=snapshot_rows(path)
    provider=Recorder()
    report={"previous_schema":"PS-MATCH-1","read_with":RULES_VERSION,"network_requests":0,"cases":{}}
    with TestClient(create_app(path,provider=provider,weather=Weather(clock=lambda:CLOCK)),raise_server_exceptions=False) as client:
        for key,item in records.items():
            scope=context(item["store"])
            identity=item["id"]
            old=json.loads(original[identity][1])
            output={"old_missing":[key for key in ("goal","source_store","conditions.code")
                                   if (any("code" not in v for v in old["conditions"]) if key=="conditions.code" else key not in old)],
                    "old_decision":old["decision"],"old_goal":old["strategy"]["context"].get("goal"),
                    "old_snapshot_sha256":digest(original[identity][1]),"old_analysis_sha256":digest(original[identity][2])}
            if item["saved"]:
                listed=client.post("/api/smart/history",json=scope)
                shown=client.post("/api/smart/history",json={**scope,"run_id":identity})
                view=shown.json() if shown.is_success else {}
                output.update(list_http=listed.status_code,listed=any(x["id"]==identity for x in listed.json()),
                              detail_http=shown.status_code,goal=view.get("goal"),current_decision=view.get("decision"),
                              recorded_decision=view.get("recorded_decision"),facts_goal=next(
                                  (x for x in view.get("facts",[]) if x.startswith("经营目标")),None),
                              has_analysis=view.get("analysis") is not None,private_exposed=PRIVATE in shown.text,
                              projection_same=view.get("projection")==old["projection"])
                if strict:
                    assert output["listed"] and shown.status_code==200
                    assert next(item for item in listed.json() if item["id"]==identity)["decision"]==view["decision"]
                    assert output["projection_same"] and output["recorded_decision"]==old["decision"]
                    assert view["goal"]==item["goal"] and CAPTIONS[item["goal"]] in output["facts_goal"]
                    assert output["has_analysis"]==(item["analyzed"] and view["decision"]==old["decision"])
                    assert all(row["code"]=="unknown" for row in view["conditions"])
                    assert [row["state"] for row in view["conditions"]]==[row["state"] for row in old["conditions"]]
                    assert not view["source_store"] and not output["private_exposed"]
            elif key!="revoked_draft":
                base="/api/smart/"+identity
                analyzed=client.post(base+"/analyze",json=scope)
                saved=client.post(base+"/save",json=scope)
                fetched=client.post("/api/smart/history",json={**scope,"run_id":identity})
                output.update(analyze_http=analyzed.status_code,save_http=saved.status_code,read_http=fetched.status_code)
                if analyzed.is_success:
                    data=provider.payloads[-1]
                    output.update(model_goal=data["context"]["goal"],model_has_private=PRIVATE in dump(data))
                if strict:
                    assert analyzed.status_code==saved.status_code==fetched.status_code==200
                    assert output["model_goal"]==item["goal"] and not output["model_has_private"]
                    assert saved.json()==fetched.json() and fetched.json()["projection"]==old["projection"]
                    assert CAPTIONS[item["goal"]] in dump(fetched.json()["analysis"]["local_explanation"])
            report["cases"][key]=output
        if strict:
            foreign=context("ec-xujiahui")
            with database.connect(write=True) as db:
                fields=db.execute("SELECT data FROM experience_versions WHERE experience_id=?",(TRENCH,)).fetchone()[0]
                insert_version(db,TRENCH,2,Experience.model_validate_json(fields),[],"manual","2026-12-28T01:00:00+00:00")
                db.execute("UPDATE experiences SET current_version=2 WHERE id=?",(TRENCH,))
            base="/api/smart/"+records["revoked_draft"]["id"]
            blocked=[client.post(base+"/analyze",json=foreign).status_code,client.post(base+"/save",json=foreign).status_code]
            saved=client.post("/api/smart/history",json={**foreign,"run_id":records["shanghai_saved"]["id"]})
            assert blocked==[404,404] and saved.is_success and PRIVATE not in saved.text
            assert client.post("/api/smart/history",json={**context("bj-xidan"),"run_id":records["shanghai_saved"]["id"]}).status_code==404
            report["revocation"]={"draft_analyze_and_save":blocked,"saved_detail":saved.status_code,"cross_target_scope":404}
    after=snapshot_rows(path)
    report["saved_rows_byte_identical"]=all(original[item["id"]]==after[item["id"]] for item in records.values() if item["saved"])
    assert report["saved_rows_byte_identical"]
    if strict:
        assert report["cases"]["shanghai_saved"]["current_decision"]!=report["cases"]["shanghai_saved"]["recorded_decision"]
    return report


def unpack_create(archive, directory, database, manifest):
    with ZipFile(archive) as packed:
        assert not packed.testzip()
        packed.extractall(directory)
    env={k:v for k,v in os.environ.items() if not k.startswith(("DEEPSEEK_","PARALLELSTORE_"))}
    env.update(PYTHONPATH=str(directory),PYTHONDONTWRITEBYTECODE="1",PYTHONIOENCODING="utf-8")
    args=[sys.executable,str(Path(__file__).resolve()),"seed",str(database.resolve()),str(manifest.resolve())]
    subprocess.run(args,cwd=directory,env=env,check=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="command",required=True)
    seed=sub.add_parser("seed")
    prepare=sub.add_parser("prepare")
    prepare.add_argument("archive",type=Path)
    prepare.add_argument("directory",type=Path)
    audit=sub.add_parser("audit")
    audit.add_argument("output",type=Path)
    audit.add_argument("--strict",action="store_true")
    for command in (seed,prepare,audit):
        command.add_argument("database",type=Path)
        command.add_argument("manifest",type=Path)
    args=parser.parse_args()
    if args.command=="seed":
        create_old(args.database,args.manifest)
    elif args.command=="prepare":
        unpack_create(args.archive,args.directory,args.database,args.manifest)
    else:
        report=probe(args.database,args.manifest,args.strict)
        write(args.output,report)
        print("Version checked:",report["read_with"],"older saved rows unchanged:",report["saved_rows_byte_identical"],
              "cases:",len(report["cases"]))


if __name__=="__main__":
    main()
