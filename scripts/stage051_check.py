
"""从实际 Stage 05 ZIP 验证 SQLite 升级与已提名活动的唯一归属。"""
import argparse
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import date,datetime,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.pilot_seed import initialize_pilot_demo
from backend.smart_seed import initialize_history_demo, initialize_smart
from backend.weather import Weather
from scripts.backup_database import check, prepare_backup
from scripts.enterprise_check import new_database

NOW=datetime(2026,12,28,5,tzinfo=timezone.utc)
EAST={"region":"east","store_id":"ec-xujiahui","manager_id":"m-shennan","role":"regional"}


def legacy_seed(path):
    database,_=new_database(path,date(2026,12,26))
    initialize_smart(database)
    initialize_history_demo(database)
    assert initialize_pilot_demo(database,lambda:NOW)==7
    with TestClient(create_app(path,weather=Weather(clock=lambda:NOW))) as client:
        assert client.get("/openapi.json").json()["info"]["version"]=="5.0.0"
        prior=client.post("/api/verified-pilots/VT-DEMO-POSITIVE/detail",json=EAST).json()
        assert prior["nomination"]["amount_cents"]==10010


def snapshot(path):
    with closing(sqlite3.connect(str(path))) as db:
        check(db)
        names=[row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        return {key:db.execute('SELECT * FROM "'+key+'" ORDER BY rowid').fetchall() for key in names}


def migrate(archive,folder):
    code=folder/"old"
    code.mkdir()
    with ZipFile(archive) as legacy:
        assert not legacy.testzip()
        legacy.extractall(code)
    path=folder/"old.db"
    env={k:v for k,v in os.environ.items() if not k.startswith(("PARALLELSTORE_","DEEPSEEK_"))}
    env.update(PYTHONPATH=str(code),PYTHONDONTWRITEBYTECODE="1",PYTHONIOENCODING="utf-8")
    subprocess.run([sys.executable,str(Path(__file__).resolve()),"--seed",str(path)],cwd=code,env=env,check=True)
    before=snapshot(path)
    backup=prepare_backup(path,smart=True,history=True,pilots=True,pilot_integrity=True)
    assert backup and snapshot(backup)==before
    with TestClient(create_app(path,weather=Weather(clock=lambda:NOW))) as client:
        route="/api/verified-pilots/VT-DEMO-POSITIVE"
        detail=client.post(route+"/detail",json=EAST).json()
        assert detail["nominated_cents"]==10010 and not detail["adoption_verified"]
        duplicate=client.post(route+"/nominate",json=EAST).json()
        assert duplicate["duplicate"] and duplicate["nomination"]["amount_cents"]==10010
        pending=client.post("/api/verified-pilots/VT-DEMO-AWAITING-REVIEW/review",json={
                             "scope":EAST,"decision":{"state":"effective","note":"旧无签名回归。"}})
        assert pending.status_code==409
    with TestClient(create_app(path,weather=Weather(clock=lambda:NOW))) as client:
        assert client.get("/openapi.json").json()["info"]["version"]=="5.1.0"
    after=snapshot(path)
    assert all(after[name]==rows for name,rows in before.items())
    assert len(after["pilot_activity_claims"])==1 and not after["pilot_adoptions"]
    assert prepare_backup(path,smart=True,history=True,pilots=True,pilot_integrity=True) is None
    return {"source_version":"5.0.0","old_tables_byte_values_unchanged":len(before),
            "pilots_preserved":len(after["verified_pilots"]),"historic_nomination_cents":10010,
            "legacy_activity_claims":len(after["pilot_activity_claims"]),
            "old_unsigned_review_http":pending.status_code,"data_integrity":"ok","restart_idempotent":True}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed",type=Path)
    parser.add_argument("--previous",type=Path)
    parser.add_argument("--output",type=Path)
    args=parser.parse_args()
    if args.seed:
        legacy_seed(args.seed)
    else:
        assert args.previous and args.output
        with TemporaryDirectory(prefix="stage051-legacy-") as temporary:
            proof=migrate(args.previous,Path(temporary))
        args.output.write_text(json.dumps(proof,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        print(proof)
