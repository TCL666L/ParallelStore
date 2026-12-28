
"""可迁移经验的依据、历史关联及只读共享。"""
import json
from datetime import date
from typing import Optional

from fastapi import APIRouter
from pydantic import Field

from .db import ProjectError, validate_scope
from .context_grounding import context_value_supported
from .history_evidence import history_candidate
from .models import BusinessContext, Evidence, Experience, ModelExperience, Record, Scope
from .product_identity import PRODUCT_ALIASES, SKU_CATEGORIES

LABELS = {
    "product_id": "标准商品", "category_id": "标准品类", "goal": "经营目标",
    "weather": "适用天气", "weather_requirement": "天气条件性质",
    "min_temperature": "最低温度", "max_temperature": "最高温度",
    "season": "适用季节", "day_type": "适用日期类型", "district": "适用商圈",
    "audience": "适用客群", "inventory_condition": "库存条件",
    "executed_from": "执行开始日期", "executed_to": "执行结束日期",
    "combined_marketing": "组合营销", "extra_cost": "额外实施成本",
    "exclusions": "排除条件", "required_conditions": "必须满足的条件", "preferences": "一般偏好",
}


def verify_context(context, transcript, require_grounding):
    if context is None:
        return []
    issues = []
    source = {index: turn["text"] for index, turn in enumerate(transcript, 1)
              if turn["role"] == "manager" or turn.get("manager_supplement") or (not require_grounding and turn["role"] == "note")}
    for key, label in LABELS.items():
        value = getattr(context, key)
        refs = context.evidence.get(key, [])
        if value is None and refs:
            issues.append(label + "为空，请移除对应依据。")
        elif any(ref.quote not in source.get(ref.turn, "") for ref in refs):
            issues.append(label + "的依据在店长原文中找不到。")
        elif value is not None and (require_grounding or any(
                transcript[ref.turn-1]["role"] == "manager" or transcript[ref.turn-1].get("manager_supplement")
                for ref in refs)) and not context_value_supported(
                key, context, value, [(ref.turn, ref.quote) for ref in refs], source):
            issues.append(label + "缺少支持该字段的原文，请补充依据或留空。")
    if context.product_id and context.category_id and SKU_CATEGORIES[context.product_id] != context.category_id:
        issues.append("标准商品与品类不一致。")
    return issues


def discard_changed_refs(context, previous):
    if not context or not previous:
        return context
    refs = {key: citations for key, citations in context.evidence.items()
            if getattr(context, key) == getattr(previous, key) or citations != previous.evidence.get(key)}
    return context.model_copy(update={"evidence": refs})


def record_manual_context(context, transcript):
    if not context:
        return None
    refs = dict(context.evidence)
    for key, label in LABELS.items():
        value = getattr(context, key)
        if value is None or key in refs:
            continue
        if len(transcript) >= 80:
            raise ProjectError(422, "依据条目已达上限。")
        display = ("是" if value else "否") if isinstance(value, bool) else str(value)
        line = f"{label}：{display}"
        transcript.append({"role": "note", "text": line})
        refs[key] = [Evidence(turn=len(transcript), quote=line)]
    return context.model_copy(update={"evidence": refs})


def context_for_store(db, scope, catalog=True):
    row = db.execute("""SELECT s.name,s.region_id,e.city,e.district,e.audience
                       FROM stores s LEFT JOIN enterprise_stores e ON e.store_id=s.id WHERE s.id=?""",
                     (scope.store_id,)).fetchone()
    metadata = dict(row)
    if catalog:
        metadata["products"] = [
            {"id": sku, "category": kind, "label": PRODUCT_ALIASES[kind][0]} for sku,kind in SKU_CATEGORIES.items()
        ]
    return metadata


def version_details(db, identifier, version, experience=None, store_id=None):
    arguments = (identifier, version)
    approved = db.execute("SELECT 1 FROM experience_sharing WHERE experience_id=? AND version=?", arguments).fetchone()
    link = db.execute("SELECT * FROM experience_history_links WHERE experience_id=? AND version=?", arguments).fetchone()
    entry = db.execute("SELECT data,transcript,provenance FROM experience_versions WHERE experience_id=? AND version=?",
                       arguments).fetchone()
    if experience is None and entry:
        experience = Experience.model_validate_json(entry["data"])
    transcript = json.loads(entry["transcript"]) if entry else []
    provenance = entry["provenance"] if entry else "manual"
    context = experience.business_context if experience else None
    linked, preview = None, None
    if link:
        stored = (context or BusinessContext()).model_copy(update={"product_id": link["product_id"],
            "executed_from": date.fromisoformat(link["starts_on"]), "executed_to": date.fromisoformat(link["ends_on"])})
        linked = history_candidate(db, link["store_id"], stored, experience.model_copy(update={"business_context": stored}), transcript, provenance)
        if linked["effect_sample"] and entry["provenance"] == "ai":
            issues = verify_context(context, json.loads(entry["transcript"]), True)
            if issues:
                linked.update(status="period_only", status_label="仅同期经营记录", effect_sample=False,
                              reasons=["旧版 AI 结构化条件需复核：" + issue for issue in issues])
    elif context and (context.executed_from or context.executed_to):
        preview = history_candidate(db, store_id, context, experience, transcript, provenance)
    return {"allow_share": bool(approved), "historical_link": linked, "history_review": preview}


def save_version_details(db, request, identifier, version, previous_version, transcript, provenance):
    if request.allow_share is True:
        db.execute("INSERT INTO experience_sharing VALUES (?,?,strftime('%Y-%m-%dT%H:%M:%SZ','now'))",
                   (identifier, version))
    previous = version_details(db, identifier, previous_version)["historical_link"] if previous_version and request.link_history is None else None
    if request.link_history is not True and not previous:
        return
    linked = history_candidate(db, request.scope.store_id, request.experience.business_context, request.experience, transcript, provenance)
    if not linked["can_link"]:
        if request.link_history:
            raise ProjectError(422, "不能关联历史记录。" + " ".join(linked["reasons"]))
        return
    if previous and any(linked.get(key) != previous.get(key) for key in ("product_id", "start", "end")):
        return
    db.execute("INSERT INTO experience_history_links VALUES (?,?,?,?,?,?)",
               (identifier, version, request.scope.store_id, linked["product_id"], linked["start"], linked["end"]))


class SharedQuery(Record):
    scope: Scope
    region: Optional[str] = Field(None, max_length=20)
    store_id: Optional[str] = Field(None, max_length=40)
    category: Optional[str] = Field(None, max_length=30)
    strategy_type: Optional[str] = Field(None, max_length=30)
    goal: Optional[str] = Field(None, max_length=20)
    verification: Optional[str] = Field(None, max_length=20)
    as_of: Optional[date] = None


MARKETING_TYPES = {"商品陈列": "display", "关联销售": "cross_sell", "库存管理": "inventory",
                   "顾客服务": "service", "其他": "other"}


def get_shared_strategies(db, query):
    validate_scope(db, query.scope)
    if query.scope.role != "regional":
        raise ProjectError(403, "请切换到区域经理身份检索跨区域经验。")
    filters = [
        ("e.region_id", query.region), ("e.store_id", query.store_id),
        ("v.verification", query.verification),
    ]
    # 截止日需先确定当时可见的版本，不能退回更早已共享但当时已撤回的版本。
    sql = """
        SELECT e.id,e.region_id,r.name AS region_name,e.store_id,s.name AS store_name,
               s.manager_name,v.version,v.verification,v.data
        FROM experiences e JOIN regions r ON r.id=e.region_id JOIN stores s ON s.id=e.store_id
        JOIN experience_versions v ON v.experience_id=e.id
        JOIN experience_sharing sh ON sh.experience_id=v.experience_id AND sh.version=v.version
        WHERE e.region_id<>?
    """
    args = [query.scope.region]
    if query.as_of:
        sql += """ AND v.version=(SELECT MAX(h.version) FROM experience_versions h
                     WHERE h.experience_id=e.id AND date(h.updated_at,'+8 hours')<=?)
                   AND date(sh.approved_at,'+8 hours')<=?"""
        args.extend([query.as_of.isoformat()]*2)
    else:
        sql += " AND v.version=e.current_version"
    for column, value in filters:
        if value:
            sql += " AND " + column + "=?"
            args.append(value)
    results = []
    for row in db.execute(sql + " ORDER BY v.updated_at DESC,e.id", args):
        visible = dict(row)
        data = json.loads(visible.pop("data"))
        context = data.get("business_context") or {}
        marketing_type = data.get("strategy_type") or MARKETING_TYPES.get(data["category"], "other")
        if ((query.category and context.get("category_id") != query.category)
                or (query.strategy_type and marketing_type != query.strategy_type)
                or (query.goal and context.get("goal") != query.goal)):
            continue
        conditions = {key:value for key,value in context.items()
                      if key in LABELS and key not in ("executed_from","executed_to","extra_cost") and value is not None}
        results.append({**visible, **{key: data.get(key) for key in ("title","product","action","strategy_type",
                                                                    "scenario","trigger","limitations","discount_pct","markdown_amount")},
                        "business_context": conditions, "marketing_type": marketing_type})
    return results


class LinkQuery(Record):
    scope: Scope
    business_context: BusinessContext
    experience: Optional[ModelExperience] = None
    draft_id: Optional[str] = Field(None, max_length=64)
    note: Optional[str] = Field(None, max_length=1800)


def router(database):
    routes = APIRouter(prefix="/api")

    @routes.post("/experience-history-preview")
    def preview(query: LinkQuery):
        with database.connect() as db:
            validate_scope(db, query.scope, writable=True)
            experience = query.experience.model_copy(update={"business_context": query.business_context}) if query.experience else None
            transcript, provenance = [], "manual"
            if query.draft_id:
                row = db.execute("SELECT transcript,provenance FROM drafts WHERE id=? AND scope=? AND state='review'",
                                 (query.draft_id, query.scope.model_dump_json())).fetchone()
                if not row:
                    raise ProjectError(404, "找不到当前待复核的经验草稿。")
                transcript, provenance = json.loads(row["transcript"]), row["provenance"]
            if query.note:
                transcript.append({"role":"note", "text":query.note, "manager_supplement":True})
            return history_candidate(db, query.scope.store_id, query.business_context, experience, transcript, provenance)

    @routes.post("/shared-strategies")
    def shared(query: SharedQuery):
        with database.connect() as db:
            return get_shared_strategies(db, query)

    return routes
