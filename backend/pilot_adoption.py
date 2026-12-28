
"""采用记录与活动绑定。相同折扣只证明活动相符，不能证明采用来源。"""
import json
from datetime import datetime
from uuid import uuid4

from .db import ProjectError, dump
from .weather import LOCAL


def parse_stamp(value):
    moment=datetime.fromisoformat(value.replace("Z","+00:00"))
    if moment.tzinfo is None:
        moment=moment.replace(tzinfo=LOCAL)
    return moment


def local_date(value):
    return parse_stamp(value).astimezone(LOCAL).date().isoformat()


def pricing(policy):
    return dump({key:policy[key] for key in ("strategy_type","discount_pct","markdown_amount")})


def earliest_start(source):
    return max(day for day in (
        source.get("earliest"),local_date(source["effective_at"]),
        local_date(source["shared_at"]) if source["shared_at"] else None
    ) if day is not None)


def verify_start(source,start):
    if start<local_date(source["effective_at"]):
        raise ProjectError(422,"试点开始早于来源经验实际使用版本的生效日期（北京时间）。")
    if source["shared_at"] and start<local_date(source["shared_at"]):
        raise ProjectError(422,"试点开始早于来源经验此版本的跨区授权日期（北京时间）。")
    if source.get("earliest") and start<source["earliest"]:
        raise ProjectError(422,"试点开始早于已保存智能推演的日期。")


def recorded_plan(db,source,locator,actor,at,start,end,evidence_type):
    # 日期台账只有日粒度，须在试点开始日零点前把采用关系写入系统。
    verify_start(source,start)
    if at.astimezone(LOCAL).date().isoformat()>=start:
        raise ProjectError(422,"采用凭据需要在试点开始日前记录。")
    if (parse_stamp(source["effective_at"])>at or
        source["shared_at"] and parse_stamp(source["shared_at"])>at or
        parse_stamp(source["saved_at"])>at or source.get("earliest") and
        source["earliest"]>at.astimezone(LOCAL).date().isoformat()):
        raise ProjectError(422,"采用记录时间早于经验生效、跨区授权或推演保存时间。")
    plan_id="ADOPT-"+uuid4().hex[:14].upper()
    values=(plan_id,source["experience_id"],source["version"],source["contributor_id"],source["source_store"],
            source["store_id"],source["sku"],source["goal"],pricing(source["policy"]),start,end,
            at.isoformat(timespec="seconds"),actor,evidence_type,source["effective_at"],source["shared_at"],
            locator.run_id if locator.kind=="smart" else None,locator.run_id if locator.kind=="manual" else None)
    db.execute("""INSERT INTO pilot_adoptions(id,experience_id,version,contributor_id,source_store,store_id,sku,goal,policy,
                start,end,adopted_at,recorded_by,evidence_type,version_effective_at,shared_at,smart_id,simulation_id)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(experience_id,version,store_id,sku,start,end) DO NOTHING""",values)


def attach_plan(db,source,trial_id,start,end):
    row=db.execute("""SELECT id,pilot_id FROM pilot_adoptions
        WHERE experience_id=? AND version=? AND contributor_id=? AND source_store=? AND store_id=? AND sku=?
        AND goal=? AND policy=? AND start=? AND end=? AND date(adopted_at,'+8 hours')<start
        AND julianday(version_effective_at)<=julianday(adopted_at)
        AND (shared_at IS NULL OR julianday(shared_at)<=julianday(adopted_at))""",
        (source["experience_id"],source["version"],source["contributor_id"],source["source_store"],source["store_id"],
         source["sku"],source["goal"],pricing(source["policy"]),start,end)).fetchone()
    if not row or row["pilot_id"]:
        return None
    db.execute("UPDATE pilot_adoptions SET pilot_id=? WHERE id=?",(trial_id,row["id"]))
    return row["id"]


def bind_activity(db,trial,facts,when):
    """活动归属有唯一约束，绑过的活动不会因复验或换版重新分配。"""
    if not trial["adoption_id"]:
        return "unproven"
    if not facts["coverage_complete"] or facts["evidence"]!="ready":
        return "pending"
    activity=facts["activity"]
    existing=db.execute("SELECT * FROM pilot_activity_claims WHERE activity_id=? OR pilot_id=?",
                        (activity,trial["id"])).fetchall()
    if existing:
        return "confirmed" if len(existing)==1 and existing[0]["activity_id"]==activity and existing[0]["pilot_id"]==trial["id"] else "conflict"
    db.execute("INSERT INTO pilot_activity_claims VALUES (?,?,?)",(activity,trial["id"],when))
    return "confirmed"


def retain_legacy_claims(db):
    """已提名旧记录不可改写；占用其原活动，防止重新提名同一营销成果。"""
    rows=db.execute("""SELECT p.id,p.store_id,p.sku,p.start,p.end,p.validation,n.nominated_at FROM pilot_nominations n
        JOIN verified_pilots p ON p.id=n.pilot_id LEFT JOIN pilot_activity_claims c ON c.pilot_id=p.id
        WHERE c.pilot_id IS NULL AND p.validation IS NOT NULL ORDER BY n.nominated_at,p.id""").fetchall()
    for row in rows:
        proof=json.loads(row["validation"])
        if not proof.get("activity"):
            continue
        activity=db.execute("""SELECT id FROM enterprise_marketing WHERE id=? AND store_id=? AND product_id=?
            AND starts_on<=? AND ends_on>=?""",
            (proof["activity"],row["store_id"],row["sku"],row["start"],row["end"])).fetchone()
        if activity:
            db.execute("INSERT OR IGNORE INTO pilot_activity_claims VALUES (?,?,?)",(activity["id"],row["id"],row["nominated_at"]))
