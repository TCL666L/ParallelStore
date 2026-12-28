
"""将历史链接分为执行证据、同期记录、冲突和缺失；与推演资格分开。"""
import operator
import re
from decimal import Decimal, ROUND_HALF_UP
from math import floor, ceil
from typing import NamedTuple

from .context_grounding import HARD, NO_LIMIT, SOFT, TERMS, segments, stock_bounds, term_claims, temperature_constraints, weather_assertions
from .evidence import complex_offer, concurrent_offer, POLICY_FIELDS, policy_sources
from .enterprise import get_environment_history, get_marketing_history, get_product_history
from .product_identity import binding

STATUS = {"execution_match": "执行记录匹配", "period_only": "仅同期经营记录",
          "conflict": "存在冲突", "no_history": "无历史记录"}
WEATHER = {"sunny": "晴", "cloudy": "多云", "rain": "雨", "snow": "雪"}
SEASONS = {"spring": "春", "summer": "夏", "autumn": "秋", "winter": "冬"}
DAY_LABELS = {"workday": "工作日", "weekend": "周末", "holiday": "节假日"}
OPS = {key: fn for fn, keys in [
    (operator.gt, ("超过","高于","大于")),
    (operator.lt, ("低于","小于")),
    (operator.ge, ("至少","达到","不低于","不少于","≥","以上","及以上","起")),
    (operator.le, ("不超过","最多","至多","≤","以下","及以下")),
    (operator.eq, ("=",)),
] for key in keys}
EXPECTED_EXECUTION = ("unit_discount", "unit_markdown")


def assessment(status, reasons, record=None, can_link=False, evidence=None):
    return {**(record or {}), "status": status, "status_label": STATUS[status], "reasons": reasons,
            "can_link": bool(can_link), "effect_sample": status == "execution_match",
            "evidence": evidence or {}}


def summarize(store, context, rows, campaigns):
    return {
        "store_id": store, "product_id": context.product_id, "start": rows[0]["day"], "end": rows[-1]["day"],
        "days": len(rows), "requested_days": (context.executed_to-context.executed_from).days+1,
        "data_source": "synthetic", "net_units": sum(row["units"]-row["returns"] for row in rows),
        "revenue_cents": sum(row["revenue_cents"] for row in rows), "profit_cents": sum(row["profit_cents"] for row in rows),
        "activities": [{key: row[key] for key in ("id", "title", "strategy_id", "version", "implemented", "concurrent",
                                                  "starts_on", "ends_on", "strategy_type", "discount_pct", "markdown_cents")}
                       for row in campaigns],
    }


def expected_price(experience, list_cents):
    if experience.strategy_type == "unit_discount" and experience.discount_pct is not None:
        return int((Decimal(list_cents)*Decimal(str(experience.discount_pct))/100).quantize(Decimal(1), ROUND_HALF_UP))
    if experience.strategy_type == "unit_markdown" and experience.markdown_amount is not None:
        return list_cents-int(Decimal(str(experience.markdown_amount))*100)
    return None


def expected_activity(experience, activity):
    if activity["strategy_type"] != experience.strategy_type:
        return False
    if experience.strategy_type == "unit_discount":
        return (experience.discount_pct is not None and activity["discount_pct"] == experience.discount_pct
                and activity["markdown_cents"] is None)
    if experience.strategy_type == "unit_markdown":
        return (experience.markdown_amount is not None and activity["discount_pct"] is None
                and activity["markdown_cents"] == Decimal(str(experience.markdown_amount))*100)
    return False


def condition_parts(text):
    for part in segments(text):
        yield from (item for item in re.split(r"并且|而且|以及|且|并(?=仅|只|必须|不得)|和(?=仅|只|必须|不得)", part) if item)


class Constraint(NamedTuple):
    kind: str
    compare: str
    expected: object
    excluded: bool
    source: str
    text: str

    def accepts(self, actual):
        occurs = actual in self.expected if self.compare == "in" else OPS[self.compare](actual, self.expected)
        return occurs != self.excluded


CONDITION_LABELS = {"weather":"天气","temperature":"温度","day_type":"工作日／节假日",
                    "season":"季节","inventory":"期初库存","new":"商品属性","old":"商品属性","sizes":"商品属性"}
SOURCE_LABELS = {"title":"经验标题", "action":"经营动作","trigger":"触发条件","limitations":"限制条件",
                 "scenario":"适用场景","inventory_condition":"库存条件","required_conditions":"必须满足",
                 "exclusions":"明确排除","original":"店长原文","structured":"结构化条件"}


def constraint_inputs(context, experience, transcript, provenance):
    for field in ("inventory_condition","required_conditions","exclusions"):
        for part in condition_parts(getattr(context,field) or ""):
            yield field, part
    for field in POLICY_FIELDS:
        for part in condition_parts(getattr(experience,field,None) or ""):
            yield field, part
    for turn in policy_sources(transcript, include_notes=provenance=="ai"):
        for part in condition_parts(turn["text"]):
            yield "original", part


def collect_constraints(context, experience, transcript, provenance):
    rules, unchecked = [], []
    for field, value in (("weather", context.weather if context.weather_requirement=="required" else None),
                         ("day_type",context.day_type),("season",context.season)):
        if value:
            rules.append(Constraint(field,"in",frozenset((value,)),False,"structured",value))
    for field, op in (("min_temperature","至少"),("max_temperature","不超过")):
        value=getattr(context,field)
        if value is not None:
            rules.append(Constraint("temperature",op,value,False,"structured",str(value)))

    for field, part in constraint_inputs(context, experience, transcript, provenance):
        explicit = field in ("inventory_condition","required_conditions","exclusions")
        if NO_LIMIT.search(part) or re.match(r"建议|推荐|可考虑|最好|优先", part) or (SOFT.search(part) and not HARD.search(part)):
            continue
        before = len(rules)
        exclude_field = field == "exclusions"

        def add(kind, compare, value, negative=False):
            rules.append(Constraint(kind,compare,value,exclude_field or negative,field,part))

        for group in ("weather","day_type","season"):
            if group=="weather":
                assertions = weather_assertions(part)
            else:
                assertions = [(value, yes, None) for value, yes in term_claims(part,TERMS[group])]
            scoped_trigger = field=="trigger" and re.search(r"执行|开展|启用|上架|促销|生效|使用|适用",part)
            affirmative = {val for val,yes,mode in assertions if yes and mode!="preference"
                           and (explicit or mode=="required" or scoped_trigger or (group!="weather" and HARD.search(part)))}
            negative = {val for val,yes,_ in assertions if not yes}
            if affirmative:
                add(group,"in",frozenset(affirmative))
            if negative:
                add(group,"in",frozenset(negative),True)

        explicitly_excluded = bool(re.search(r"^(?:排除|不在)|(?:不参加|不参与|不执行|不适用|不做|除外)$",part))
        for key, value, inclusive in temperature_constraints(part):
            op = ("至少" if inclusive else "高于") if key=="min_temperature" else ("不超过" if inclusive else "低于")
            add("temperature",op,value,explicitly_excluded)
        bounds = stock_bounds(part)
        if not re.search(r"销量|周转|可售天数|历史库存|或|剩余库存|期末库存|不需要库存|无需库存",part):
            for op,value in bounds:
                add("inventory",op,value,explicitly_excluded)

        for kind, token in (("new",r"新品|新款"),("old",r"旧款|老款"),("sizes",r"断码")):
            excluded = re.search(rf"(?:{token})(?:款)?(?:不参加|不适用|不参与|不优惠|除外|不打折|不执行)|(?:不含|排除|不做)(?:{token})",part)
            required = re.search(rf"(?:仅限|只限|(?<!不)限|只有|只做|只针对|仅针对)(?:{token})",part)
            if excluded or required or (explicit and re.fullmatch(rf"(?:{token})(?:款|商品)?",part)):
                add(kind,"in",frozenset((True,)),bool(excluded))

        member = re.search(r"(?:仅限|只限|(?<!不)限|只有|必须是|仅对|只对)(?:注册|付费|指定|金卡|银卡|老|新)?会员|会员(?:才|方可|才能|专享|限定)",part)
        if member or (len(rules)==before and (explicit or bounds or HARD.search(part))):
            unchecked.append("暂无法由历史数据核实的条件：" + SOURCE_LABELS[field] + "「" + part + "」。")
    return list(dict.fromkeys(rules)), unchecked


def contradictory(rules):
    domains = {"weather":WEATHER,"day_type":DAY_LABELS,"season":SEASONS,
               "new":(False,True),"old":(False,True),"sizes":(False,True)}
    for kind in CONDITION_LABELS:
        items = [rule for rule in rules if rule.kind==kind]
        if not any(rule.excluded for rule in items) or all(rule.excluded for rule in items):
            continue
        if kind in domains:
            probes = domains[kind]
        else:
            points = sorted({item.expected for item in items})
            if kind=="inventory":
                probes = {0,*(n for value in points for n in (floor(value)-1,floor(value),ceil(value),ceil(value)+1) if n>=0)}
            else:
                probes = [points[0]-1,*points,*((a+b)/2 for a,b in zip(points,points[1:])),points[-1]+1]
        if not any(all(rule.accepts(probe) for rule in items) for probe in probes):
            yield "必须满足条件与排除条件相互矛盾（" + CONDITION_LABELS[kind] + "），请复核。"


def check_hard_conditions(context, rows, environment, store, product, experience, transcript, provenance):
    rules, unchecked = collect_constraints(context, experience, transcript, provenance)
    conflicts = list(contradictory(rules))
    if context.district and context.district not in store["district"]:
        conflicts.append("门店商圈「" + store["district"] + "」与适用商圈「" + context.district + "」不符。")
    if context.audience and context.audience not in store["audience"]:
        unchecked.append("现有客群档案不能确认活动期间满足所填客群条件。")

    failed = {}
    for row in rows:
        day = row["day"]
        env = environment.get(day)
        actual = {"inventory":(row["opening"],str(row["opening"])+" 件"),
                  "new":(product["lifecycle"]=="新品",product["lifecycle"]),
                  "old":(product["lifecycle"]=="旧款",product["lifecycle"]),
                  "sizes":(bool(product["broken_sizes"]),"断码" if product["broken_sizes"] else "非断码")}
        if env is None:
            unchecked.append("缺少 " + day + " 的环境记录。")
        else:
            actual.update(weather=(next(key for key,value in WEATHER.items() if value==env["weather"]),env["weather"]),
                          season=(next(key for key,value in SEASONS.items() if value==env["season"]),env["season"]),
                          temperature=(env["temperature"],str(env["temperature"])+"℃"))
            if env["calendar_verified"]:
                actual["day_type"]=(env["day_type"],DAY_LABELS[env["day_type"]])
            elif any(rule.kind=="day_type" for rule in rules):
                unchecked.append("含假期安排未核实的日期，无法确认日期类型。")
        for rule in rules:
            if rule.kind in actual and not rule.accepts(actual[rule.kind][0]):
                failed.setdefault(rule,[]).append(day+" "+actual[rule.kind][1])
    for rule, observed in failed.items():
        conflicts.append("历史" + CONDITION_LABELS[rule.kind] + "不符合硬性条件：" + "、".join(observed[:4]) +
                         "。来源" + SOURCE_LABELS[rule.source] + "「" + rule.text + "」。")
    return list(dict.fromkeys(conflicts)), list(dict.fromkeys(unchecked))


def history_candidate(db, store_id, context, experience=None, transcript=(), provenance="manual"):
    boundary = "填写明确的商品和实际执行起止日期后，才能核对历史经营记录。"
    if not context or not (context.product_id and context.executed_from and context.executed_to):
        return assessment("no_history", [boundary])
    store = db.execute("SELECT * FROM enterprise_stores WHERE store_id=?", (store_id,)).fetchone()
    if not store:
        return assessment("no_history", ["来源门店暂无经营档案。"])
    product = db.execute("SELECT lifecycle,broken_sizes FROM enterprise_products WHERE id=?", (context.product_id,)).fetchone()
    if not product:
        return assessment("no_history", ["所选标准商品暂无历史目录。"])
    start, end = context.executed_from, context.executed_to
    rows = get_product_history(db, store_id, context.product_id, start, end, end)
    campaigns = get_marketing_history(db, store_id, context.product_id, start, end, end)
    bound, contradictory_goods = binding(experience) if experience is not None else (False, [])
    if contradictory_goods and not rows:
        return assessment("conflict", contradictory_goods)
    if not rows:
        return assessment("no_history", ["该门店、商品及日期范围暂无历史记录。"])
    details = summarize(store_id, context, rows, campaigns)
    complete = details["days"] == details["requested_days"]
    env = {row["day"]:row for row in get_environment_history(db, store_id, start, end, end)}
    conflicts, caveats = check_hard_conditions(context, rows, env, store, product, experience, transcript, provenance)
    conflicts = [*contradictory_goods, *conflicts]
    matching = [row for row in campaigns if experience is not None and expected_activity(experience, row)]
    executed = [row for row in matching if row["implemented"]]
    controls = [row for row in matching if not row["implemented"]]
    if experience is not None:
        if complex_offer(experience, transcript, provenance):
            message = "经验包含额外购买门槛或复杂促销，与单件策略不能等同。"
            (conflicts if executed else caveats).append(message)
        if concurrent_offer(experience, transcript, provenance):
            caveats.append("经验描述含组合营销，不能将经营表现归因于单项价格。")
    actual_campaigns = [row for row in campaigns if row["implemented"]]
    overlapping = [row for row in actual_campaigns if row["concurrent"]]
    # 同店其他商品的活动并非同商品叠加。组合记录本身与同商品同期多活动均需单列。
    overlapping_ids = sorted(set(row["id"] for row in overlapping) | {
        row["id"] for row in actual_campaigns for other in actual_campaigns
        if other["id"] != row["id"] and other["starts_on"] <= row["ends_on"] and row["starts_on"] <= other["ends_on"]
    })
    if experience is not None and experience.execution_status in ("planned", "cancelled") and executed:
        conflicts.append("店长标注未执行或已取消，但发现同策略已执行活动。")
    if experience is not None and experience.execution_status == "active" and controls and not executed:
        conflicts.append("对应策略只找到未执行对照，不能作为已执行记录。")
    if context.combined_marketing is False and overlapping_ids:
        conflicts.append("卡片标记单独执行，历史记录显示同商品存在组合营销。")
    checked = [(row, expected_price(experience, row["list_cents"])) for row in rows
               if experience is not None and row["units"] > 0]
    mismatches = [(row, price) for row,price in checked if price is not None and price != row["price_cents"]]
    if mismatches:
        dates = [f"{row['day']} 实际 {row['price_cents']/100:.2f} 元，策略应为 {price/100:.2f} 元"
                 for row,price in mismatches[:4]]
        conflicts.append("实际成交价格与经验价格不符：" + "；".join(dates) + ("等" if len(mismatches)>4 else "") + "。")
    evidence = {
        "implemented_ids": [row["id"] for row in executed], "control_ids": [row["id"] for row in controls],
        "concurrent_ids": overlapping_ids, "price_days_checked": sum(price is not None for _,price in checked),
        "observed_prices_cents": sorted({row["price_cents"] for row,_ in checked}),
        "price_conflict_days": len(mismatches), "covered_days": len(rows), "environment_days": len(env),
    }
    if not complete:
        caveats.append("历史仅部分覆盖所选执行日期。")
    if not bound:
        caveats.append("商品描述或经营动作不能唯一支持所选标准商品，只能参考同期数据。")
    if experience is None or experience.execution_status != "active":
        caveats.append("缺少店长确认的实际执行状态。")
    if not executed:
        caveats.append("未找到同店、同商品、同期且策略及价格参数一致的实际营销活动。")
    if overlapping_ids or context.combined_marketing is True:
        caveats.append("同期存在或声明存在组合营销，无法作为单项价格策略样本。")
    if experience is not None and experience.execution_status == "active" and len(checked) != len(rows):
        caveats.append("部分或全部日期没有可核对实付价格的成交。")
    for row in rows:
        if executed and not any(a["starts_on"] <= row["day"] <= a["ends_on"] for a in executed):
            caveats.append("已执行活动未覆盖全部执行日期。")
            break
    if context.extra_cost is not None and executed:
        # 只有完整活动窗口的整数分成本可比。
        if any(row["extra_cost_cents"] is None or row["starts_on"] < start.isoformat() for row in executed):
            caveats.append("活动费用窗口覆盖不完整，暂不能比较。")
        elif sum(row["extra_cost_cents"] for row in executed) != int(Decimal(str(context.extra_cost))*100):
            conflicts.append("历史营销活动费用与填报的额外成本不一致。")
    can_link = bound and complete
    if conflicts:
        return assessment("conflict", [*conflicts, *caveats], details, can_link, evidence)
    if caveats:
        return assessment("period_only", caveats, details, can_link, evidence)
    return assessment("execution_match", ["执行活动、成交价格及可核验适用条件吻合。仅可作为后续候选样本，经营效果仍待验证。"],
                      details, can_link, evidence)
