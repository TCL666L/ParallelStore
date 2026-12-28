
"""企业数据迁移前验证旧库并创建一次本地 SQLite 在线备份。"""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

from backend.db import BINDING_MIGRATION, OFFER_MIGRATION, database_path


def check(db):
    if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise RuntimeError("SQLite 完整性检查失败，已停止迁移。")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise RuntimeError("SQLite 外键检查失败，已停止迁移。")


from backend.smart_seed import HISTORY_MARKER, MARKER as SMART_MIGRATION


def prepare_backup(path, smart=False, history=False, pilots=False, pilot_integrity=False):
    path = Path(path).resolve()
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source:
        table = source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='enterprise_dataset'").fetchone()
        if table and source.execute("SELECT 1 FROM enterprise_dataset WHERE id=1").fetchone():
            initialized = source.execute("SELECT COUNT(*) FROM initialization WHERE name IN (?,?)", (BINDING_MIGRATION,OFFER_MIGRATION)).fetchone()[0] == 2
            if smart:
                initialized &= bool(source.execute("SELECT 1 FROM initialization WHERE name=?",(SMART_MIGRATION,)).fetchone())
            if history:
                initialized &= bool(source.execute("SELECT 1 FROM initialization WHERE name=?",(HISTORY_MARKER,)).fetchone())
            if pilots:
                initialized &= bool(source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='verified_pilots'").fetchone())
            if pilot_integrity:
                initialized &= bool(source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pilot_adoptions'").fetchone())
            if initialized:
                return None
        return backup_snapshot(source,path,"pilot-integrity" if pilot_integrity else "verified-pilots" if pilots else "smart-history" if history else "smart" if smart else "offer-evidence")


def backup_snapshot(source, path, revision):
    check(source)
    directory = path.parent / "backups"
    directory.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%fZ")
    destination = directory / f"{path.stem}-before-{revision}-{stamp}.sqlite3"
    with destination.open("xb"):
        pass
    try:
        with closing(sqlite3.connect(str(destination))) as target:
            source.backup(target)
            check(target)
    except (OSError, sqlite3.Error, RuntimeError):
        destination.unlink(missing_ok=True)
        raise
    return destination


if __name__ == "__main__":
    backup = prepare_backup(database_path(), smart=True, history=True, pilots=True, pilot_integrity=True)
    if backup:
        print("SQLite pre-migration backup verified: " + backup.name)
