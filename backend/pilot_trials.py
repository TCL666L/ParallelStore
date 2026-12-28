
"""实际试点登记、证据快照、人工复核与唯一提名。"""
import hashlib
import json
import os
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from statistics import mean
from typing import Literal, Optional
from uuid import uuid4

from fastapi import APIRouter
from pydantic import Field, model_validator

from . import enterprise, smart
from .contributions import Review
from .db import CURRENT_ROWS, ProjectError, dump, validate_scope
from .evidence import simulation_exclusion
from .models import Experience, Record, Scope
from .operations import require_manager, saved_simulation
from .pilot_adoption import attach_plan, bind_activity, earliest_start, recorded_plan, verify_start
from .pilot_effect import PRE_DAYS, check_trial, round_money
from .smart_conditions import compile_conditions, conditions_at, resolve_sku
from .weather import LOCAL

def configured_amount(name,default,maximum):
    value=int(os.environ.get(name,str(default)))
    if not 0<value<=maximum:
        raise ValueError("试点奖励演示配置超出允许范围："+name)
    return value


REWARD_RATE_BP = configured_amount("PARALLELSTORE_PILOT_REWARD_RATE_BP",500,10000)
REWARD_CAP_CENTS = configured_amount("PARALLELSTORE_PILOT_REWARD_CAP_CENTS",50000,100000000)
POLICY_FIELDS = ("id","version","title","store_name","region_name","strategy_type","discount_pct","markdown_amount")
TRIALS = """SELECT p.*,s.name target_name,c.name source_name,c.region_id origin_region,c.manager_name contributor_name,
    k.name control_name, k.region_id control_region, x.name product_name, n.nominated_at,n.nominated_by,
    n.amount_cents,n.basis_cents,n.rate_bp,n.cap_cents,a.id adoption_id,a.adopted_at,a.evidence_type,
    c.activity_id claim_activity,
    (SELECT COUNT(*) FROM pilot_evidence_history h WHERE h.pilot_id=p.id) history_count
    FROM verified_pilots p JOIN stores s ON s.id=p.store_id JOIN stores c ON c.id=p.source_store
    JOIN stores k ON k.id=p.control_id JOIN enterprise_products x ON x.id=p.sku
    LEFT JOIN pilot_nominations n ON n.pilot_id=p.id LEFT JOIN pilot_adoptions a ON a.pilot_id=p.id
    LEFT JOIN pilot_activity_claims c ON c.pilot_id=p.id"""


class Locator(Record):
    kind: Literal["smart","manual"]
    run_id: str = Field(min_length=3,max_length=40)
    target_store: Optional[str] = Field(None,max_length=40)
    strategy_key: Optional[str] = Field(None,max_length=55)


class PilotInput(Record):
    scope: Scope
    source: Locator
    start: date
    end: date
    control_id: str = Field(min_length=2,max_length=40)
    extra_cost: Optional[Decimal] = Field(None,ge=0,le=10000000,decimal_places=2)
    note: str = Field("",max_length=500)

    @model_validator(mode="after")
    def interval(self):
        if not (date(2000,1,1)<=self.start<=self.end<=date(2200,12,31) and (self.end-self.start).days<=90):
            raise ValueError("试点起止日期须有效，最长 91 天。")
        return self


class OptionsInput(Record):
    scope: Scope
    source: Locator
    start: Optional[date] = Field(None,ge=date(2000,1,1),le=date(2200,12,31))


class MemoInput(Record):
    scope: Scope
    note: str = Field("",max_length=500)


class ReviewInput(Record):
    scope: Scope
    decision: Review


def current_time():
    return datetime.now(timezone.utc)


def stamp(at):
    return at.isoformat(timespec="seconds")


def local_day(at):
    return at.astimezone(LOCAL).date()


def current_version(db, scope, identity, version):
    row = db.execute(CURRENT_ROWS + " WHERE e.id=? AND v.version=e.current_version",(identity,)).fetchone()
    if not row or row["version"]!=version:
        raise ProjectError(409,"来源经验已经换版，请使用当前版本重新推演。")
    shared_at=None
    if row["region_id"]!=scope.region:
        sharing=db.execute("SELECT approved_at FROM experience_sharing WHERE experience_id=? AND version=?",
                           (identity,version)).fetchone()
        if not sharing:
            raise ProjectError(404,"来源经验当前未授权给外区。")
        shared_at=sharing["approved_at"]
    card = smart.experience_data(row)
    if simulation_exclusion(card,json.loads(row["transcript"]),row["provenance"]):
        raise ProjectError(422,"来源经验不再符合单件策略执行条件。")
    return row,card,shared_at


def source_details(db, scope, source):
    require_manager(db,scope)
    if source.kind=="smart":
        raw = db.execute("SELECT * FROM smart_runs WHERE id=? AND region_id=? AND saved_at IS NOT NULL",
                         (source.run_id,scope.region)).fetchone()
        if not raw or (source.target_store and source.target_store!=raw["store_id"]):
            raise ProjectError(404,"找不到目标门店已保存的智能推演。")
        run = smart.read_snapshot(raw)
        if smart.decide(run)[0]!="trial" or not run["projection"]:
            raise ProjectError(422,"只有具备小范围试点建议的已保存智能推演可以登记。")
        target,policy,goal = raw["store_id"],run["strategy"],run["goal"]
        earliest,saved_at = run["day"],raw["saved_at"]
    else:
        run = saved_simulation(db,scope.region,source.run_id)
        target,goal = source.target_store,run["input"]["goal"]
        policy = next((record["source"] for record in run["result"]["stores"]
                       if record["key"]==source.strategy_key and record["source"]),None)
        if not target or not policy or policy.get("exploration_risk"):
            raise ProjectError(422,"请选择目标门店和已保存模拟中的匹配经验。")
        earliest,saved_at = None,run["created_at"]
    enterprise.store_info(db,target,scope.region)
    version,card,shared_at = current_version(db,scope,policy["id"],policy["version"])
    sku,_ = resolve_sku(card,enterprise.product_catalog(db))
    if not sku or (source.kind=="smart" and run["product"]["id"]!=sku["id"]):
        raise ProjectError(422,"来源经验缺少可核对的标准商品。")
    return {"store_id":target,"sku":sku["id"],"product":sku["name"],"goal":goal,
            "experience_id":version["id"],"version":version["version"],"source_store":version["store_id"],
            "contributor":version["manager_name"],"contributor_id":version["manager_id"],
            "policy":{key:policy[key] for key in POLICY_FIELDS if key in policy},"earliest":earliest,
            "effective_at":version["updated_at"],"shared_at":shared_at,"saved_at":saved_at}


def overlap(db,store,sku,start,end,include_legacy=True):
    existing = db.execute("""SELECT 1 FROM verified_pilots WHERE store_id=? AND sku=? AND start<=? AND end>=?""",
                          (store,sku,end,start)).fetchone()
    if existing:
        raise ProjectError(409,"同一试点门店、商品和重叠日期已有登记。")
    if include_legacy:
        for row in db.execute("""SELECT v.data FROM pilots p JOIN experience_versions v ON v.experience_id=p.experience_id
            AND v.version=p.version WHERE p.store_id=? AND p.start<=? AND p.end>=?""",(store,end,start)):
            product,_ = resolve_sku(Experience.model_validate_json(row[0]),enterprise.product_catalog(db))
            if product and product["id"]==sku:
                raise ProjectError(409,"这个商品在同期已有旧版试点。")


def controls(db,target,sku,before):
    stores = [enterprise.store_info(db,row[0]) for row in db.execute("SELECT store_id FROM enterprise_stores")]
    lookup = {item["store_id"]:item for item in stores}
    original = lookup[target]
    def profile(store):
        rows=enterprise.get_product_history(db,store,sku,before-timedelta(days=PRE_DAYS-1),before,before)
        overall=enterprise.get_store_history(db,store,before-timedelta(days=PRE_DAYS-1),before,before)
        sales=[r["units"]-r["returns"] for r in rows if not r["stockout"] and not r["anomaly"]]
        return (mean(sales),mean(r["footfall"] for r in overall),mean(r["temperature"] for r in overall)) if sales and overall else None
    baseline=profile(target)
    suggestions=[]
    for candidate in stores:
        store=candidate["store_id"]
        if store==target:
            continue
        sample=profile(store)
        markets=float(candidate["district"]==original["district"])
        audience=1-sum(abs(n-candidate["age_distribution"].get(key,0)) for key,n in original["age_distribution"].items())/200
        if baseline and sample:
            size,visits=(min(x,y)/max(x,y) if max(x,y)>0 else 0 for x,y in zip(baseline[:2],sample[:2]))
            climate=max(0,1-abs(baseline[2]-sample[2])/15)
            rank=round(100*(.30*size+.20*visits+.2*markets+.15*audience+.15*climate),1)
            basis="用登记日前的28天净销量、客流、商圈、年龄结构、气温比较。"
        else:
            rank=None
            basis="历史观测不足，请手工选择并复核可比性。"
        suggestions.append({"id":store,"name":candidate["name"],"city":candidate["city"],"score":rank,"basis":basis})
    return sorted(suggestions,key=lambda item:(item["score"] is None,-(item["score"] or 0),item["id"]))


def register(db, request, at, identifier=None):
    source = source_details(db,request.scope,request.source)
    start,end = request.start.isoformat(),request.end.isoformat()
    verify_start(source,start)
    if request.control_id==source["store_id"]:
        raise ProjectError(422,"试点与对照门店必须不同。")
    enterprise.store_info(db,request.control_id)
    overlap(db,source["store_id"],source["sku"],start,end)
    values = db.execute("SELECT data_source FROM enterprise_dataset WHERE id=1").fetchone()
    data_source = values[0] if values and values[0]=="synthetic" else "operational"
    identifier = identifier or "VT-"+uuid4().hex[:14].upper()
    db.execute("""INSERT INTO verified_pilots
        (id,region_id,smart_id,simulation_id,strategy_key,experience_id,version,source_store,contributor_id,store_id,
         control_id,sku,goal,policy,start,end,extra_cents,note,data_source,created_at,created_by)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (identifier,request.scope.region,request.source.run_id if request.source.kind=="smart" else None,
         request.source.run_id if request.source.kind=="manual" else None,request.source.strategy_key,
         source["experience_id"],source["version"],source["source_store"],source["contributor_id"],source["store_id"],
         request.control_id,source["sku"],source["goal"],dump(source["policy"]),start,end,
         None if request.extra_cost is None else round_money(request.extra_cost*100),request.note,data_source,
         stamp(at),request.scope.manager_id))
    if request.start>local_day(at):
        recorded_plan(db,source,request.source,request.scope.manager_id,at,start,end,
                      "synthetic" if data_source=="synthetic" else "prospective")
    attach_plan(db,source,identifier,start,end)
    return identifier


def row_for(db,identifier):
    row = db.execute(TRIALS+" WHERE p.id=?",(identifier,)).fetchone()
    if row is None:
        raise ProjectError(404,"找不到该验证试点。")
    return row


def authorize(db,scope,row,manage=False):
    (require_manager if manage else validate_scope)(db,scope)
    target = row["region_id"]==scope.region and (scope.role=="regional" or scope.store_id==row["store_id"])
    source = scope.store_id==row["source_store"] or (scope.role=="regional" and db.execute(
        "SELECT 1 FROM stores WHERE id=? AND region_id=?",(row["source_store"],scope.region)).fetchone())
    if not (target if manage else target or source):
        raise ProjectError(404,"当前身份无权查看或管理该试点。")
    return bool(target)


def attributed(row,verified):
    return bool(row["adoption_id"] and row["claim_activity"] and
                verified.get("attribution")=="confirmed" and verified.get("coverage_complete") and
                verified.get("activity")==row["claim_activity"])


def reward(row):
    if row["state"]!="effective" or not row["reviewed_by"] or row["store_id"]==row["source_store"] or not row["validation"]:
        return 0
    verified=json.loads(row["validation"])
    value=(verified.get("effect") or {}).get("net_cents")
    if not attributed(row,verified) or verified["evidence"]!="ready" or not verified["goal_met"] or value is None or value<=0:
        return 0
    if "amount_cents" in row.keys() and row["amount_cents"] is not None:
        return row["amount_cents"]
    return min(REWARD_CAP_CENTS,round_money(Decimal(value)*REWARD_RATE_BP/10000))


def trial_status(row,today):
    if row["state"]:
        return row["state"]
    if row["validation"]:
        return "pending_review"
    day=today.isoformat()
    if day<row["start"]:
        return "registered"
    return "in_progress" if day<=row["end"] else "awaiting_validation"


def view(row,today,full):
    keys=("id","experience_id","version","target_name","source_name","contributor_name","product_name",
          "goal","start","end","data_source","reviewed_at","nominated_at","origin_region")
    payload={key:row[key] for key in keys}
    amount=reward(row)
    check=json.loads(row["validation"]) if row["validation"] else None
    payload.update(status=trial_status(row,today),sku=row["sku"],cross_store=row["store_id"]!=row["source_store"],
                   suggested_cents=amount,nominated_cents=row["amount_cents"],
                   adoption_verified=attributed(row,check or {}),adoption_recorded=bool(row["adoption_id"]))
    if full:
        payload.update(control_name=row["control_name"],note=row["note"],review_note=row["review_note"],
                       reviewed_by=row["reviewed_by"],created_at=row["created_at"],validated_at=row["validated_at"],
                       smart_id=row["smart_id"],simulation_id=row["simulation_id"],store_id=row["store_id"],
                       policy=json.loads(row["policy"]),validation=check,history_count=row["history_count"],
                       adoption={"id":row["adoption_id"],"at":row["adopted_at"],"type":row["evidence_type"],
                                 "activity":row["claim_activity"]} if row["adoption_id"] else None,
                       nomination={"status":"nominated","at":row["nominated_at"],"by":row["nominated_by"],
                                   "basis_cents":row["basis_cents"],"amount_cents":row["amount_cents"],
                                   "rate_bp":row["rate_bp"],"cap_cents":row["cap_cents"],
                                   "data_source":row["data_source"]} if row["nominated_at"] else None)
    elif check and row["reviewed_at"]:
        effect=check.get("effect") or {}
        payload.update(reference_net_cents=effect.get("net_cents") if check["evidence"]=="ready" else None)
    return payload


def measured_evidence(db,row,at):
    as_of = local_day(at)-timedelta(days=1)
    if row["end"]>as_of.isoformat():
        raise ProjectError(409,"试点尚未结束，请在最后一个完整营业日后验证。")
    version=db.execute(CURRENT_ROWS+" WHERE e.id=? AND v.version=?",(row["experience_id"],row["version"])).fetchone()
    card=smart.experience_data(version)
    compiled=compile_conditions(card,json.loads(version["transcript"]),version["provenance"])
    product,_=resolve_sku(card,enterprise.product_catalog(db))
    target=enterprise.store_info(db,row["store_id"])
    def meets_rules(observation):
        if not product or product["id"]!=row["sku"]:
            return False
        day=date.fromisoformat(observation["day"])
        recent=enterprise.get_product_history(db,row["store_id"],row["sku"],
                                              day-timedelta(days=7),day-timedelta(days=1),day-timedelta(days=1))
        units=sum(r["units"]-r["returns"] for r in recent) if len(recent)==7 else None
        return all(rule["state"]=="pass" for rule in
                   conditions_at(card,product,target,observation,observation["opening"],compiled,recent_sales=units))
    facts=check_trial(db,{**dict(row),"policy":json.loads(row["policy"])},as_of,meets_rules)
    facts["attribution"]=bind_activity(db,row,facts,stamp(at))
    relevant={key:value for key,value in facts.items() if key!="as_of"}
    signature=hashlib.sha256(json.dumps(relevant,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    return facts,signature


def evidence_seal(db,identifier):
    row=db.execute("SELECT digest FROM pilot_evidence_seals WHERE pilot_id=?",(identifier,)).fetchone()
    return row["digest"] if row else None


def require_current_evidence(db,row,at):
    seal=evidence_seal(db,row["id"])
    if not seal or measured_evidence(db,row,at)[1]!=seal:
        raise ProjectError(409,"经营证据已变化或缺少校验记录，请重新验证经营效果并人工复核。")


def verify_trial(db,scope,identifier,at):
    row=row_for(db,identifier)
    authorize(db,scope,row,manage=True)
    if row["nominated_at"]:
        raise ProjectError(409,"已提名的历史试点保持原验证与复核记录。")
    facts,signature=measured_evidence(db,row,at)
    prior=evidence_seal(db,identifier)
    if prior==signature and row["validation"]:
        return json.loads(row["validation"])
    if row["validation"]:
        db.execute("""INSERT INTO pilot_evidence_history(pilot_id,prior_validation,prior_digest,prior_validated_at,
                   prior_state,prior_review_note,prior_reviewed_at,prior_reviewed_by,archived_at,archived_by)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                   (identifier,row["validation"],prior,row["validated_at"],row["state"],row["review_note"],
                    row["reviewed_at"],row["reviewed_by"],stamp(at),scope.manager_id))
    db.execute("""UPDATE verified_pilots SET validation=?,validated_at=?,state=NULL,
                  review_note=NULL,reviewed_at=NULL,reviewed_by=NULL WHERE id=?""",(dump(facts),stamp(at),identifier))
    db.execute("""INSERT INTO pilot_evidence_seals VALUES (?,?)
                  ON CONFLICT(pilot_id) DO UPDATE SET digest=excluded.digest""",(identifier,signature))
    return facts


def review_trial(db,scope,identifier,decision,at):
    row = row_for(db,identifier)
    authorize(db,scope,row,manage=True)
    if row["state"]:
        raise ProjectError(409,"该试点已经完成人工复核。")
    if not row["validation"]:
        raise ProjectError(422,"请先生成并检查经营效果证据。")
    require_current_evidence(db,row,at)
    result=json.loads(row["validation"])
    if decision.state=="effective" and (not attributed(row,result) or result["evidence"]!="ready" or not result["goal_met"]):
        raise ProjectError(422,"完整活动、事前采用、经营证据和目标均须核验通过，才可认定有效贡献。")
    if decision.state=="ineffective" and result["evidence"]!="ready":
        raise ProjectError(422,"资料无法核实，请使用证据不足。")
    db.execute("UPDATE verified_pilots SET state=?,review_note=?,reviewed_at=?,reviewed_by=? WHERE id=?",
               (decision.state,decision.note,stamp(at),scope.manager_id,identifier))


def nominate(db,scope,identifier,at):
    row=row_for(db,identifier)
    authorize(db,scope,row,manage=True)
    if row["nominated_at"]:
        return True
    if row["state"]=="effective":
        require_current_evidence(db,row,at)
    amount=reward(row)
    if not amount:
        raise ProjectError(422,"需完整活动、事前采用及人工复核有效，且成本明确、参考净增量为正。")
    basis=json.loads(row["validation"])["effect"]["net_cents"]
    db.execute("INSERT INTO pilot_nominations VALUES (?,?,?,?,?,?,?)",
               (identifier,stamp(at),scope.manager_id,amount,basis,REWARD_RATE_BP,REWARD_CAP_CENTS))
    return False


def counts(rows):
    totals={"adopted":0,"completed":0,"effective":0,"ineffective":0,"insufficient":0,"net_cents":0,
            "reward_cents":0,"nominations":0,"ineffective_net_cents":0,"unattributed":0}
    for row in rows:
        if row["store_id"]==row["source_store"]:
            continue
        verification=json.loads(row["validation"]) if row["validation"] else {}
        proven=attributed(row,verification)
        ready=verification.get("evidence")=="ready"
        totals["adopted"]+=int(proven and ready)
        if row["state"]:
            totals["completed"]+=1
            net=(verification.get("effect") or {}).get("net_cents") or 0
            if proven or row["state"]=="insufficient":
                totals[row["state"]]+=1
            else:
                totals["unattributed"]+=1
            if proven and ready and row["state"]=="effective":
                totals["net_cents"]+=net
            if ready and row["state"]=="ineffective":
                totals["ineffective_net_cents"]+=net
        totals["reward_cents"]+=reward(row)
        totals["nominations"]+=int(bool(row["nominated_at"]))
    denominator=totals["effective"]+totals["ineffective"]
    return {**totals,"success_rate":totals["effective"]/denominator if denominator else None}


def reliability(db,identity,version,before=None):
    selected=db.execute("""SELECT p.state,p.store_id,p.source_store,p.reviewed_at,p.validation,n.nominated_at,n.amount_cents,
           p.reviewed_by,p.data_source,s.name target_name,s.region_id,r.name region_name,a.id adoption_id,c.activity_id claim_activity
           FROM verified_pilots p JOIN stores s ON s.id=p.store_id JOIN regions r ON r.id=s.region_id
           LEFT JOIN pilot_nominations n ON n.pilot_id=p.id LEFT JOIN pilot_adoptions a ON a.pilot_id=p.id
           LEFT JOIN pilot_activity_claims c ON c.pilot_id=p.id
           WHERE p.experience_id=? AND p.version=? AND p.store_id<>p.source_store
           AND (? IS NULL OR date(p.created_at,'+8 hours')<?)
           AND (? IS NULL OR (p.reviewed_at IS NOT NULL AND date(p.reviewed_at,'+8 hours')<?))
           ORDER BY p.reviewed_at DESC,p.id""",(identity,version,before,before,before,before)).fetchall()
    totals=counts(selected)
    summary={key:totals[key] for key in ("effective","ineffective","insufficient","success_rate","net_cents","ineffective_net_cents","unattributed")}
    cases=[]
    for row in selected:
        if row["state"]:
            verified=json.loads(row["validation"]) if row["validation"] else {}
            amount=(verified.get("effect") or {}).get("net_cents")
            cases.append({"store":row["target_name"],"region":row["region_name"],"state":row["state"],
                          "reviewed_at":row["reviewed_at"],"data_source":row["data_source"],
                          "adoption_verified":attributed(row,verified),
                          "net_cents":amount if verified.get("evidence")=="ready" and row["state"]!="insufficient" else None})
    by_source={}
    for source in sorted({row["data_source"] for row in selected}):
        rows=[row for row in selected if row["data_source"]==source]
        source_totals=counts(rows)
        by_source[source]={key:source_totals[key] for key in summary}
        by_source[source]["cross_store_trials"]=len(rows)
    return {**summary,"cross_store_trials":len(selected),"cases":cases,"by_source":by_source,
            "latest":cases[0]["reviewed_at"] if cases else None,
            "stores":sorted({c["store"] for c in cases if c["adoption_verified"] and c["state"]!="insufficient"}),
            "regions":sorted({c["region"] for c in cases if c["adoption_verified"] and c["state"]!="insufficient"})}


class Overview(Record):
    scope: Scope
    store: Optional[str] = None
    start: Optional[date] = None
    end: Optional[date] = None


def overview(db,settings,today):
    scope=settings.scope
    validate_scope(db,scope)
    if settings.start and settings.end and settings.start>settings.end:
        raise ProjectError(422,"开始日期不能晚于结束日期。")
    arguments=(settings.start,settings.start,settings.end,settings.end)
    all_rows=db.execute(TRIALS+" WHERE (? IS NULL OR p.start>=?) AND (? IS NULL OR p.start<=?) ORDER BY p.created_at DESC,p.id",
                        arguments).fetchall()
    authors=db.execute("SELECT id,name,manager_name FROM stores WHERE region_id=? AND (?='regional' OR id=?) AND (? IS NULL OR id=?)",
                       (scope.region,scope.role,scope.store_id,settings.store,settings.store)).fetchall()
    rankings=[]
    for author in authors:
        identifier=author["id"]
        share=db.execute("""SELECT COUNT(*) total,COUNT(h.version) shared FROM experiences e
                  LEFT JOIN experience_sharing h ON h.experience_id=e.id AND h.version=e.current_version
                  WHERE e.store_id=? AND (? IS NULL OR date(e.created_at,'+8 hours')>=?)
                  AND (? IS NULL OR date(e.created_at,'+8 hours')<=?)""",(identifier,*arguments)).fetchone()
        records=[row for row in all_rows if row["source_store"]==identifier]
        for source in ("synthetic","operational"):
            cohort=[row for row in records if row["data_source"]==source]
            if cohort or source=="synthetic":
                rankings.append({**dict(author),**dict(share),"data_source":source,**counts(cohort),
                                 "trials":[view(row,today,False) for row in cohort]})
    target_rows=[row for row in all_rows if row["region_id"]==scope.region and
                (scope.role=="regional" or row["store_id"]==scope.store_id)
                and (not settings.store or row["store_id"]==settings.store)]
    authors_set={row["id"] for row in authors}
    totals={source:counts([row for row in all_rows if row["source_store"] in authors_set and row["data_source"]==source])
            for source in ("synthetic","operational")}
    totals["shared"]=sum(item["shared"] for item in rankings if item["data_source"]=="synthetic")
    return {"totals":totals,"rankings":sorted(rankings,key=lambda r:(r["data_source"],-r["effective"],-r["net_cents"],r["id"])),
            "trials":[view(row,today,True) for row in target_rows],
            "reward_rule":{"basis_points":REWARD_RATE_BP,"cap_cents":REWARD_CAP_CENTS}}


def router(database,clock=None):
    clock=clock or current_time
    api=APIRouter(prefix="/api/verified-pilots")
    @api.post("/options")
    def options(request:OptionsInput):
        with database.connect() as db:
            source=source_details(db,request.scope,request.source)
            today=local_day(clock())
            before=min((request.start or today)-timedelta(days=1),today-timedelta(days=1))
            return {**source,"earliest":earliest_start(source),"today":today.isoformat(),
                    "controls":controls(db,source["store_id"],source["sku"],before)}

    @api.post("/overview")
    def list_view(request:Overview):
        with database.connect() as db:
            return overview(db,request,local_day(clock()))

    @api.post("",status_code=201)
    def create(request:PilotInput):
        with database.connect(write=True) as db:
            at=clock()
            return view(row_for(db,register(db,request,at)),local_day(at),True)

    @api.post("/{identifier}/detail")
    def detail(identifier:str,scope:Scope):
        with database.connect() as db:
            row=row_for(db,identifier)
            full=authorize(db,scope,row)
            payload=view(row,local_day(clock()),full)
            if full:
                payload["review_history"]=[dict(item) for item in db.execute("""
                    SELECT prior_state,prior_review_note,prior_reviewed_at,prior_reviewed_by,archived_at,archived_by
                    FROM pilot_evidence_history WHERE pilot_id=? ORDER BY id DESC""",(identifier,))]
            return payload

    @api.post("/{identifier}/memo")
    def memo(identifier:str,request:MemoInput):
        with database.connect(write=True) as db:
            row=row_for(db,identifier)
            if not authorize(db,request.scope,row) or row["state"]:
                raise ProjectError(409,"只有试点门店和区域经理可以补充未定稿试点说明。")
            db.execute("UPDATE verified_pilots SET note=? WHERE id=?",(request.note,identifier))
            return view(row_for(db,identifier),local_day(clock()),True)

    @api.post("/{identifier}/verify")
    def verify(identifier:str,scope:Scope):
        with database.connect(write=True) as db:
            at=clock()
            verify_trial(db,scope,identifier,at)
            return view(row_for(db,identifier),local_day(at),True)

    @api.post("/{identifier}/review")
    def review(identifier:str,request:ReviewInput):
        with database.connect(write=True) as db:
            at=clock()
            review_trial(db,request.scope,identifier,request.decision,at)
            return view(row_for(db,identifier),local_day(at),True)

    @api.post("/{identifier}/nominate")
    def nomination(identifier:str,scope:Scope):
        with database.connect(write=True) as db:
            at=clock()
            duplicate=nominate(db,scope,identifier,at)
            return {**view(row_for(db,identifier),local_day(at),True),"duplicate":duplicate}

    return api
