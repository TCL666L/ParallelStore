"""试点复核和提名基于人工登记结果，独立于模拟收益。"""
import json
from datetime import date
from decimal import Decimal
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter
from pydantic import Field, model_validator

from .db import ProjectError, dump, now, region_progress, validate_scope
from .models import Record, Scope
from .operations import require_manager, saved_simulation

TrialState = Literal["effective", "ineffective", "insufficient"]


class TrialRegistration(Record):
    simulation_id: str = Field(min_length=1, max_length=40)
    strategy_key: str = Field(min_length=1, max_length=55)
    store_id: str = Field(min_length=1, max_length=40)
    start: date
    end: date

    @model_validator(mode="after")
    def valid_dates(self):
        if self.end < self.start:
            raise ValueError("试点结束日期不能早于开始日期。")
        return self


class TrialOutcome(Record):
    control_profit: Decimal = Field(ge=-100000000, le=100000000, decimal_places=2)
    trial_profit: Decimal = Field(ge=-100000000, le=100000000, decimal_places=2)
    extra_cost: Decimal = Field(ge=0, le=100000000, decimal_places=2)
    return_impact: Decimal = Field(ge=0, le=100000000, decimal_places=2)
    other_factors: str = Field(default="", max_length=500)

    def net(self):
        return self.trial_profit - self.control_profit - self.extra_cost - self.return_impact


class Review(Record):
    state: TrialState
    note: str = Field(min_length=2, max_length=500)


TRIALS = """SELECT p.*, trial_store.name trial_store_name, contributor.name contributor_store_name,
                   contributor.manager_name contributor_name
            FROM pilots p JOIN stores trial_store ON trial_store.id=p.store_id
            JOIN experiences e ON e.id=p.experience_id
            JOIN stores contributor ON contributor.id=e.store_id"""


def target_trial(db, region, identifier):
    row = db.execute(TRIALS + " WHERE p.region_id=? AND p.id=?", (region, identifier)).fetchone()
    if row is None:
        raise ProjectError(404, "当前区域没有该试点。")
    return row


def trial_view(row):
    result = dict(row)
    outcome = TrialOutcome.model_validate_json(row["outcome"]) if row["outcome"] else None
    result["outcome"] = outcome.model_dump(mode="json") if outcome else None
    result["net_benefit"] = float(outcome.net()) if outcome else None
    result["eligible"] = row["state"] == "effective" and outcome is not None and outcome.net() > 0
    result["is_demo"] = True
    return result


def register(db, scope, registration):
    require_manager(db, scope)
    record = saved_simulation(db, scope.region, registration.simulation_id)
    strategy = next((row["source"] for row in record["result"]["stores"]
                     if row["key"] == registration.strategy_key and row["source"]), None)
    if strategy is None:
        raise ProjectError(422, "请选择已保存模拟中实际采用的经验策略。")
    if not db.execute("SELECT 1 FROM stores WHERE region_id=? AND id=?",
                      (scope.region, registration.store_id)).fetchone():
        raise ProjectError(422, "试用门店须属于当前区域。")
    dates = (registration.start.isoformat(), registration.end.isoformat())
    duplicate = db.execute("""SELECT id FROM pilots
        WHERE region_id=? AND experience_id=? AND version=? AND store_id=? AND start=? AND end=?""",
        (scope.region, strategy["id"], strategy["version"], registration.store_id, *dates)).fetchone()
    if duplicate:
        return {**trial_view(target_trial(db, scope.region, duplicate["id"])), "duplicate": True}
    from .enterprise import product_catalog
    from .models import Experience
    from .pilot_trials import overlap
    from .smart_conditions import resolve_sku

    data = db.execute("SELECT data FROM experience_versions WHERE experience_id=? AND version=?",
                      (strategy["id"],strategy["version"])).fetchone()
    if data:
        product,_ = resolve_sku(Experience.model_validate_json(data[0]),product_catalog(db))
        if product:
            overlap(db,registration.store_id,product["id"],*dates,include_legacy=False)
    identifier = "PILOT-" + uuid4().hex[:12].upper()
    db.execute("""INSERT INTO pilots
        (id,region_id,simulation_id,experience_id,version,store_id,start,end,created_at)
        VALUES (?,?,?,?,?,?,?,?,?)""",
        (identifier, scope.region, record["id"], strategy["id"], strategy["version"], registration.store_id, *dates, now()))
    return {**trial_view(target_trial(db, scope.region, identifier)), "duplicate": False}


def counters(db, region):
    return [dict(row) for row in db.execute("""
        WITH exp AS (
          SELECT store_id, COUNT(*) AS total FROM experiences WHERE region_id=? GROUP BY store_id
        ), adoption AS (
          SELECT e.store_id, COUNT(*) AS total
          FROM simulation_strategies a JOIN simulations s ON a.simulation_id=s.id
          JOIN experiences e ON e.id=a.experience_id WHERE s.region_id=? GROUP BY e.store_id
        ), pilot AS (
          SELECT e.store_id, COUNT(*) AS total, SUM(p.state='effective') AS effective,
                 SUM(p.nominated_at IS NOT NULL) AS nominated
          FROM pilots p JOIN experiences e ON e.id=p.experience_id
          WHERE p.region_id=? GROUP BY e.store_id
        )
        SELECT s.id,s.name,s.manager_name,COALESCE(exp.total,0) AS experiences,
               COALESCE(adoption.total,0) AS adopted,COALESCE(pilot.total,0) AS pilots,
               COALESCE(pilot.effective,0) AS effective,COALESCE(pilot.nominated,0) AS nominations
        FROM stores s LEFT JOIN exp ON exp.store_id=s.id
        LEFT JOIN adoption ON adoption.store_id=s.id LEFT JOIN pilot ON pilot.store_id=s.id
        WHERE s.region_id=? ORDER BY s.rowid
    """, (region, region, region, region))]


def router(database):
    routes = APIRouter()

    @routes.get("/api/regions/{region}/contributions")
    def overview(region: str):
        with database.connect() as db:
            region_progress(db, region)
            return {"contributors": counters(db, region), "trials": [
                trial_view(row) for row in db.execute(TRIALS + " WHERE p.region_id=? ORDER BY p.created_at DESC, p.id", (region,))
            ]}

    @routes.post("/api/pilots")
    def create(scope: Scope, trial: TrialRegistration):
        with database.connect(write=True) as db:
            return register(db, scope, trial)

    @routes.post("/api/pilots/{identifier}/outcome")
    def outcome(identifier: str, scope: Scope, result: TrialOutcome):
        with database.connect(write=True) as db:
            validate_scope(db, scope)
            row = target_trial(db, scope.region, identifier)
            if scope.role != "regional" and scope.store_id != row["store_id"]:
                raise ProjectError(403, "仅试用门店或区域经理可填写结果。")
            if row["state"] in ("effective", "ineffective") or row["nominated_at"]:
                raise ProjectError(409, "该试点已定稿，结果不可覆盖。")
            db.execute("UPDATE pilots SET outcome=?,state='pending',review_note=NULL,reviewed_by=NULL WHERE id=?",
                       (result.model_dump_json(), identifier))
            return trial_view(target_trial(db, scope.region, identifier))

    @routes.post("/api/pilots/{identifier}/review")
    def review(identifier: str, scope: Scope, decision: Review):
        with database.connect(write=True) as db:
            require_manager(db, scope)
            row = target_trial(db, scope.region, identifier)
            if row["state"] != "pending":
                raise ProjectError(409, "仅待复核的试点可复核。")
            if not row["outcome"] and decision.state != "insufficient":
                raise ProjectError(422, "请先填写实际试点结果。")
            db.execute("UPDATE pilots SET state=?,review_note=?,reviewed_by=? WHERE id=?",
                       (decision.state, decision.note, scope.manager_id, identifier))
            return trial_view(target_trial(db, scope.region, identifier))

    @routes.post("/api/pilots/{identifier}/nominate")
    def nominate(identifier: str, scope: Scope):
        with database.connect(write=True) as db:
            require_manager(db, scope)
            row = target_trial(db, scope.region, identifier)
            data = trial_view(row)
            if not data["eligible"] or not row["reviewed_by"]:
                raise ProjectError(422, "只有人工复核有效且扣除影响后的收益为正，才能提名。")
            if row["nominated_at"]:
                return {**data, "duplicate": True}
            db.execute("UPDATE pilots SET nominated_at=? WHERE id=?", (now(), identifier))
            return {**trial_view(target_trial(db, scope.region, identifier)), "duplicate": False}

    return routes
