
"""在店长原文的完整分句内核验结构化条件。"""
import re

from .evidence import CLAUSE, NUMBER, normalize, number_value
from .product_identity import SKU_CATEGORIES, categories

TERMS = {
    "goal": {"profit": ("毛利","利润"), "inventory": ("消化库存","清理库存","去库存","清库存","清理积压","减少积压"),
             "revenue": ("销售额","营业额","营收","成交额"), "traffic": ("引流","客流")},
    "weather": {"sunny": ("晴天","天晴","阳光充足","晴朗"), "cloudy": ("多云","阴天"),
                "rain": ("下雨","降雨","雨天","降水","有雨"), "snow": ("雪天","下雪","降雪","有雪")},
    "season": {"spring": ("春季","春天","春装","春"), "summer": ("夏季","夏天","夏装","夏"),
               "autumn": ("秋季","秋天","秋装","秋"), "winter": ("冬季","冬天","冬装","冬")},
    "day_type": {"workday": ("工作日","周中","平日"), "weekend": ("周末","双休日"),
                 "holiday": ("节假日","节日","假期")},
}
DATE_TEXT = re.compile(r"(?<!\d)(\d{4})[年/-](\d{1,2})[月/-](\d{1,2})(?:日|号)?(?!\d)")
# 否定保留在引文所在分句，只有明确的纠正才能替换较早的说法。
SPLIT = re.compile(CLAUSE.pattern + r"|但是|不过|然而|但(?=.{0,10}(?:库存|客群|只有|仅|必须|不|晴|雨|多云|售价|成本))")
REVISE = re.compile(r"更正|纠正|说错|记错|改为|改成|应是|而是|实际按|实际为|最终改")
NO_LIMIT = re.compile(r"不限(?:制|于)?|不作限制|没有限制|无需限制|不要求|不强制")
HARD = re.compile(r"必须|仅限|只限|仅在|只有|只能|只在|只允许|仅|才|(?<!不)限|不得|门槛|硬性")
SOFT = re.compile(r"优先|偏好|建议|更适合|可能|最好|倾向|更好|较好|更佳|通常")
BEFORE_NEGATION = re.compile(r"(?:从未|未|并未|不(?:在|于|限于|针对|面向|适用|需要|要求|考虑|选择|安排|含|包括|允许|会)|没有|避免|排除|除去|避开|并非|不是|非)(?:在|是|所有|这种|该)?$")
AFTER_NEGATION = re.compile(r"^(?:均|都|也|期间|时|情况下|并)*(?:不(?:参加|参与|执行|开展|做|符合|适用|建议|优惠|安排|合适|允许|必|是|要求|强制)|取消|排除|除外|除开|禁止|不能|非必要)")
COMBO_TERM = re.compile(r"(?:同时|同期|另行).{0,8}(?:开展|执行|发放|投放|叠加|搭配|做|发).{0,16}(?:券|促销|营销|活动|推广|陈列)|叠加|组合营销|配合.{0,8}(?:活动|推广|优惠)|另有.{0,8}(?:活动|促销|券)")
COMBO_NO = re.compile(r"(?:没有|没|无|未曾|未|并未|不|从未)(?:再|同时|同期|任何)?(?:叠加|搭配|开展其他|开展附加|做其他|做任何|有其他|其他|附加|组合|同时营销)|单独(?:执行|开展|促销|做)|只有这一项|仅(?:做|有|执行|调)|只(?:做|有|执行|调)")
SIGNED = rf"(?:零下|负|-)?{NUMBER}"
DEGREE = r"(?:摄氏度|°C|°c|°|度)"
TEMP_RANGE = re.compile(rf"(?P<low>{SIGNED})(?:{DEGREE})?(?:到|至|~|—|–|和|与)(?P<high>{SIGNED}){DEGREE}")
TEMP = re.compile(rf"(?P<num>{SIGNED}){DEGREE}")
UPPER = r"不得高于|不得超过|不能高于|不能超过|不高于|不超过|低于|小于|上限(?:为|是)?|最高(?:为|是)?|至多|最多|至上限|≤|<="
LOWER = r"不得低于|不能低于|不低于|不少于|(?<!不)高于|大于|(?<!不)超过|下限(?:为|是)?|最低(?:为|是)?|至少|≥|>="
TEMP_BEFORE = re.compile(rf"(?:(?P<upper>{UPPER})|(?P<lower>{LOWER}))$")
TEMP_AFTER = re.compile(r"^(?P<upper>以下|以内|及以下|或以下)|^(?P<lower>以上|起|及以上|或以上)")
COST_MARKER = r"(?:额外|实施|活动|营销|宣传|推广|物料|增量)(?:的|实施|营销|活动)?(?:总)?(?:成本|费用|预算|开支|支出)|(?:另外|额外)(?:花费|花了|支出|支付)"
COST_VALUE = re.compile(rf"(?:{COST_MARKER})(?:为|是|共|约|一共|合计|需)?[:：]?(?P<amount>{NUMBER})(?:人民币)?(?:元|块)")
COST_ZERO = re.compile(rf"(?:没有|无|未产生)(?:增加的)?(?:{COST_MARKER})|(?:{COST_MARKER})(?:为|是)?(?:零|0)(?:元|块)?$")
STOCK_BEFORE = re.compile(rf"(?:期初|开店|当日|日初|门店|在手|现有|商品|剩余)?库存(?:量|数量)?(?:需|必须|要|应|需满足)?"
                          rf"(?P<op>不超过|不低于|不少于|低于|超过|达到|高于|大于|小于|至少|最多|至多|≥|≤|=)"
                          rf"(?P<num>{NUMBER})(?:件|条|套|个)?(?![0-9.])")
STOCK_AFTER = re.compile(rf"(?:期初|开店|当日|日初|门店|在手|现有|商品|剩余)?库存(?:量|数量)?(?:需|必须|要)?"
                         rf"(?P<num>{NUMBER})(?:件|条|套|个)?(?P<op>及以上|及以下|以上|以下|起)")


def segments(text):
    """每个分句保留完整的语气和主语，避免相邻分句的阈值或修饰语串用。"""
    return [part.strip() for part in SPLIT.split(normalize(text)) if part.strip()]


def signed_number(raw):
    negative = raw.startswith(("零下", "负", "-"))
    digits = raw[2:] if raw.startswith("零下") else raw[1:] if negative else raw
    return (-1 if negative else 1) * number_value(digits)


def term_claims(part, choices):
    found = set()
    for value, aliases in choices.items():
        for alias in aliases:
            for hit in re.finditer(re.escape(alias), part):
                left, right = part[:hit.start()], part[hit.end():]
                negative = BEFORE_NEGATION.search(left) or AFTER_NEGATION.match(right)
                found.add((value, not negative))
    return found


def weather_assertions(part):
    """仅识别明确的天气对象；库存等其他约束词不能让天气变成硬条件。"""
    claims = set()
    for value, aliases in TERMS["weather"].items():
        for alias in aliases:
            for hit in re.finditer(re.escape(alias), part):
                left, right = part[:hit.start()], part[hit.end():]
                excluded = bool(BEFORE_NEGATION.search(left) or AFTER_NEGATION.match(right))
                subject_tail = re.split(r"且|并且|同时|而|库存|客群|售价|成本|尺码", right, maxsplit=1)[0]
                subject_head = re.split(r"且|并且|同时|而", left)[-1]
                hard = (re.search(r"(?:仅限|只限|仅在|只有|只在|限定在|必须为|必须在|要求为|限于|(?<!不)限|仅|只)$", subject_head)
                        or re.search(r"^(?:时|期间|才|方可|才能|必须满足|是硬性条件){0,2}(?:才|方可|必须|硬性)", subject_tail))
                soft = SOFT.search(subject_tail) or re.search(r"(?:优先|建议|偏好)(?:在)?$", subject_head)
                modality = "preference" if soft else "required" if hard else None
                claims.add((value, not excluded, modality))
    return claims


def temperature_constraints(part):
    if re.search(r"(?:不必|无需|不用|并非|不是)(?:要求|限制|在)?(?:.{0,3})(?:温度|气温|低于|高于|超过|最高|最低)", part):
        return []
    ranges = list(TEMP_RANGE.finditer(part))
    result = []
    for span in ranges:
        lo, hi = signed_number(span["low"]), signed_number(span["high"])
        if lo <= hi:
            result.extend((("min_temperature", lo, True), ("max_temperature", hi, True)))
    matches = [hit for hit in TEMP.finditer(part) if not any(a.start() <= hit.start() < a.end() for a in ranges)]
    for index, hit in enumerate(matches):
        start = matches[index - 1].end() if index else 0
        prefix = part[start:hit.start()]
        prefix = re.sub(r"(?:为|在|是|须|需|要)$", "", prefix)
        # 必须紧邻温度数值，最低/最高字段不能从另一段温度或价格借用符号。
        bound = TEMP_BEFORE.search(prefix) or TEMP_AFTER.search(part[hit.end():])
        if not bound:
            continue
        field = "min_temperature" if bound.lastgroup == "lower" else "max_temperature"
        exclusive = bound[0] in ("高于", "超过", "大于", "低于", "小于")
        result.append((field, signed_number(hit["num"]), not exclusive))
    return result


def temperature_values(part):
    result = {"min_temperature": set(), "max_temperature": set()}
    for key, value, _ in temperature_constraints(part):
        result[key].add(value)
    return result


def combination_state(part):
    if COMBO_NO.search(part):
        return False
    if COMBO_TERM.search(part) and not re.search(r"(?:计划|考虑|拟|打算|建议|可能|尚未|是否).{0,8}(?:组合|叠加|同时|同期)", part):
        return True
    return None


def stock_bounds(part):
    return [(hit["op"], number_value(hit["num"])) for regex in (STOCK_BEFORE, STOCK_AFTER) for hit in regex.finditer(part)]


def passages(quote, text):
    """把逐字引文定位到原句，引用子串时仍保留所在分句。"""
    normalized, fragment = normalize(text), normalize(quote)
    lefts = [0]
    rights = []
    for mark in SPLIT.finditer(normalized):
        rights.append(mark.start())
        lefts.append(mark.end())
    rights.append(len(normalized))
    return [normalized[left:right] for left, right in zip(lefts, rights) if left < right and any(
        hit.start() < right and hit.end() > left for hit in re.finditer(re.escape(fragment), normalized)
    )]


def typed_claims(key, part, weather=None):
    if key in ("weather", "weather_requirement"):
        assertions = weather_assertions(part)
        if key == "weather":
            return {(value, affirmed) for value, affirmed, _ in assertions}
        return {(mode, affirmed) for value, affirmed, mode in assertions if value == weather and mode}
    if key in TERMS:
        if key == "goal" and not re.search(r"旨在|为了|目的|目标|希望|优先|要|想|用来|消化|清理|引流|保住", part):
            return set()
        return term_claims(part, TERMS[key])
    if key in ("product_id", "category_id"):
        codes, _ = categories(part)
        return {(code if key == "category_id" else sku, True)
                for sku, code in SKU_CATEGORIES.items() if code in codes}
    if key in ("min_temperature", "max_temperature"):
        return {(value, True) for value in temperature_values(part)[key]}
    if key == "extra_cost":
        values = {number_value(hit["amount"]) for hit in COST_VALUE.finditer(part)
                  if not BEFORE_NEGATION.search(part[:hit.start()])}
        if COST_ZERO.search(part):
            values.add(0)
        return {(value, True) for value in values}
    if key == "combined_marketing":
        value = combination_state(part)
        return set() if value is None else {(value, True)}
    if key in ("executed_from", "executed_to"):
        if re.search(r"(?:计划|原定|预计|拟定|尚未执行|已取消)", part):
            return set()
        dates = [tuple(map(int, group)) for group in DATE_TEXT.findall(part)]
        if not dates:
            return set()
        start = key == "executed_from"
        single = r"开始|起|当天|当日|一天" if start else r"截止|结束|截至|当天|当日|一天"
        return {(dates[0] if start else dates[-1], True)} if len(dates) >= 2 or re.search(single, part) else set()
    return set()


def context_value_supported(key, context, value, citations, sources):
    # 先核实引用范围，再用完整窗口发现同句否定及后续更正。
    cited = [(index, part) for index, quote in citations for part in passages(quote, sources[index])]
    if key in ("district", "audience", "inventory_condition", "exclusions", "required_conditions", "preferences"):
        return supports_text(key, value, [part for _, part in cited])
    expected = (value.year,value.month,value.day) if key in ("executed_from", "executed_to") else value
    weather = context.weather
    supported = [index for index, part in cited if (expected, True) in typed_claims(key, part, weather)]
    if not supported:
        return False
    scalar = key in ("min_temperature","max_temperature","extra_cost","combined_marketing",
                     "executed_from","executed_to","weather_requirement")
    discussions = []
    correction_turn = None
    for index, raw in sources.items():
        parts = segments(raw)
        corrective = [offset for offset, part in enumerate(parts)
                      if REVISE.search(part) and typed_claims(key, part, weather)]
        if corrective:
            correction_turn = index
            parts = parts[corrective[-1]:]
        discussions.extend((index, typed_claims(key, part, weather)) for part in parts)
    if correction_turn is not None and max(supported) < correction_turn:
        return False
    for index, claims in discussions:
        if correction_turn is not None and index < correction_turn:
            continue
        # 一轮更正中的新值不能被另一轮旧值复活；未更正的多个标量保守复核。
        if (expected, False) in claims:
            return False
        if scalar and any(candidate != expected for candidate, yes in claims if yes):
            return False
    return True


def supports_text(key, value, cited):
    stated = normalize(value).strip("。，；,.")
    if not stated:
        return False
    if key in ("required_conditions", "preferences", "exclusions"):
        claims = segments(stated)
        for claim in claims:
            candidates = [part for part in cited if claim in part]
            if key == "required_conditions":
                valid = any(HARD.search(part) and not SOFT.search(part) for part in candidates)
            elif key == "preferences":
                valid = any(SOFT.search(part) for part in candidates)
            else:
                negation = re.compile(r"不(?:在|参与|适用|执行|参加|做|含|允许|上架|优惠)|排除|除外|禁止")
                valid = any(negation.search(part) and not NO_LIMIT.search(part) for part in candidates)
            if not valid:
                return False
        return bool(claims)
    for part in cited:
        if stated not in part:
            continue
        start = part.find(stated)
        prefix, suffix = part[:start], part[start+len(stated):]
        if BEFORE_NEGATION.search(prefix) or AFTER_NEGATION.match(suffix):
            continue
        if key == "inventory_condition" and stock_bounds(part):
            phase = re.search(r"(?:期初|日初|开店|期末|剩余)库存", part)
            if phase and phase[0] not in stated:
                continue
            stated_bounds = stock_bounds(stated)
            if set(stated_bounds) != set(stock_bounds(part)):
                continue
        return True
    return False
