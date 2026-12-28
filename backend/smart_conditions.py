
"""当前情景约束和可解释的适配度，二者不产生销量变化率。"""
import re
from statistics import mean

from .context_grounding import segments
from .history_evidence import collect_constraints, contradictory, WEATHER, SEASONS, CONDITION_LABELS
from .product_identity import categories, binding
from .smart_estimates import similar_day

WEIGHTS = {"product":25,"audience":20,"location":15,"environment":20,"business":20}
COMPOUND = re.compile(r"并且|而且|且|或者|或")
WEEK_SALES = re.compile(r"(?:近|前|过去|最近)?(?:7天|七天)(?:基准)?销量(不超过|低于|至少|超过|不低于)([0-9]{1,6})件?")


def resolve_sku(card, catalog):
    context = card.business_context
    product_bound, issues = binding(card)
    if issues:
        return None,"商品、动作及标准商品存在冲突"
    if context and context.product_id and product_bound:
        return next((p for p in catalog if p["id"]==context.product_id),None),"确认版本的标准商品"
    named = categories(card.product)[0] or categories(card.action)[0]
    if context and context.category_id:
        named &= {context.category_id}
    options = [p for p in catalog if p["category"] in named]
    return (options[0],"旧版商品名称通过目录唯一映射") if len(options)==1 else (None,"商品无法唯一映射，需复核")


def compile_conditions(card, transcript, provenance):
    context = card.business_context
    unknown = []
    rules = []
    compound = []
    fields = {}
    # 单独保存复合排除谓词。排除 A 且 B 必须在两项同时出现时才触发。
    for key in ("required_conditions","inventory_condition","exclusions"):
        clean = []
        for part in segments(getattr(context,key) or ""):
            if not COMPOUND.search(part):
                clean.append(part)
                continue
            conjunction = not bool(re.search(r"或",part))
            if not conjunction and re.search(r"且",part):
                unknown.append("复合条件歧义，保留原文复核："+part)
                continue
            groups = []
            for atom in COMPOUND.split(part):
                isolated = type(context)(**{key:atom})
                parsed,missing = collect_constraints(isolated,None,(),"manual")
                if not parsed or missing:
                    groups = []
                    break
                groups.append(parsed)
            if groups:
                compound.append((key,conjunction,groups,part))
            else:
                unknown.append("复合条件无法可靠核实："+part)
        fields[key] = "。".join(clean) or None
    limited_card = {}
    sales_filters = []
    for key in ("title","action","scenario","trigger","limitations"):
        parts = segments(getattr(card,key) or "")
        if key=="trigger":
            filtered=[]
            for part in parts:
                match = WEEK_SALES.search(part)
                if match and match.start()==0 and ("或" not in part):
                    sales_filters.append((match[1],int(match[2]),match[0]))
                    rest = part[match.end():].lstrip("并且而").strip()
                    if rest:
                        filtered.append(rest)
                else:
                    filtered.append(part)
            parts = filtered
        for part in parts:
            if COMPOUND.search(part):
                unknown.append("正文复合条件需复核："+part)
        clean = [part for part in parts if not COMPOUND.search(part)]
        limited_card[key] = "。".join(clean) or None
    clean_transcript = []
    for turn in transcript:
        if turn["role"] not in ("manager","note") or turn["role"]=="note" and not turn.get("manager_supplement"):
            continue
        parts = segments(turn["text"])
        unknown.extend("原文复合条件需复核："+part for part in parts if COMPOUND.search(part))
        clean_transcript.append({**turn,"text":"。".join(part for part in parts if not COMPOUND.search(part))})
    individual, unchecked = collect_constraints(context.model_copy(update=fields),card.model_copy(update=limited_card),clean_transcript,provenance)
    # 触发栏中的独立日历词就是触发门槛。
    if card.trigger and re.fullmatch(r"(?:周末|工作日|节假日)",card.trigger.strip()):
        extra,_ = collect_constraints(type(context)(required_conditions=card.trigger),None,(),"manual")
        individual.extend(extra)
    rules.extend(individual)
    # 商品栏的限定属性本身就是策略对象的一部分，例如“新品羽绒服”。
    for kind, token in (("new","新品|新款"),("old","旧款|老款"),("sizes","断码")):
        if card.product and re.match(r"^(?:"+token+r")",card.product) and categories(card.product)[0]:
            terms,_ = collect_constraints(type(context)(required_conditions=f"仅限{card.product}"),None,(),"manual")
            rules.extend(rule for rule in terms if rule.kind==kind)
    conflicts = list(contradictory(rules))
    return rules, compound,list(dict.fromkeys([*unknown,*unchecked])),conflicts,sales_filters


def conditions_at(card, sku, store, environment, stock, compiled, recent_sales=None):
    rules, groups, unknown, conflicting, sales_filters = compiled
    rows = []
    def emit(code,label,state,reason):
        rows.append({"code":code,"condition":label,"state":state,"reason":reason})
    inputs = {
        "weather":next((key for key,value in WEATHER.items() if value==environment.get("weather")),None),
        "temperature":environment.get("temperature"),"inventory":stock,
        "day_type":environment.get("day_type") if environment.get("calendar_verified") else None,
        "season":next((key for key,value in SEASONS.items() if value==environment.get("season")),None),
        "new":sku["lifecycle"]=="新品","old":sku["lifecycle"]=="旧款","sizes":bool(sku["broken_sizes"]),
    }
    def evaluate(rule):
        value = inputs[rule.kind]
        return None if value is None else rule.accepts(value)
    for rule in rules:
        passed = evaluate(rule)
        emit(rule.kind,CONDITION_LABELS[rule.kind]+" "+rule.text,
             "unknown" if passed is None else "pass" if passed else "fail",
             "缺少可核实数据" if passed is None else "按目标日记录核验；"+("排除条件" if rule.excluded else "必须满足"))
    for key,conj,atoms,original in groups:
        parts = []
        for atom in atoms:
            values = [evaluate(predicate) for predicate in atom]
            if key=="exclusions":
                values = [None if value is None else not value for value in values]
            parts.append(False if False in values else None if None in values else True)
        result = (False if False in parts else None if None in parts else True) if conj else (
                  True if True in parts else None if None in parts else False)
        if key=="exclusions" and result is not None:
            result = not result
        emit("compound",original,"unknown" if result is None else "pass" if result else "fail","保留原且／或及字段方向")
    for op, limit, text in sales_filters:
        if recent_sales is None:
            emit("sales","近七日销量 "+text,"unknown","缺少连续七日合成净销量")
        else:
            verdict = {"不超过":recent_sales<=limit,"低于":recent_sales<limit,"至少":recent_sales>=limit,
                       "超过":recent_sales>limit,"不低于":recent_sales>=limit}[op]
            emit("sales","近七日销量 "+text,"pass" if verdict else "fail",f"截至前一日合成净销量 {recent_sales} 件")
    for text in conflicting:
        emit("conflict","约束冲突","fail",text)
    for text in unknown:
        emit("unknown","待核条件","unknown",text)
    context = card.business_context
    if context.district:
        emit("district","商圈","pass" if context.district in store["district"] else "fail",store["district"])
    if context.audience:
        emit("audience","客群","unknown","演示画像不能核实某日到店客群是否满足硬性条件")
    return rows


def fit(store, source, product, card, environment, typical, stock):
    ages = max(0,1-sum(abs(n-source["age_distribution"].get(k,0)) for k,n in store["age_distribution"].items())/200)
    price_overlap = max(0,min(store["price_high"],source["price_high"])-max(store["price_low"],source["price_low"]))
    span = max(store["price_high"],source["price_high"])-min(store["price_low"],source["price_low"])
    price_similarity = price_overlap/span if span else float(price_overlap==0)
    price_fits = store["price_low"]*100<=product["list_cents"]<=store["price_high"]*100
    location = .55*float(store["district"]==source["district"])+.35*(min(store["area_sqm"],source["area_sqm"])/max(store["area_sqm"],source["area_sqm"]))+.10*float(store["city"]==source["city"])
    environmental = mean(similar_day(row,environment) for row in typical) if typical and environment.get("weather") else None
    stock_score = None if stock is None else min(1.,stock/25)
    goal = card.business_context.goal
    affinity = {"inventory":stock_score,"profit":(.8 if price_fits else .35),"revenue":float(price_fits),"traffic":None}.get(goal)
    business = mean([stock_score,float(price_fits),affinity]) if stock_score is not None and affinity is not None else None
    values = [
        ("product",1 if card.business_context.product_id else .85,"统一商品目录与生命周期；旧版目录映射折减"),
        ("audience",.65*ages+.35*price_similarity,"门店画像的年龄占比分布距离与价格带重叠"),
        ("location",location,"商圈类型、面积比例及城市；区域不是硬门槛"),
        ("environment",environmental,"来源店最近同季正常观测与目标天气、气温、日期类型匹配"),
        ("business",business,"合成库存代理、目标价格带及经营目标"),
    ]
    known = sum(WEIGHTS[k] for k,v,_ in values if v is not None)
    return {"score":round(sum(WEIGHTS[k]*v for k,v,_ in values if v is not None)/known*100,1) if known else None,
            "coverage":known/100,"calibrated":False,
            "components":[{"key":k,"weight":WEIGHTS[k],"score":round(v*100,1) if v is not None else None,"basis":note}
                          for k,v,note in values]}
