
"""智能推演的公开契约。跨区与模型请求均从显式白名单重建。"""
from .smart_decision import GOALS, LABELS, decide

CONTEXT_FIELDS = (
    "product_id","category_id","goal","weather","weather_requirement","min_temperature","max_temperature",
    "season","day_type","district","audience","inventory_condition","combined_marketing","exclusions",
    "required_conditions","preferences",
)
STRATEGY_FIELDS = ("id","version","store_id","store_name","manager_name","region_id","region_name","title","action",
                   "product","trigger","scenario","limitations","sku","category","mapping","data_source",
                   "strategy_type","discount_pct","markdown_amount")
STORE_FIELDS = ("store_id","region_id","name","city","district","area_sqm","audience","price_high","price_low","preferences","location")
TARGET_WEATHER = ("status","weather","description","weather_code","source","temperature","max_temperature","min_temperature",
                  "precipitation","rain_probability","rain_mm","weather_time","local_date","weekday","fetched_at","queried_at",
                  "timezone","season","day_type","holiday","statutory","calendar_verified","attempts","transport")
CONDITION_TYPES = {"weather":"天气","temperature":"温度","inventory":"期初库存代理","season":"季节","day_type":"日期类型",
                   "new":"商品生命周期","old":"商品生命周期","sizes":"商品尺码","district":"商圈","audience":"客群",
                   "price":"单件价格策略","sku":"商品目录","stock":"库存数据","sales":"近期销量","conflict":"条件冲突",
                   "compound":"复合必要条件","unknown":"来源经验适用条件"}
CONDITION_MESSAGES = {
    "pass":"已按可用经营环境核实。",
    "fail":"目标环境与来源经验的必要条件不一致。",
    "unknown":"来源经验存在未核实的必要条件，请联系来源门店复核。",
}
TRACE_FIELDS = {
    "get_weather": ("查询目标门店实时天气",("status","local_date","weather_time","fetched_at","attempts")),
    "get_environment_history": ("读取回放天气与日历",("day","rows")),
    "get_store_profile": ("读取目标门店画像",("store","city")),
    "get_strategy": ("核验经验版本与授权",("id","version")),
    "get_store_history": ("读取截止日前经营数据",("rows","cutoff")),
    "get_product_history": ("读取合成商品日记录",("sku","rows","cutoff")),
    "get_inventory": ("读取最近合成库存代理",("day","items")),
    "get_marketing_history": ("核对历史活动和同期对照",("rows","cutoff")),
}
EXCLUSIONS = (
    "缺少同期独立对照或同组已入选","组合营销","活动覆盖不足","活动期缺货或异常营业",
    "同期存在其他活动或处理标记不一致","处理价格异常或没有可验证实际成交",
    "对照价格异常或没有可验证实际成交","样本活动不满足必要条件或无法核实",
    "同期日历或气温不可比","活动前同类正常日期覆盖不足","前期零基数或过低基数",
    "前期趋势明显不平行","目标经营环境相似度不足",
)
BLOCKS = (
    "至少需要 2 家不同门店贡献经验。","至少需要 2 条当前有效的已确认经验。",
    "至少需要 1 条已执行、当前适用且具备单件价格参数的经验。",
    "存在不满足或未核实的必要条件","目标门店正常经营基线样本不足",
    "少于3组独立有效对照","适配分析数据覆盖率不足 60%",
)
CASE_FIELDS = ("activity","cohort","treatment_store","control_store","control","sku","start","end",
               "pre_dates","days","treated_pre","control_pre","treated_during","control_during","T0","T1","C0","C1",
               "rate","similarity","pre_trend_gap")
METRIC_FIELDS = ("price","sales","revenue","gross_profit","margin","remaining","sell_through")
GROUNDED_TOPICS = ("profile","environment","evidence","decision","adjustments")


def pick(value, fields):
    return {key:value[key] for key in fields if key in value}


def public_strategy(source):
    return {**pick(source,STRATEGY_FIELDS),"context":pick(source.get("context",{}),CONTEXT_FIELDS)}


def public_forecast(value):
    if value is None:
        return None
    scenarios = [{**pick(case,("label","historical_rate","realized_change_pct","contribution")),
                  "metrics":pick(case["metrics"],METRIC_FIELDS),
                  "changes":pick(case["changes"],METRIC_FIELDS)} for case in value["scenarios"]]
    return {**pick(value,("days","daily_extra_cost","negative_unit_margin")),
            "stock_context":"使用截止日最后一笔合成期末库存作代理；未假定推演日补货",
            "baseline":pick(value["baseline"],METRIC_FIELDS),"scenarios":scenarios,
            "parameters":pick(value["parameters"],("product","days","original_price","unit_cost","stock","baseline_sales")),
            "breakeven":pick(value["breakeven"],("state","units","uplift"))}


def public_result(result):
    # 原文可参与内部核验。公开条件只保留后端定义的类别与三态，永不回传文本。
    conditions = []
    for item in result["conditions"]:
        state = item["state"] if item["state"] in CONDITION_MESSAGES else "unknown"
        key = item.get("code") if item.get("code") in CONDITION_TYPES else "unknown"
        condition = {"code":key,"state":state,"condition":CONDITION_TYPES[key],"reason":CONDITION_MESSAGES[state]}
        if condition not in conditions:
            conditions.append(condition)
    traces = []
    for trace in result["tools"]:
        if trace["tool"] not in TRACE_FIELDS:
            continue
        purpose,fields = TRACE_FIELDS[trace["tool"]]
        traces.append({**pick(trace,("tool","source","status","ms")),
                       "purpose":purpose,"summary":pick(trace["summary"],fields)})
    baseline = result["baseline"]
    fit = result["fit"]
    region = result["region_progress"]
    estimates = result["estimate"]
    environment = pick(result["environment"],TARGET_WEATHER)
    if environment["status"]=="unavailable":
        environment["error"]="天气查询未取得可用数据。"
    data = {
        **pick(result,("mode","day","cutoff","rule_version","decision","goal","id","saved_at","recorded_decision")),
        "strategy":public_strategy(result["strategy"]),
        "store":pick(result["store"],STORE_FIELDS),
        "source_store":pick(result.get("source_store",{}),STORE_FIELDS),
        "environment":environment,
        "location":pick(result["location"],("coordinates","timezone","coordinate_source")),
        "recent":{day:pick(metrics,("days","daily_revenue_cents","daily_footfall","daily_profit_cents","conversion"))
                  for day,metrics in result["recent"].items() if day in ("7","30","90","365")},
        "region_progress":{"open":region["open"],"reasons":[x for x in region["reasons"] if x in BLOCKS],
                           "criteria":[pick(item,("key","label","count","required","unit")) for item in region["criteria"]]},
        "product":pick(result["product"],("id","name","category","category_name","list_cents","cost_cents","lifecycle","broken_sizes","seasons"))
                  if result["product"] else None,
        "inventory":pick(result["inventory"],("units","day","fresh","source")) if result["inventory"] else None,
        "baseline":{**pick(baseline,("units","dates","actual_units","eligible_days","naive")),
                    "method":"从近84日正常营业记录按可用环境排序，取至多12日净销量中位数"} if baseline else None,
        "fit":{**pick(fit,("score","coverage","calibrated")),
               "components":[pick(item,("key","score","weight","basis")) for item in fit["components"]]} if fit else None,
        "estimate":{**pick(estimates,("level","count","quantiles","spread","mean_similarity")),
                    "reasons":[x for x in estimates["reasons"] if x in BLOCKS or x in (
                        "样本规模、覆盖、相似度或离散度要求谨慎解读","样本数、覆盖、相似度和四分位差达到演示阈值")]},
        "conditions":conditions,
        "projection":public_forecast(result["projection"]),
        "cases":[{**pick(row,CASE_FIELDS),"reason":"通过同期对照与成交价核验"} for row in result["cases"]],
        "excluded":[{**pick(row,CASE_FIELDS),"reason":row["reason"] if row["reason"] in EXCLUSIONS else "样本未通过核验"}
                    for row in result["excluded"]],
        "tools":traces,"agent_mode":"受控程序工具编排",
        "blocks":[x for x in result.get("blocks",[]) if x in BLOCKS],
    }
    # 决策依据重新生成，只读情景数字与去原文化的状态；不从旧快照复制理由文本。
    data["decision"],data["decision_reasons"]=decide(data)
    return data


def local_facts(result, captions):
    target,source = result["store"],result.get("source_store") or {}
    source_name = result["strategy"]["store_name"]
    profile = f"目标店{target['name']}属于{target['district']}，主要客群为{target['audience']}。"
    if source:
        profile += f"来源店{source_name}属于{source['district']}，主要客群为{source['audience']}。"
    else:
        profile += f"经验来自{source_name}，本次未取得来源商圈与客群快照。"
    env = result["environment"]
    weather = env.get("description") or env.get("weather")
    environment = f"{env['source']}显示{weather}，气温 {env['temperature']}°C。" if weather and env.get("temperature") is not None else "可用天气和气温尚未完全核实。"
    stock = result.get("inventory")
    if stock and stock.get("units") is not None:
        environment += f"参考库存为 {stock['day']} 的合成期末记录 {stock['units']} 件。"
    if any(c["code"] in ("weather","temperature") and c["state"]!="pass" for c in result["conditions"]):
        environment += "天气或温度条件需由目标门店复核。"
    elif weather:
        environment += "天气和商圈用于匹配经营环境，库存限制本次销量上界。"
    cases = result["cases"]
    count = len(cases)
    positives = sum(row["rate"]>0 for row in cases)
    negatives = sum(row["rate"]<0 for row in cases)
    evidence = (f"{count} 组有效历史对照中，{positives} 组净销量相对变化为正，{negatives} 组为负。"
                if count else "暂无通过核验的历史同期对照。")
    emphasis = GOALS[result["goal"]]
    reasons = result.get("decision_reasons",[])
    decision = f"本次目标为{emphasis}，结论为「{LABELS[result['decision']]}」。"
    relevant = [reason for reason in reasons if reason["code"] in (
        "condition_failed","condition_unknown","region_closed","projection_unavailable",
        "dominated","low_applicability","no_traffic_effect","negative_margin",
        "profit_target","inventory_target","revenue_target")]
    if relevant or reasons:
        decision += (relevant or reasons)[0]["text"]
    projection = result.get("projection")
    if projection:
        middle = next(x for x in projection["scenarios"] if x["label"]=="P50")
        revenue,gross=middle["changes"]["revenue"],middle["changes"]["gross_profit"]
        if revenue>0 and gross<0:
            decision += "基准执行情景销售额增加、商品毛利润下降，降价让出的单件毛利超过新增销量带来的贡献。"
    return {"profile":profile,"environment":environment,"evidence":evidence,"decision":decision,"adjustments":captions}
