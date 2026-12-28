
"""用既有合成活动演示验证和奖励，发布记录仍走正式试点规则。"""
from datetime import date, datetime, time, timedelta, timezone

from . import smart
from .contributions import Review
from .db import Database, database_path, dump, insert_version
from .models import BusinessContext, Experience, Scope
from .pilot_effect import check_trial
from .pilot_adoption import recorded_plan
from .pilot_trials import Locator, PilotInput, current_time, local_day, nominate, register, review_trial, source_details, stamp, verify_trial
from .weather import LOCAL, Weather

MARKER = "verified_pilot_demo_v1"
TRENCH = "PS-SMART-TRENCH"
VERSIONED = "PS-PILOT-TRENCH"


def at_day(day):
    return datetime.combine(day,time(10),tzinfo=LOCAL).astimezone(timezone.utc)


def style_card(db,version,day):
    card=Experience(title=f"合成演示：跨店风衣直降经验 V{version}",category="价格促销",product="通勤风衣",
                    action="通勤风衣每件减三十元",strategy_type="unit_markdown",markdown_amount=30,
                    execution_status="active",business_context=BusinessContext(product_id="SKU-TRENCH",category_id="trench",
                                                                               goal="inventory",combined_marketing=False))
    timestamp=stamp(at_day(day))
    if version==1:
        db.execute("INSERT INTO experiences VALUES (?,?,?,?,1,1,?)",(VERSIONED,"beijing","bj-xidan","m-linqiao",timestamp))
    insert_version(db,VERSIONED,version,card,[{"role":"demo","text":card.action}],"demo",timestamp)
    db.execute("UPDATE experiences SET current_version=? WHERE id=?",(version,VERSIONED))
    db.execute("INSERT INTO experience_sharing VALUES (?,?,?)",(VERSIONED,version,timestamp))


def candidates(db,bound,weather):
    sql="""SELECT a.*,b.store_id AS control,s.region_id,s.manager_id FROM enterprise_marketing a
        JOIN enterprise_marketing b ON b.cohort=a.cohort AND b.implemented=0
        JOIN stores s ON s.id=a.store_id
        WHERE a.product_id='SKU-TRENCH' AND a.implemented=1 AND a.concurrent=0
        AND a.ends_on<=? AND s.region_id IN ('beijing','east') ORDER BY a.starts_on,a.id"""
    for row in db.execute(sql,(bound,)):
        scope=Scope(region=row["region_id"],store_id=row["store_id"],manager_id=row["manager_id"],role="regional")
        pilot={"start":row["starts_on"],"end":row["ends_on"],"store_id":row["store_id"],"control_id":row["control"],
               "sku":"SKU-TRENCH","goal":"inventory","data_source":"synthetic","extra_cents":None,
               "policy":{"strategy_type":"unit_markdown","discount_pct":None,"markdown_amount":30}}
        proof=check_trial(db,pilot,date.fromisoformat(bound))
        if proof["evidence"]!="ready":
            continue
        start=date.fromisoformat(row["starts_on"])
        for gap in range(1,8):
            day=start-timedelta(days=gap)
            request=smart.RunInput(scope=scope,target_store=row["store_id"],mode="replay",day=day,strategy_id=TRENCH,version=1)
            run=smart.build_run(db,request,weather)
            if run["decision"]=="trial":
                yield {"scope":scope,"day":day,"pilot":pilot,"effect":proof["effect"]}
                break


def prepare_demo_adoption(db,scope,day,start,end,source,version,weather,slug):
    # 在合成计划日生成可复算推演并登记采用；不读取试点后结果决定凭据内容。
    dataset=db.execute("SELECT data_source FROM enterprise_dataset WHERE id=1").fetchone()
    if not dataset or dataset["data_source"]!="synthetic":
        raise ValueError("只允许在明确合成的演示库创建模拟采用凭据。")
    at=at_day(day)
    request=smart.RunInput(scope=scope,target_store=scope.store_id,mode="replay",day=day,strategy_id=source,version=version)
    run=smart.build_run(db,request,weather)
    if run["decision"]!="trial":
        return None
    identity="SP-PILOT-DEMO-"+slug.upper()
    created=stamp(at)
    db.execute("""INSERT OR IGNORE INTO smart_runs(id,region_id,store_id,strategy_id,version,created_at,saved_at,snapshot)
               VALUES(?,?,?,?,?,?,?,?)""",(identity,scope.region,scope.store_id,source,version,created,created,dump(run)))
    locator=Locator(kind="smart",run_id=identity)
    detail=source_details(db,scope,locator)
    recorded_plan(db,detail,locator,scope.manager_id,at,start,end,"synthetic")
    return identity


def create_demo_trial(db,sample,slug,source,version,weather,action="review"):
    trial=sample["pilot"]
    scope=sample["scope"]
    if db.execute("""SELECT 1 FROM verified_pilots WHERE store_id=? AND sku=? AND start<=? AND end>=?
                  UNION ALL SELECT 1 FROM pilots WHERE store_id=? AND start<=? AND end>=?""",
                  (scope.store_id,trial["sku"],trial["end"],trial["start"],scope.store_id,trial["end"],trial["start"])).fetchone():
        return False
    identity=prepare_demo_adoption(db,scope,sample["day"],trial["start"],trial["end"],source,version,weather,slug)
    if not identity:
        return False
    data=PilotInput(scope=scope,source={"kind":"smart","run_id":identity},start=trial["start"],end=trial["end"],
                   control_id=trial["control_id"],note="合成演示记录。经营观察来自既有演示台账。")
    identifier=register(db,data,at_day(sample["day"]),"VT-DEMO-"+slug.upper())
    if action!="registered":
        reviewed_at=at_day(date.fromisoformat(trial["end"])+timedelta(days=1))
        result=verify_trial(db,scope,identifier,reviewed_at)
        if action!="pending":
            state=("insufficient" if result["evidence"]!="ready" else
                   "effective" if result["goal_met"] else "ineffective")
            review_trial(db,scope,identifier,Review(state=state,note="合成演示复核，结论由当时的经营样本及目标核验产生。"),reviewed_at)
            if action=="nominate" and state=="effective":
                nominate(db,scope,identifier,reviewed_at)
    return True


def initialize_pilot_demo(database,clock=None):
    clock=clock or current_time
    weather=Weather(clock=clock)
    today=local_day(clock())
    with database.connect(write=True) as db:
        dataset = db.execute("SELECT first_day,last_day FROM enterprise_dataset WHERE id=1 AND data_source='synthetic'").fetchone()
        entry = db.execute("SELECT current_version,is_demo FROM experiences WHERE id=?",(TRENCH,)).fetchone()
        if not dataset or not entry or tuple(entry)!=(1,1) or db.execute(
            "SELECT 1 FROM initialization WHERE name=?",(MARKER,)).fetchone():
            return 0
        samples=list(candidates(db,min(dataset["last_day"],(today-timedelta(days=1)).isoformat()),weather))
        used=set()
        def select(slug,predicate,source=TRENCH,version=1,action="review",after=None):
            for index,sample in enumerate(samples):
                if (index in used or after and sample["day"]<after or not predicate(sample)
                    or not create_demo_trial(db,sample,slug,source,version,weather,action)):
                    continue
                used.add(index)
                return sample
            return None

        positive=lambda s:s["scope"].store_id!="bj-xidan" and s["effect"]["net_cents"]>0 and s["effect"]["incremental_units"]>0
        select("positive",positive,action="nominate")
        style_card(db,1,date.fromisoformat(dataset["first_day"]))
        early=select("v1-tradeoff",lambda s:s["effect"]["incremental_units"]>0 and
                     s["effect"]["incremental_revenue_cents"]>0>s["effect"]["incremental_gross_cents"],
                     source=VERSIONED,version=1)
        boundary=(date.fromisoformat(early["pilot"]["end"])+timedelta(days=1)
                  if early else date.fromisoformat(dataset["first_day"])+timedelta(days=7))
        if boundary<today:
            style_card(db,2,boundary)
            select("v2-inventory-loss",lambda s:s["effect"]["incremental_units"]>0>s["effect"]["net_cents"],
                   source=VERSIONED,version=2,after=boundary)
        select("ineffective",lambda s:s["effect"]["incremental_units"]<=0)
        select("awaiting-review",lambda s:True,action="pending")
        if samples:
            # 使用实际样本的合规推演，再登记已完成但没有执行记录的另一段历史与未来计划。
            sample=samples[-1]
            pilot=sample["pilot"]
            next_day=date.fromisoformat(pilot["end"])+timedelta(days=4)
            new_end=next_day+timedelta(days=2)
            if new_end<today:
                shifted={**sample,"pilot":{**pilot,"start":next_day.isoformat(),"end":new_end.isoformat()}}
                create_demo_trial(db,shifted,"insufficient",TRENCH,1,weather)
            planned={**sample,"pilot":{**pilot,"start":today.isoformat(),"end":(today+timedelta(days=3)).isoformat()}}
            create_demo_trial(db,planned,"in-progress",TRENCH,1,weather,"registered")
        db.execute("INSERT INTO initialization VALUES (?,?)",(MARKER,stamp(clock())))
        return db.execute("SELECT COUNT(*) FROM verified_pilots WHERE id LIKE 'VT-DEMO-%'").fetchone()[0]


if __name__=="__main__":
    print("Verified pilot demos:",initialize_pilot_demo(Database(database_path())))
