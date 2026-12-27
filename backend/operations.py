"""策略候选、可信模拟快照及其 HTTP 接口。"""
import json
import re
from hashlib import sha256
from uuid import uuid4

from fastapi import APIRouter, Query

from .business_analysis import analyze, visible_analysis
from .db import CURRENT_ROWS, ProjectError, dump, get_experience, now, region_progress, validate_scope
from .evidence import demo_strategy_type, simulation_exclusion
from .models import Experience, Scope
from .simulation import Goal, SimulationInput, simulate, with_facts

PRODUCT_TERMS = ("牛仔裤", "羽绒服", "羽绒", "风衣", "外套", "针织", "衬衫", "裤", "裙", "背心", "速干", "运动", "通勤")
GOAL_WORDS = {
    "profit": ("毛利", "保价", "小幅"), "inventory": ("库存", "积压", "清理", "滞销"),
    "revenue": ("客流", "成交", "销量", "销售"),
}
CONTEXT_TERMS = ("库存", "积压", "滞销", "换季", "寒潮", "通勤", "梅雨", "雨季", "保暖", "尾货")
EXCLUDE_BEFORE = re.compile(r"(?:非|不含|不包括|不考虑|不处理|排除|剔除|避开)(?:所有|这些|该)?$")
EXCLUDE_AFTER = re.compile(r"^(?:款(?:式)?|商品|货品)?(?:均|都|也)?(?:不参加|不适用|不参与|不纳入|不计入|不处理|不做|除外)")
EXCLUDED_BY_POLICY = re.compile(r"不参加|不适用|不参与|不优惠|不打折|排除|除外|仅限")
SOURCE_FIELDS = ("title", "product", "scenario", "trigger", "action", "limitations", "strategy_type",
                 "discount_pct", "markdown_amount")


def ensure_open(db, region):
    status = region_progress(db, region)
    if not status["open"]:
        raise ProjectError(409, "区域尚未开放。 " + " ".join(status["reasons"]))


def strategy_snapshot(row, experience):
    source = {key: row[key] for key in ("id", "version", "region_id", "store_id", "store_name", "manager_id", "manager_name")}
    source.update({key: getattr(experience, key) for key in SOURCE_FIELDS})
    if source["strategy_type"] is None and row["provenance"] == "demo":
        source["strategy_type"] = demo_strategy_type(experience)
    return source


def policy_row(row):
    experience = Experience.model_validate_json(row["data"])
    reason = simulation_exclusion(experience, json.loads(row["transcript"]), row["provenance"])
    return strategy_snapshot(row, experience), reason


def matches_product(probe, item):
    terms = sorted((key for key in PRODUCT_TERMS if key in probe), key=lambda word: (-len(word), word))
    matched = [term for term in terms if term in item
               and not any(term in longer and longer in item for longer in terms if len(longer) > len(term))]
    return matched, bool(probe and (probe in item or item in probe))


def includes_target(text, word):
    """仅检查当前对象的局部限定词，同一句出现的其他对象不受影响。"""
    for hit in re.finditer(re.escape(word), text):
        if not (EXCLUDE_BEFORE.search(text[:hit.start()].rstrip()) or EXCLUDE_AFTER.match(text[hit.end():].lstrip())):
            return True
    return False


def assess_match(source, product, demand, goal):
    product, demand = product.strip(), demand.strip()
    inquiry = " ".join((product, demand))
    item = source["product"] or source["title"]
    named_terms, exact = matches_product(product or demand, item)
    demand_terms, demand_exact = matches_product(demand, item)
    demand_names_a_product = any(key in demand for key in PRODUCT_TERMS)
    context = " ".join(source[key] or "" for key in ("scenario", "trigger", "action"))
    goal_hits = [word for word in GOAL_WORDS[goal] if word in context]
    contexts = [word for word in CONTEXT_TERMS if word in inquiry and word in context]
    exclusion = source["limitations"] or ""
    risk_categories = (("新品", "新款", "新到货"), ("断码", "断货"), ("预售",))
    risks = [words[0] for words in risk_categories
             if any(includes_target(text, word) for word in words for text in (product, demand))
             and any(word in exclusion for word in words) and EXCLUDED_BY_POLICY.search(exclusion)]
    old_stock = not product and not demand_names_a_product and includes_target(demand, "旧款") and (
        "旧款" in context or "旧款" in source["title"] or EXCLUDED_BY_POLICY.search(exclusion) and "新品" in exclusion
    )
    is_match = bool(exact or named_terms or old_stock)
    disagreement = bool(product and demand_names_a_product and not (demand_terms or demand_exact))
    explanation = ["商品匹配：" + ("、".join(named_terms) if named_terms else item)] if is_match else ["商品与经验不匹配"]
    if old_stock:
        explanation.append("经营对象限定为旧款")
    if disagreement:
        explanation.append("经营需求中的商品与该策略不匹配")
    if goal_hits:
        explanation.append("目标相关条件：" + "、".join(goal_hits))
    if contexts:
        explanation.append("适用情境相符：" + "、".join(contexts))
    if risks:
        explanation.append("涉及限制项（" + "、".join(risks) + "）")
    return {
        "matched": is_match and not disagreement and not risks,
        "score": int(exact) * 10 + len(named_terms) * 6 + len(goal_hits) + len(contexts) - 20 * len(risks),
        "match_reason": "；".join(explanation),
    }


def match_strategies(db, region, product, demand, goal):
    rows = db.execute(CURRENT_ROWS + """ WHERE e.region_id=? AND v.version=e.current_version
                      AND v.supports_simulation=1 ORDER BY e.id""", (region,))
    options = []
    for row in rows:
        source, reason = policy_row(row)
        if not reason:
            options.append({**source, **assess_match(source, product, demand, goal)})
    return sorted(options, key=lambda item: (not item["matched"], -item["score"], item["id"]))


def verified_preview(db, scope, payload):
    validate_scope(db, scope)
    ensure_open(db, scope.region)
    sources = []
    for selected in payload.strategies:
        row = get_experience(db, scope.region, selected.experience_id)
        if row["version"] != selected.version:
            raise ProjectError(409, "策略已有新版本，请重新选择。历史快照仍可查看。")
        source, reason = policy_row(row)
        if not row["supports_simulation"] or reason:
            raise ProjectError(422, f"{row['id']} 不可推演。{reason or '请重新确认该经验。'}")
        match = assess_match(source, payload.parameters.product, payload.demand, payload.goal)
        if not match["matched"]:
            if not selected.exploration_confirmed:
                raise ProjectError(422, f"{row['id']} 与当前经营需求不匹配。{match['match_reason']}。请明确确认探索风险。")
            source["exploration_risk"] = match["match_reason"]
        sources.append(source)
    result = simulate(payload, sources)
    request = payload.model_dump(mode="json")
    normalized = payload.model_dump()
    for strategy in normalized["strategies"]:
        if not strategy["exploration_confirmed"]:
            del strategy["exploration_confirmed"]
    canonical = json.dumps({"region": scope.region, "input": normalized, "sources": sources},
                           sort_keys=True, default=canonical_decimal, ensure_ascii=False)
    fingerprint = sha256(canonical.encode("utf-8")).hexdigest()
    return {"fingerprint": fingerprint, "input": request, "result": result}


def canonical_decimal(value):
    return format(value.normalize(), "f")


def require_manager(db, scope):
    validate_scope(db, scope)
    if scope.role != "regional":
        raise ProjectError(403, "请切换到区域经理身份执行此操作。")


def saved_simulation(db, region, identifier):
    row = db.execute("SELECT * FROM simulations WHERE region_id=? AND id=?", (region, identifier)).fetchone()
    if not row:
        raise ProjectError(404, "当前区域没有这条模拟记录。")
    payload = json.loads(row["input"])
    result = with_facts(json.loads(row["result"]), payload["goal"])
    return {"id": row["id"], "region": row["region_id"], "created_at": row["created_at"],
            "input": payload, "result": result, "analysis": visible_analysis(row["analysis"], result)}


def save_simulation(db, scope, payload):
    require_manager(db, scope)
    if not payload.strategies:
        raise ProjectError(422, "请至少选择一条经营策略后保存。")
    current = verified_preview(db, scope, payload)
    fingerprint = current["fingerprint"]
    analysis = db.execute("SELECT data FROM simulation_analyses WHERE fingerprint=?", (fingerprint,)).fetchone()
    safe_analysis = visible_analysis(analysis["data"], current["result"]) if analysis else None
    analysis_data = dump(safe_analysis) if safe_analysis else None
    previous = db.execute("SELECT id FROM simulations WHERE fingerprint=?", (fingerprint,)).fetchone()
    if previous:
        if analysis_data is not None:
            db.execute("UPDATE simulations SET analysis=? WHERE id=?", (analysis_data, previous["id"]))
        return {**saved_simulation(db, scope.region, previous["id"]), "duplicate": True}
    identifier = "SIM-" + uuid4().hex[:12].upper()
    db.execute("INSERT INTO simulations VALUES (?,?,?,?,?,?,?)",
               (identifier, scope.region, fingerprint, now(), dump(current["input"]), dump(current["result"]), analysis_data))
    db.executemany("INSERT INTO simulation_strategies VALUES (?,?,?)", [
        (identifier, item.experience_id, item.version) for item in payload.strategies
    ])
    return {**saved_simulation(db, scope.region, identifier), "duplicate": False}


def router(database, model):
    routes = APIRouter()

    @routes.get("/api/regions/{region}/strategies")
    def strategies(region: str, product: str = Query("", max_length=80),
                   demand: str = Query("", max_length=500), goal: Goal = "profit"):
        with database.connect() as db:
            ensure_open(db, region)
            return match_strategies(db, region, product, demand, goal)

    @routes.post("/api/operations/preview")
    def preview(scope: Scope, simulation: SimulationInput):
        with database.connect() as db:
            return verified_preview(db, scope, simulation)

    @routes.post("/api/operations/analyze")
    def analysis(scope: Scope, simulation: SimulationInput):
        if not simulation.strategies:
            raise ProjectError(422, "请至少选择一条经营策略后分析。")
        with database.connect() as db:
            current = verified_preview(db, scope, simulation)
        explanation = analyze(model, current)
        with database.connect(write=True) as db:
            latest = verified_preview(db, scope, simulation)
            if latest["fingerprint"] != current["fingerprint"]:
                raise ProjectError(409, "分析期间策略或参数发生变化，请重新分析。")
            db.execute("INSERT OR REPLACE INTO simulation_analyses VALUES (?,?,?)",
                       (current["fingerprint"], dump(explanation), now()))
        return {"fingerprint": current["fingerprint"], "analysis": explanation}

    @routes.post("/api/operations/save")
    def save(scope: Scope, simulation: SimulationInput):
        with database.connect(write=True) as db:
            return save_simulation(db, scope, simulation)

    @routes.get("/api/regions/{region}/simulations")
    def history(region: str):
        with database.connect() as db:
            region_progress(db, region)
            return [
                {"id": row["id"], "created_at": row["created_at"],
                 "product": json.loads(row["input"])["parameters"]["product"],
                 "goal": json.loads(row["input"])["goal"]}
                for row in db.execute("SELECT * FROM simulations WHERE region_id=? ORDER BY created_at DESC, id DESC", (region,))
            ]

    @routes.get("/api/regions/{region}/simulations/{identifier}")
    def detail(region: str, identifier: str):
        with database.connect() as db:
            return saved_simulation(db, region, identifier)

    return routes
