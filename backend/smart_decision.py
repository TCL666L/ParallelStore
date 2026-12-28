
"""经营建议只依赖已核实条件和确定性情景。"""
GOALS = {"profit":"提高毛利润","inventory":"消化库存","revenue":"提高销售额","traffic":"增加客流"}
LABELS = {"trial":"建议小范围试点","hold":"暂缓执行","review":"待人工复核","insufficient":"证据不足"}
# 演示止损线，真实部署需由区域经理制定。
MAX_MEDIAN_SACRIFICE = .20
MAX_LOW_SACRIFICE = .35
MIN_FIT = 45


def decide(result):
    goal = result["goal"]
    reasons = []
    def add(code,text,**metrics):
        reasons.append({"code":code,"text":text,"metrics":metrics})

    conditions = {row["state"] for row in result["conditions"]}
    if "fail" in conditions:
        add("condition_failed","有必要条件不满足，暂缓执行。")
        return "hold",reasons
    if "unknown" in conditions:
        add("condition_unknown","有必要条件无法核实，请由门店补证。")
        return "review",reasons
    if not result["region_progress"]["open"]:
        add("region_closed","推演日的区域经验开放条件未满足。")
        return "insufficient",reasons
    forecast = result["projection"]
    if not forecast:
        add("projection_unavailable","有效对照、正常基线或适配覆盖不足，暂不生成精确经营情景。")
        return "insufficient",reasons
    scenarios = forecast["scenarios"]
    middle = next((case for case in scenarios if case["label"]=="P50"),scenarios[0])
    gross = [case["changes"]["gross_profit"] for case in scenarios]
    sales = [case["changes"]["sales"] for case in scenarios]
    center = middle["changes"]
    base = forecast["baseline"]
    stock = forecast["parameters"]["stock"]
    if all(delta<=0 for delta in sales) and all(delta<0 for delta in gross):
        if base["sales"]>=stock:
            add("inventory_cap","基线已售尽可用库存，降价无法增加销量，且三种情景均损失商品毛利润。",
                baseline_sales=base["sales"],stock=stock)
        add("dominated","三种情景均未增加销量且商品毛利润均下降，保留这些结果作为暂缓依据。",
            sales_changes=sales,gross_profit_changes=gross)
        return "hold",reasons
    fitted = result.get("fit") or {}
    if fitted.get("score") is not None and fitted["score"]<MIN_FIT:
        add("low_applicability","经营环境差异较大，请复核策略可迁移性。",score=fitted["score"])
        return "review",reasons
    if goal=="traffic":
        add("no_traffic_effect","历史对照估计的是商品净销量变化，尚无可比较的客流增量证据。")
        return "insufficient",reasons

    profit = center["gross_profit"]
    contribution = middle.get("contribution")
    metrics = {"p50_sales_change":center["sales"],"p50_revenue_change":center["revenue"],
               "p50_profit_change":profit,"p50_net_contribution":contribution,
               "p25_profit_change":min(gross),"p50_inventory_depletion":center.get("sell_through"),
               "stock":stock}
    if all(case["metrics"]["sales"]>=stock for case in scenarios):
        add("stock_limit","预估销量受可用库存封顶。",stock=stock)
    if profit < 0:
        add("profit_risk","基准执行情景的商品毛利润下降，应明确可接受的牺牲上限。",**metrics)
    if forecast.get("daily_extra_cost") is None:
        add("unknown_cost","单日额外营销成本未知，无法确认净增量贡献。")
    if result["estimate"]["level"]!="较充分":
        add("limited_evidence","历史证据有限，建议仅用于约束小范围试点。")
    gross_limit = max(0,base["gross_profit"])
    cost = forecast.get("daily_extra_cost") or 0
    within_guardrail = (profit-cost>=-gross_limit*MAX_MEDIAN_SACRIFICE
                         and min(gross)-cost>=-gross_limit*MAX_LOW_SACRIFICE)
    if forecast.get("negative_unit_margin"):
        add("negative_margin","策略售价低于单位商品成本，暂缓执行。")
        return "hold",reasons
    if goal=="profit":
        good = contribution>0 if contribution is not None else profit>0
        allowed = good and min(gross)-cost>=-gross_limit*MAX_LOW_SACRIFICE
        add("profit_target","基准净增量达到目标且保守情景在止损线内。" if allowed and contribution is not None else
            "基准商品毛利润改善；需先核准单日费用再试点。" if allowed else
            "基准情景未改善毛利润或净增量，或保守情景超出止损线。",**metrics)
    elif goal=="inventory":
        allowed = center["sales"]>0 and within_guardrail
        add("inventory_target","基准情景能多售商品，毛利润和已知费用在演示止损线内。" if allowed else
            "基准情景没有新增销量，或利润及费用牺牲超过清库存止损线。",**metrics)
    else:
        allowed = center["revenue"]>0 and within_guardrail
        add("revenue_target","基准销售额增加，毛利润和已知费用在演示止损线内。" if allowed else
            "基准销售额未提高，或利润及费用牺牲超过止损线。",**metrics)
    return ("trial" if allowed else "hold"),reasons
