import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .evidence import demo_strategy_type, simulation_exclusion, simulation_price_valid
from .models import Experience, missing_fields

ROOT = Path(__file__).resolve().parents[1]
BINDING_MIGRATION = "stage03_1_product_eligibility"
OFFER_MIGRATION = "stage03_2_offer_eligibility"


class ProjectError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def database_path():
    return Path(os.environ.get("PARALLELSTORE_DB") or ROOT / "data" / "parallelstore.sqlite3")


class Database:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def connect(self, write=False):
        connection = sqlite3.connect(str(self.path), timeout=8)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            if write:
                connection.execute("BEGIN IMMEDIATE")
            yield connection
            if write:
                connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
            for schema in ("schema.sql", "enterprise.sql", "smart.sql", "pilots.sql", "pilot_integrity.sql"):
                db.executescript(Path(__file__).with_name(schema).read_text(encoding="utf-8"))
        from .seed import REGIONS, STORES
        with self.connect(write=True) as db:
            db.executemany("INSERT OR IGNORE INTO regions VALUES (?,?,?)", REGIONS)
            db.executemany("INSERT OR IGNORE INTO stores VALUES (?,?,?,?,?)", STORES)
            recheck_existing_prices(db)
            recheck_existing_prices(db, BINDING_MIGRATION)
            recheck_existing_prices(db, OFFER_MIGRATION)
            from .pilot_adoption import retain_legacy_claims
            retain_legacy_claims(db)


def recheck_existing_prices(db, marker="stage02_2_price_eligibility"):
    """旧版本的推演标记按新规则复核，保留已确认内容和历史快照。"""
    if db.execute("SELECT 1 FROM initialization WHERE name=?", (marker,)).fetchone():
        return
    rows = db.execute("SELECT * FROM experience_versions").fetchall()
    for row in rows:
        experience = Experience.model_validate_json(row["data"])
        eligible = simulation_price_valid(experience, json.loads(row["transcript"]), row["provenance"])
        if bool(row["supports_simulation"]) != eligible:
            db.execute("UPDATE experience_versions SET supports_simulation=? WHERE experience_id=? AND version=?",
                       (int(eligible), row["experience_id"], row["version"]))
    db.execute("INSERT INTO initialization VALUES (?,?)", (marker, now()))


def validate_scope(db, scope, writable=False):
    row = db.execute(
        "SELECT * FROM stores WHERE region_id=? AND id=? AND manager_id=?",
        (scope.region, scope.store_id, scope.manager_id),
    ).fetchone()
    if row is None:
        raise ProjectError(422, "该店长与当前区域、门店不匹配。")
    if writable and scope.role != "manager":
        raise ProjectError(403, "请切换到所属门店的店长演示身份进行编辑或确认。")
    return row


def insert_version(db, experience_id, version, experience, transcript, provenance, stamp):
    eligible = simulation_price_valid(experience, transcript, provenance)
    db.execute(
        """INSERT INTO experience_versions
           (experience_id, version, data, transcript, provenance, category, supports_simulation, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (experience_id, version, experience.model_dump_json(), dump(transcript),
         provenance, experience.category, int(eligible), stamp),
    )


def region_progress(db, region, as_of=None):
    if not db.execute("SELECT 1 FROM regions WHERE id=?", (region,)).fetchone():
        raise ProjectError(404, "区域不存在。")
    query = """SELECT COUNT(DISTINCT e.store_id), COUNT(*), COALESCE(SUM(v.supports_simulation), 0)
               FROM experiences e JOIN experience_versions v ON v.experience_id=e.id
               WHERE e.region_id=?"""
    if as_of is None:
        query += " AND v.version=e.current_version"
        arguments = (region,)
    else:
        query += """ AND date(e.created_at,'+8 hours')<=?
                     AND v.version=(SELECT MAX(h.version) FROM experience_versions h
                                    WHERE h.experience_id=e.id AND date(h.updated_at,'+8 hours')<=?)"""
        arguments = (region,as_of,as_of)
    stores, total, eligible = db.execute(query,arguments).fetchone()
    requirements = [
        {"key": "stores", "label": "已贡献门店", "count": stores, "required": 2, "unit": "家", "reason": "至少需要 2 家不同门店贡献经验。"},
        {"key": "experiences", "label": "已确认经验", "count": total, "required": 2, "unit": "条", "reason": "至少需要 2 条当前有效的已确认经验。"},
        {"key": "eligible", "label": "可推演经验", "count": eligible, "required": 1, "unit": "条", "reason": "至少需要 1 条已执行、当前适用且具备单件价格参数的经验。"},
    ]
    reasons = [item["reason"] for item in requirements if item["count"] < item["required"]]
    return {"open": not reasons, "criteria": requirements, "reasons": reasons}


CURRENT_ROWS = """
SELECT e.*, s.name store_name, s.manager_name, r.name region_name, v.*
FROM experiences e
JOIN stores s ON s.id=e.store_id
JOIN regions r ON r.id=e.region_id
JOIN experience_versions v ON v.experience_id=e.id
"""


def experience_row(row, detail=False):
    result = {key: row[key] for key in (
        "id", "region_id", "region_name", "store_id", "store_name", "manager_id",
        "manager_name", "created_at", "updated_at", "version", "current_version",
        "verification", "provenance",
    )}
    result["is_demo"] = bool(row["is_demo"])
    result["supports_simulation"] = bool(row["supports_simulation"])
    values = json.loads(row["data"])
    if detail:
        transcript = json.loads(row["transcript"])
        experience = Experience.model_validate(values)
        if row["provenance"] == "demo" and values["category"] == "价格促销":
            values["execution_status"] = experience.execution_status or "active"
            values["strategy_type"] = experience.strategy_type or demo_strategy_type(experience)
        result["experience"] = values
        result["missing_fields"] = missing_fields(values)
        result["transcript"] = transcript
        result["simulation_reason"] = simulation_exclusion(experience, transcript, row["provenance"])
    else:
        result.update({key: values[key] for key in ("title", "category", "product", "scenario", "action")})
    return result


def get_experience(db, region, experience_id, version=None):
    condition = "v.version=e.current_version" if version is None else "v.version=?"
    params = [region, experience_id] if version is None else [region, experience_id, version]
    row = db.execute(CURRENT_ROWS + " WHERE e.region_id=? AND e.id=? AND " + condition, params).fetchone()
    if row is None:
        raise ProjectError(404, "在当前区域找不到该经验或版本。")
    return row
