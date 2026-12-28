
"""以已记录的同期对照估算参考增量，经营金额始终使用整数分。"""
import hashlib
import json
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from types import SimpleNamespace

from .history_evidence import expected_activity, expected_price
from .smart_estimates import active_days, normal, sku_panel, usable

PRE_DAYS = 28
MIN_PRE = 4
MIN_DURING = 2
METHOD = "对照同期／前期日均净销量比例 × 试点前期日均净销量 = 未执行参考日均销量"


def round_money(value):
    return int(Decimal(value).to_integral_value(rounding=ROUND_HALF_UP))


def days_between(start,end):
    return [(start+timedelta(days=i)).isoformat() for i in range((end-start).days+1)]


def summarize(rows):
    return {
        "days":len(rows),"units":sum(r["net_units"] for r in rows),
        "returns":sum(r["returns"] for r in rows),"revenue_cents":sum(r["revenue_cents"] for r in rows),
        "gross_cents":sum(r["profit_cents"] for r in rows),"footfall":sum(r["footfall"] for r in rows),
        "opening":rows[0]["opening"] if rows else None,"closing":rows[-1]["closing"] if rows else None,
        "replenished":sum(r["replenished"] for r in rows),
    }


def estimate(treated_pre,treated_during,control_pre,control_during,extra_cents):
    """四个平衡样本分开计量，分母为零时返回无法估计。"""
    t0,t1,c0,c1 = map(summarize,(treated_pre,treated_during,control_pre,control_during))
    if not all(v["days"] for v in (t0,t1,c0,c1)) or min(t0["units"],c0["units"],c1["units"])<=0:
        return None
    pre_units = Decimal(t0["units"])/t0["days"]
    treated_units = Decimal(t1["units"])/t1["days"]
    control_units = Decimal(c0["units"])/c0["days"]
    recent_control_units = Decimal(c1["units"])/c1["days"]
    natural = recent_control_units/control_units
    reference = pre_units*natural*t1["days"]
    revenue = reference*Decimal(t0["revenue_cents"])/t0["units"]
    gross = reference*Decimal(t0["gross_cents"])/t0["units"]
    delta_revenue = round_money(Decimal(t1["revenue_cents"])-revenue)
    delta_gross = round_money(Decimal(t1["gross_cents"])-gross)
    # 客流用门店日记录独立估算，不能用商品成交量替代。
    traffic = None
    if c0["footfall"]>0 and t0["footfall"]>0:
        traffic = (Decimal(t1["footfall"]) -
                   Decimal(t0["footfall"])*c1["footfall"]*c0["days"]*t1["days"]/(t0["days"]*c0["footfall"]*c1["days"]))
    return {
        "means":[float(n) for n in (pre_units,treated_units,control_units,recent_control_units)],
        "natural_ratio":float(natural),"reference_units":round(float(reference),4),
        "incremental_units":round(float(Decimal(t1["units"])-reference),4),
        "reference_revenue_cents":round_money(revenue),"reference_gross_cents":round_money(gross),
        "incremental_revenue_cents":delta_revenue,"incremental_gross_cents":delta_gross,
        "extra_cents":extra_cents,"net_cents":None if extra_cents is None else delta_gross-extra_cents,
        "incremental_footfall":round(float(traffic),4) if traffic is not None else None,
    }


def goal_achieved(goal, effects):
    if not effects:
        return False
    if goal=="profit":
        return effects["incremental_gross_cents"]>0 and (effects["net_cents"] is None or effects["net_cents"]>0)
    if goal=="inventory":
        return effects["incremental_units"]>0
    if goal=="revenue":
        return effects["incremental_revenue_cents"]>0
    return effects["incremental_footfall"] is not None and effects["incremental_footfall"]>0


def check_trial(db,trial,as_of,conditions_ok=None):
    start,end = map(date.fromisoformat,(trial["start"],trial["end"]))
    result = {"method":METHOD,"as_of":as_of.isoformat(),"source":trial["data_source"],
              "evidence":"insufficient","issues":[],"effect":None,"goal_met":False,
              "coverage_complete":False,"activity":None}
    if end>as_of:
        result["issues"].append("试点尚未结束或末日数据尚未结算。")
        return result
    store,control,sku = (trial[k] for k in ("store_id","control_id","sku"))
    conditions = SimpleNamespace(**trial["policy"])
    until = end.isoformat()
    panels = sku_panel(db,sku,until)
    left,right = panels.get(store,{}),panels.get(control,{})
    for row in db.execute("""SELECT store_id,day,footfall FROM enterprise_store_days
        WHERE store_id IN (?,?) AND day BETWEEN ? AND ?""",(store,control,(start-timedelta(days=PRE_DAYS)).isoformat(),until)):
        sku_day = panels.get(row["store_id"],{}).get(row["day"])
        if sku_day is not None:
            sku_day["footfall"] = row["footfall"]
    active = active_days(db,until)
    # 活动可以跨越试点结束日；试点期观察仍限定在试点窗口内。
    campaign = [row for row in db.execute("""
        SELECT m.*,s.strategy_type,s.discount_pct,s.markdown_cents
        FROM enterprise_marketing m JOIN enterprise_strategy_versions s ON s.id=m.strategy_id AND s.version=m.version
        WHERE m.product_id=? AND m.store_id=? AND m.implemented=1 AND m.starts_on<=? AND m.ends_on>=?
        AND s.available_from<=m.starts_on ORDER BY m.id""",
        (sku,store,start.isoformat(),until)) if expected_activity(conditions,row)]
    exact = campaign[0] if len(campaign)==1 and not campaign[0]["concurrent"] else None
    if exact is None:
        result["issues"].append("缺少唯一且独立的实际策略执行活动。")
    complete = bool(exact and exact["starts_on"]==start.isoformat() and exact["ends_on"]==until)
    result["coverage_complete"]=complete
    if exact:
        result["activity"]=exact["id"]
        result["activity_period"]=[exact["starts_on"],exact["ends_on"]]
    costs = trial["extra_cents"]
    if exact and not complete:
        costs,cost_source=None,"部分活动无法可靠分摊完整活动成本"
        result["coverage_note"]="试点未完整覆盖活动周期，只提供参考经营结果，不能提名金额奖励。"
    else:
        recorded = exact["extra_cost_cents"] if complete else None
        if recorded is not None and costs is not None:
            cost_source = "活动台账与登记成本取较高值"
            costs = max(recorded,costs)
        elif recorded is not None:
            costs,cost_source = recorded,"活动台账"
        else:
            cost_source = "人工登记" if costs is not None else "未知"
    expected_dates = days_between(start,end)
    during, rejected = [],[]
    for day in expected_dates:
        a,b = left.get(day),right.get(day)
        if not a or not b:
            reason = "缺少门店日或商品日记录"
        elif not usable(a) or not usable(b):
            reason = "缺货或异常营业"
        elif active.get((control,day)) or b["price_cents"]!=b["list_cents"]:
            reason = "对照店有促销或非原价"
        elif not exact or active.get((store,day),set())!={exact["id"]}:
            reason = "执行活动不匹配或有同期其他促销"
        elif a["price_cents"]!=expected_price(conditions,a["list_cents"]) or a["units"]<=0:
            reason = "实际成交价格或成交记录无法证实"
        elif conditions_ok is not None and not conditions_ok(a):
            reason = "试点日与原版本必要条件不符或无法核实"
        else:
            during.append(day)
            continue
        rejected.append({"day":day,"reason":reason})
    if rejected:
        result["issues"].append("活动期存在缺失记录、异常或其他促销，无法完成有效性认定。")
    comparable = [d for d in expected_dates if d in left]
    kinds = {left[d]["day_type"] for d in comparable}
    weekdays = {left[d]["weekday"] for d in comparable}
    pool = days_between(start-timedelta(days=PRE_DAYS),start-timedelta(days=1))
    pre = [d for d in pool if d in left and d in right and left[d]["day_type"] in kinds and
           normal(left[d],active) and normal(right[d],active)]
    strict = [d for d in pre if left[d]["weekday"] in weekdays]
    calendar_match = "同星期与营业日类型"
    if len(strict)>=MIN_PRE:
        pre=strict
    else:
        calendar_match = "同营业日类型"
    observed = [[left[d] for d in pre],[left[d] for d in during],[right[d] for d in pre],[right[d] for d in during]]
    calculated = estimate(*observed,costs) if all(observed) else None
    if len(pre)<MIN_PRE or len(during)<MIN_DURING:
        result["issues"].append("需要至少四个有效前期同类日和两个有效试点日。")
    if observed[3] and sum(row["net_units"] for row in observed[3])<=0:
        result["issues"].append("对照同期净销量为零（可能全部退货），需补充有效对照。")
    elif calculated is None:
        result["issues"].append("前期净销量为零或有效记录不足，无法估算反事实表现。")
    if costs is None:
        result["cost_note"]="额外营销成本未知，无法计算参考净增量。"
    if trial["goal"]=="traffic" and calculated and calculated["incremental_footfall"] is None:
        result["issues"].append("缺少独立客流分母。")
    result.update(pre_days=pre,trial_days=during,expected_days=len(expected_dates),excluded=rejected,
                  sample_method=calendar_match,activity=exact["id"] if exact else None,
                  cost_source=cost_source,observations=dict(zip(("treated_pre","treated_during","control_pre","control_during"),
                                                               map(summarize,observed))),
                  effect=calculated)
    if not result["issues"]:
        result["evidence"]="ready"
        result["goal_met"]=goal_achieved(trial["goal"],calculated)
    # 签名保留有效样本的原始关键量，包含价格和逐日成本等可能互相抵消的变化。
    columns=("day","units","returns","opening","replenished","closing","price_cents","list_cents",
             "cost_cents","footfall","day_type","weather","temperature","stockout","anomaly","store_anomaly")
    inputs={"trial":[trial[k] for k in ("store_id","control_id","sku","goal","start","end","extra_cents")],
            "policy":[trial["policy"][k] for k in ("strategy_type","discount_pct","markdown_amount")],
            "campaign":[[r[k] for k in ("id","strategy_id","version","starts_on","ends_on","extra_cost_cents","concurrent")]
                        for r in campaign],
            "samples":[[[row[k] for k in columns] for row in group] for group in observed]}
    encoded=json.dumps(inputs,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()
    result["input_digest"]=hashlib.sha256(encoded).hexdigest()
    return result
