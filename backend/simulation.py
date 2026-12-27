"""确定性商品毛利润计算，金额以 Decimal 运算。"""
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
from typing import List, Literal

from pydantic import Field, model_validator

from .db import ProjectError
from .models import Record

Goal = Literal["profit", "inventory", "revenue"]
GOAL_METRICS = {"profit": "gross_profit", "inventory": "sales", "revenue": "revenue"}
MIN_UPLIFT, MAX_UPLIFT = -100, 150
CENT = Decimal("0.01")
HUNDRED = Decimal(100)


class Parameters(Record):
    product: str = Field(min_length=1, max_length=80)
    days: int = Field(ge=1, le=365, strict=True)
    original_price: Decimal = Field(gt=0, le=1000000, decimal_places=2)
    unit_cost: Decimal = Field(ge=0, le=1000000, decimal_places=2)
    stock: int = Field(ge=0, le=1000000, strict=True)
    baseline_sales: int = Field(ge=0, le=1000000, strict=True)

    @model_validator(mode="after")
    def stock_covers_baseline(self):
        if self.baseline_sales > self.stock:
            raise ValueError("基准销量不能超过期初库存。")
        return self


class Selection(Record):
    experience_id: str = Field(min_length=1, max_length=40)
    version: int = Field(ge=1, strict=True)
    uplift: Decimal = Field(ge=MIN_UPLIFT, le=MAX_UPLIFT, decimal_places=2)
    exploration_confirmed: bool = Field(default=False, strict=True)


class SimulationInput(Record):
    goal: Goal
    demand: str = Field(default="", max_length=500)
    parameters: Parameters
    strategies: List[Selection] = Field(default_factory=list, max_length=2)

    @model_validator(mode="after")
    def distinct_strategies(self):
        if len({strategy.experience_id for strategy in self.strategies}) != len(self.strategies):
            raise ValueError("请选择不同的经营策略。")
        return self


def amount(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def ratio(numerator, denominator):
    return None if not denominator else float(amount(Decimal(numerator) / Decimal(denominator) * HUNDRED))


def sales_at(parameters, rate):
    estimate = Decimal(parameters.baseline_sales) * (1 + Decimal(rate) / HUNDRED)
    return min(parameters.stock, max(0, int(estimate.to_integral_value(rounding=ROUND_HALF_UP))))


def required_assumption(parameters, units):
    if not parameters.baseline_sales or units < 1:
        return None
    physical = (Decimal(units) - Decimal("0.5")) / parameters.baseline_sales * HUNDRED - HUNDRED
    return float(physical.quantize(CENT, rounding=ROUND_CEILING))


def metrics(parameters, price, rate):
    units = sales_at(parameters, rate)
    revenue = price * units
    gross = (price - parameters.unit_cost) * units
    return {
        "price": float(price), "sales": units, "revenue": float(revenue),
        "gross_profit": float(gross), "margin": ratio(gross, revenue),
        "remaining": parameters.stock - units, "sell_through": ratio(units, parameters.stock),
    }


def threshold(parameters, price, baseline):
    target = Decimal(str(baseline["gross_profit"]))
    unit_profit = price - parameters.unit_cost
    if target < 0:
        return {"state": "negative_baseline", "units": None, "uplift": None}
    if target > 0 and unit_profit <= 0:
        return {"state": "nonpositive_unit_profit", "units": None, "uplift": None}
    units = int((target / unit_profit).to_integral_value(rounding=ROUND_CEILING)) if target > 0 else 0
    uplift = ratio(units - baseline["sales"], baseline["sales"]) if target > 0 else None
    state = "insufficient_stock" if units > parameters.stock else "zero_target" if target == 0 else "reachable"
    return {"state": state, "units": units, "uplift": uplift}


def policy_price(parameters, source):
    if source["strategy_type"] == "unit_discount":
        price = amount(parameters.original_price * Decimal(str(source["discount_pct"])) / HUNDRED)
    else:
        price = amount(parameters.original_price - Decimal(str(source["markdown_amount"])))
    if price <= 0:
        raise ProjectError(422, f"策略 {source['id']} 的模拟售价必须大于零，请提高原价或更换策略。")
    return price


def deltas(current, baseline):
    return {key: (round(current[key] - baseline[key], 2) if current[key] is not None and baseline[key] is not None else None)
            for key in ("sales", "revenue", "gross_profit", "margin", "remaining", "sell_through")}


def simulate(request, sources):
    """sources 是经区域和版本核验的同序快照。"""
    parameters = request.parameters
    base = metrics(parameters, parameters.original_price, 0)
    stores = [{"key": "baseline", "source": None, "uplift": 0, **base, "delta": deltas(base, base)}]
    cap_at = required_assumption(parameters, parameters.stock)
    points = {float(rate) for rate in range(MIN_UPLIFT, MAX_UPLIFT + 1, 10)}
    if cap_at is not None and MIN_UPLIFT <= cap_at <= MAX_UPLIFT:
        points.add(cap_at)
    prices = []
    target_rates = []
    for selected, source in zip(request.strategies, sources):
        price = policy_price(parameters, source)
        current = metrics(parameters, price, selected.uplift)
        target = threshold(parameters, price, base)
        rate = float(selected.uplift)
        prices.append(price)
        points.add(rate)
        if target["uplift"] is not None and MIN_UPLIFT <= target["uplift"] <= MAX_UPLIFT:
            points.add(target["uplift"])
        target_rate = required_assumption(parameters, target["units"]) if target["state"] == "reachable" else None
        target_rates.append(target_rate)
        if target_rate is not None and MIN_UPLIFT <= target_rate <= MAX_UPLIFT:
            points.add(target_rate)
        stores.append({"key": f"{source['id']}@{source['version']}", "source": source,
                       "uplift": rate, **current, "delta": deltas(current, base), "threshold": target})
    rates = sorted(points)
    series = [
        {"key": store["key"], "target_at": target_rate, "points": [
            {"uplift": rate, "sales": sales_at(parameters, str(rate)),
             "gross_profit": metrics(parameters, price, str(rate))["gross_profit"]} for rate in rates
        ]} for store, price, target_rate in zip(stores[1:], prices, target_rates)
    ]
    metric = GOAL_METRICS[request.goal]
    # 相同目标值时优先毛利润，完全相同则保留对照顺序。
    ranked = sorted(stores, key=lambda store: (store[metric], store["gross_profit"]), reverse=True)
    return with_facts({"stores": stores, "ranked": [store["key"] for store in ranked],
                       "sensitivity": {"baseline_profit": base["gross_profit"], "inventory_cap_at": cap_at,
                                       "min": MIN_UPLIFT, "max": MAX_UPLIFT, "series": series}}, request.goal)


def display(value):
    return format(Decimal(str(value)), ",.2f").rstrip("0").rstrip(".")


def change(value, formatted):
    return ("增加 " if value > 0 else "减少 ") + formatted if value else "持平"


def with_facts(result, goal):
    """从可信计算或已保存的结果快照生成说明，禁止模型参与。"""
    base = result["stores"][0]
    summaries = {}
    for store in result["stores"][1:]:
        delta = store["delta"]
        relative = ratio(abs(delta["sales"]), base["sales"])
        units = display(abs(delta["sales"])) + " 件" + ("（" + display(relative) + "%）" if relative is not None else "")
        target = store["threshold"]
        status = target["state"]
        if status == "negative_baseline":
            limit = "基准毛利润为负，请先核对原价和成本。"
        elif status == "nonpositive_unit_profit":
            limit = "单件毛利润不为正，无法靠增加销量维持原毛利润。"
        elif status == "zero_target":
            limit = "基准毛利润为零，请结合单件毛利润判断。"
        else:
            limit = f"至少需销售 {target['units']} 件才能维持原商品毛利润"
            if status == "insufficient_stock":
                limit += "，超过期初库存。"
            else:
                sign = "+" if target["uplift"] >= 0 else "−"
                limit += "（较对照销量 " + sign + display(abs(target["uplift"])) + "%）。"
        summaries[store["key"]] = (
            "模拟销量" + change(delta["sales"], units) + "，销售额"
            + change(delta["revenue"], "¥" + display(abs(delta["revenue"]))) + "，商品毛利润"
            + change(delta["gross_profit"], "¥" + display(abs(delta["gross_profit"]))) + "，剩余库存"
            + change(delta["remaining"], display(abs(delta["remaining"])) + " 件") + "。" + limit
        )
    metric = GOAL_METRICS[goal]
    names = {"gross_profit": "商品毛利润", "sales": "模拟销量", "revenue": "销售额"}
    winner = next(item for item in result["stores"] if item["key"] == result["ranked"][0])
    chosen = "原价对照" if not winner["source"] else winner["source"]["title"]
    prefix, suffix = ("", " 件") if metric == "sales" else ("¥", "")
    facts = {"strategies": summaries,
             "ranking": f"按{names[metric]}排序，首选 {chosen}（{prefix}{display(winner[metric])}{suffix}）。"}
    return {**result, "facts": facts}
