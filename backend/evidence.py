import re
import unicodedata
from typing import List

from .models import LABELS, PRICE_FIELDS
from .product_identity import binding

CN_DIGITS = dict(zip("零一二三四五六七八九", "0123456789"))
CN_DIGITS.update({"〇": "0", "两": "2"})
NUMBER = r"(?:[0-9]+(?:\.[0-9]+)?|[零〇一二两三四五六七八九十百千万]+(?:点[零〇一二三四五六七八九]+)?)"
CLAUSE = re.compile(r"(?<=[0-9])\.(?![0-9])|(?<![0-9])\.|[，,。；;！？!?\r\n]")
FOLD = re.compile(rf"(?<!统)({NUMBER})折([零一二三四五六七八九0-9半])?|半价")
PERCENT = re.compile(r"(?:原价的?|折扣(?:比例)?(?:为|是)?[:=]?)\s*([0-9]+(?:\.[0-9]+)?)%")
SAVINGS = re.compile(r"(?:优惠|减免|降价|立减)(?:了|为)?([0-9]+(?:\.[0-9]+)?)%")
AT_LIST_PRICE = ("不打折", "按原价", "维持原价", "保持原价", "原价销售", "不参加促销", "不降价", "无折扣", "不优惠")
NOT_CURRENT = ("没有做", "没做", "未开始", "还没开始", "只是讨论", "没实行", "未实行", "恢复原价", "已取消", "未执行", "不再适用")
EXPIRED = re.compile(
    r"(?:(?:活动|促销|折扣|优惠|方案|策略)(?:期)?(?:已经|现已|已)?|(?:已经|现已|已))"
    r"(?:结束|到期|过期|失效)(?:了|使用)?$"
)
ITEM_EXCLUSION = ("新品", "新款", "其他款", "其余款", "断码款")
POLICY_FIELDS = ("title", "action", "scenario", "trigger", "limitations")
COMPLEX_OFFER = re.compile(
    rf"第{NUMBER}件|满减|买赠|买{NUMBER}(?:件)?(?:送|赠)|"
    rf"(?:买|购买|任选|加购){NUMBER}件|{NUMBER}件起|凑单|加价购|组合购|满额|多件|整单优惠|阶梯|多档|分档|按购买件数"
)
CONCURRENT_PROMOTION = re.compile(
    r"(?:同时|同期|另行).{0,8}(?:叠加|配合|发放|投放|开展|推出|发了?).{0,12}(?:券|买赠|活动|推广|陈列|满减)"
    r"|(?:叠加|配合).{0,10}(?:会员券|优惠券|买赠|满减)|组合营销|(?:赠送|发放|叠加|加送|同时发)(?:了|额外)?(?:会员|优惠|满减)券"
)
ORDER_THRESHOLD = re.compile(
    rf"(?:单笔(?:消费|订单)?|每单(?:消费|购买)?|订单(?:金额|件数)?|"
    rf"(?:消费|购买)(?:金额|件数|数量)?|结算金额|实付金额)(?:需要|需|须|要)?"
    rf"(?:达到|不低于|不少于|至少|超过|满|≥|>=)(?:购买|消费|买够|买)?{NUMBER}(?:元|块|件)?"
)
PURCHASE_SHORTHAND = re.compile(
    rf"(?:起购|(?:购买|消费)?门槛)(?:是|为|需|至少|:)?(?:满|达到|购买)?{NUMBER}(?:件|元|块)|"
    rf"满{NUMBER}(?:元|块|件)?(?:才|方可|即可|可用|起|打|享|立减|减|{NUMBER}折|$)|"
    rf"满{NUMBER}(?:元|块|件)|{NUMBER}件(?:(?:及以上|或以上|以上)(?:$|才|方可)|"
     rf"(?:及以上|或以上|以上)?(?:半价|(?:打|享)?{NUMBER}折))"
)
STOCK_PREFIX = re.compile(r"(?:库存|现有库存|剩余库存|备货|销量|日销|销售量)(?:量|数量)?(?:超过|高于|低于|不低于|不少于|达到|至少|不足|已|为)?$")
AMOUNT = re.compile(rf"(?:直接降价(?:金额)?|降价|每件减|每件少|直降|立减|下调)(?:了|为|是|:)?({NUMBER})(?:元|块)")
PRICE_INTENT = re.compile(r"打|按|折扣|降至|做|给|用|促销|优惠|半价|改为|改成|调到|调整为|确定为")
PROMOTION = re.compile(r"促销|折扣|打折|降价|特价|优惠|直降|立减|每件减|打.+折")
DISCOUNT_QUESTION = re.compile(r"几折|多少折|什么折扣|(?:折扣(?:比例|力度)?|优惠幅度)(?:具体|最终|当时)?(?:是|为|有)?(?:多少|多大)|原价的?百分之几")
NEGATIVE = re.compile(r"没|未|不(?:想|愿|打|降|减|做|用|到|准备|确定|执行|实施|采用|会|是|允许|再)|"
                      r"不能|无折扣|未遂|并非|而非|否决|停用|停止|撤销|取消|暂停|放弃|作废|叫停|终止|避免")
UNEXECUTED = re.compile(r"(?:没(?:有)?|尚未|并未|从未|未能|不再|不予)(?:最终|实际|真正)?(?:执行|实施|落实|落地|采用)|"
                        r"(?:撤销|取消|暂停|叫停|作废|放弃|终止)(?:了)?(?:这次|本次|该)?(?:促销|活动|方案|折扣|降价)|"
                        r"(?:最终|随后|后来|活动|方案|折扣|降价).{0,6}(?:撤销|取消|作废|叫停|放弃|终止)|"
                        r"^(?:已)?(?:撤销|取消|暂停|叫停|作废|放弃|终止)(?:了)?$|"
                        r"仅供参考|可能调整|尚未决定|待确认|仅是提议|只是计划|"
                        r"(?:后来|随后|最终).{0,5}(?:调整了|改了|变更了)")
UNCERTAIN = re.compile(r"考虑|计划|建议|提议|要求|假设|假如|打算|拟|预计|准备|"
                       r"想(?:要|给|把|打|降|改)|尚未|是否|能否|要不要|大概|大约|约为|左右|大致|"
                       r"可能|或许|明天|下周|下个月|即将|待定|看情况|或者|还是|区间")
REVISION = re.compile(r"改为|改成|改到|调整为|更正为|修正为|而是|实际(?:是|为|采用|执行|落地|给|打)|"
                      r"最终(?:是|为|采用|执行|定为|按|打)|最后(?:是|为|采用|确定|执行|按|打)")
DISJUNCTION = re.compile(r"或|还是|二选一")
UNPARSED_PRICE = re.compile(rf"(?:降价|售价|现价|直降|立减|折扣|便宜|满减).{{0,5}}(?:{NUMBER}|百分之)")
PRICE_RANGE = re.compile(rf"(?:折|%|元|块)(?:到|至|~|-){NUMBER}")
METRIC = r"销量|销售量|销售额|销售收入|营业收入|业绩|营业额|营收|毛利|利润|客流|客单价|成交|售出|卖出|转化率|售罄"
RESULT_LINK = re.compile(rf"{METRIC}|效果|反馈|同比|环比|增长|提升|下滑|下降|翻(?:了)?(?:番|倍)|少了|多了")
RESULT_CLAIM = re.compile(rf"{METRIC}|卖得|好卖|畅销")
TRIGGER_TAIL = re.compile(r"(?:时|后)?(?:才|就|再)(?:会|开始)?(?:做|打|开展|进行|启动|安排|实施)(?:促销|折扣|活动|打折)")
QUANTIFIED = re.compile(
    r"[0-9%％￥¥]|" + NUMBER
    + r"\s*(?:折|件|条|套|张|人|天|日|周|月|年|次|元|块|成|倍|番|单|个|款|点|小时|分钟|家|期|级|档|亿)"
    r"|百分之|千分之|百分点|半价|过半|近半|减半|翻倍|翻(?:了)?(?:[一两二三四五六七八九]?)番|一半|"
    r"(?:破|突破|涨|增|降|减|达|超|过|不足|至少|多|少)(?:到|了|至|过|近|约)?[零〇一二两三四五六七八九十百千万亿数几]"
    r"|(?:数|几|数以)[十百千万亿]|[千万亿](?:余|多|级)"
)


def normalize(text):
    return re.sub(r"[ \t]+", "", unicodedata.normalize("NFKC", text)).strip()


def clauses(text):
    return [part.strip() for part in CLAUSE.split(normalize(text)) if part.strip()]


def number_value(value):
    if value[0].isascii():
        return float(value)
    if "点" in value:
        integer, fraction = value.split("点")
        return number_value(integer) + float("0." + "".join(CN_DIGITS[ch] for ch in fraction))
    if all(ch in CN_DIGITS for ch in value):
        return float("".join(CN_DIGITS[ch] for ch in value))
    total, section, digit = 0, 0, 0
    for ch in value:
        if ch in CN_DIGITS:
            digit = int(CN_DIGITS[ch])
        elif ch == "万":
            total += (section + digit or 1) * 10000
            section, digit = 0, 0
        else:
            section += (digit or 1) * {"十": 10, "百": 100, "千": 1000}[ch]
            digit = 0
    return float(total + section + digit)


def fold_pct(match):
    if match[1] is None:
        return 50.0
    basis = number_value(match[1])
    if match[2]:
        tail = 5 if match[2] == "半" else int(CN_DIGITS.get(match[2], match[2]))
        return basis * 10 + tail if 0 < basis < 10 and basis.is_integer() else 0
    if basis <= 10:
        return round(basis * 10, 10)
    # 八五折是常见连读写法；十一折、十一点五折没有有效的实付折扣含义。
    if len(match[1]) == 2 and all(ch.isascii() or ch in CN_DIGITS for ch in match[1]) and basis.is_integer():
        return basis
    return 0


def contains_phrase(part, words):
    return not part.startswith(ITEM_EXCLUSION) and any(word in part for word in words)


def price_mentions(part):
    mentions = [(hit.start(), "discount_pct", fold_pct(hit)) for hit in FOLD.finditer(part)]
    mentions.extend((hit.start(), "discount_pct", float(hit[1])) for hit in PERCENT.finditer(part))
    mentions.extend((hit.start(), "discount_pct", round(100 - float(hit[1]), 10)) for hit in SAVINGS.finditer(part))
    mentions.extend((hit.start(), "markdown_amount", number_value(hit[1])) for hit in AMOUNT.finditer(part))
    return mentions


def price_turn(text, allow_short=False, recorded=False, leading_short=False):
    """按顺序保留当前生效的价格与所在完整分句，保守处理否定、计划和取消。"""
    candidates = {}
    review, replaces = False, False
    parts = clauses(text)
    for index, part in enumerate(parts):
        mentions = price_mentions(part)
        at_list_price = contains_phrase(part, AT_LIST_PRICE) and not PERCENT.search(part)
        if not recorded and (at_list_price or contains_phrase(part, NOT_CURRENT) or UNEXECUTED.search(part)):
            review = True
            continue
        if not mentions:
            if UNPARSED_PRICE.search(part):
                review = True
            continue
        revision = list(REVISION.finditer(part))
        doubtful = NEGATIVE.search(part) or UNCERTAIN.search(part)
        if (not recorded and doubtful) or DISJUNCTION.search(part) or PRICE_RANGE.search(part):
            review = True
            continue
        if FOLD.search(part) and not (allow_short or (leading_short and index == 0) or revision or PRICE_INTENT.search(part)):
            review = True
            continue
        if revision:
            # 只认修正标记之后唯一明确的有效价格，诸如“改为九折或八折”仍需复核。
            final = [mention for mention in mentions if mention[0] >= revision[-1].end()]
            if not final and len(mentions) == 1 and mentions[0][0] >= revision[-1].start():
                final = mentions
            if len(final) != 1:
                review = True
                continue
            mentions = final
        if any(not (0 < value < 100 if field == "discount_pct" else 0 < value <= 1000000)
               for _, field, value in mentions):
            review = True
            continue
        if revision:
            candidates.clear()
            review, replaces = False, True
        for _, field, value in mentions:
            candidates.setdefault((field, value), set()).add(part)
    return candidates, review, replaces


def transcript_prices(transcript, recorded=False):
    """跨轮保留有效价格。仅价格追问后的店长短答可以省略动作前缀。"""
    current = {}
    review, promotion_seen = False, False
    for index, message in enumerate(transcript):
        role, text = message["role"], message["text"]
        if role not in ("manager", "note"):
            continue
        previous = transcript[index - 1] if index else None
        parts = clauses(text)
        short_discount = (role == "manager" and parts and FOLD.fullmatch(parts[0]) and previous
                          and previous["role"] == "assistant" and promotion_seen
                          and DISCOUNT_QUESTION.search(normalize(previous["text"])))
        candidates, uncertain, replaces = price_turn(text, recorded=recorded, leading_short=bool(short_discount))
        if replaces or (role == "note" and len(candidates) == 1 and not uncertain):
            current.clear()
            review = False
        for price, source in candidates.items():
            current.setdefault(price, set()).update((index + 1, part) for part in source)
        review = review or uncertain
        if role == "manager" and PROMOTION.search(text):
            promotion_seen = True
    return current, review


def action_price_issue(experience):
    prices = [(field, getattr(experience, field)) for field in PRICE_FIELDS if getattr(experience, field) is not None]
    if len(prices) == 2:
        return "价格策略只能二选一，请保留折扣比例或直接降价金额中的一项。"
    if not prices or not experience.action:
        return None
    recorded = experience.execution_status in ("planned", "cancelled", "unknown")
    parsed, review, _ = price_turn(experience.action, allow_short=True, recorded=recorded)
    list_price_only = not parsed and any(
        any(word in part for word in AT_LIST_PRICE) for part in clauses(experience.action)
    )
    if list_price_only:
        return "经营动作明确为原价或未优惠，请清空折扣或降价参数。"
    if review or (parsed and set(parsed) != set(prices)):
        label = LABELS[prices[0][0]]
        return f"经营动作中的价格与「{label}」不一致或尚未确认，请核对后修改。"
    return None


def source_clauses(refs, sources):
    return {(ref.turn, part) for ref in refs if ref.quote in sources.get(ref.turn, "")
            for part in clauses(sources[ref.turn]) if part in clauses(ref.quote)}


def price_evidence_supported(field, value, transcript, quoted_clauses, recorded=False):
    candidates, review = transcript_prices(transcript, recorded=recorded)
    price = (field, value)
    return not review and set(candidates) == {price} and bool(candidates[price] & quoted_clauses)


def policy_sources(transcript, include_notes):
    roles = ("manager", "note") if include_notes else ("manager",)
    turns = [turn for turn in transcript if turn["role"] in roles]
    if not include_notes:
        note = next((turn for turn in reversed(transcript) if turn.get("manager_supplement")), None)
        if note:
            turns.append(note)
    return turns


def policy_passages(experience, transcript, include_notes):
    fields = [getattr(experience, field) or "" for field in POLICY_FIELDS]
    if experience.business_context:
        fields += [getattr(experience.business_context, field) or ""
                   for field in ("inventory_condition", "required_conditions", "exclusions")]
    return fields + [turn["text"] for turn in policy_sources(transcript, include_notes)]


def execution_contradicted(experience, transcript, include_notes):
    return any(contains_phrase(part, NOT_CURRENT) or UNEXECUTED.search(part) or EXPIRED.search(part)
               for text in policy_passages(experience, transcript, include_notes) for part in clauses(text))


def complex_offer(experience, transcript, provenance):
    for text in policy_passages(experience, transcript, include_notes=provenance == "ai"):
        for part in clauses(text):
            if COMPLEX_OFFER.search(part) or ORDER_THRESHOLD.search(part):
                return True
            # 只有购买语义的数量参与判断，例如“库存超过100件打九折”是库存触发。
            if any(not STOCK_PREFIX.search(part[:match.start()]) for match in PURCHASE_SHORTHAND.finditer(part)):
                return True
    return False


def concurrent_offer(experience, transcript, provenance):
    context = experience.business_context
    if context and context.combined_marketing is True:
        return True
    return any(CONCURRENT_PROMOTION.search(part) and not re.search(
                   r"没有|从未|未曾|未|不(?:再|同时|叠加|配合|发|做|采用)|无(?:其他|叠加|组合)", part)
               for text in policy_passages(experience, transcript, include_notes=provenance == "ai")
               for part in clauses(text))


def card_price_facts(experience):
    prices = set()
    for field in POLICY_FIELDS:
        candidates, _, _ = price_turn(getattr(experience, field) or "", allow_short=True)
        prices.update(candidates)
    return prices


def demo_strategy_type(experience):
    if experience.discount_pct is not None:
        return "unit_discount"
    if experience.markdown_amount is not None:
        return "unit_markdown"
    return None


def simulation_exclusion(experience, transcript, provenance):
    _, product_issues = binding(experience)
    if product_issues:
        return " ".join(product_issues)
    if experience.category != "价格促销":
        return "本工作台仅计算单件价格策略。"
    if experience.execution_status != "active" and not (provenance == "demo" and experience.execution_status is None):
        return "执行状态尚未确认，或策略当前不适用。"
    strategy_type = experience.strategy_type
    if strategy_type is None and provenance == "demo":
        strategy_type = demo_strategy_type(experience)
    expected = {"unit_discount": "discount_pct", "unit_markdown": "markdown_amount"}.get(strategy_type)
    if not expected:
        return "仅明确确认的单件统一折扣、单件固定降价可推演。"
    if concurrent_offer(experience, transcript, provenance):
        return "同时执行组合营销，当前工作台无法将经营变化归因于单项价格。"
    if complex_offer(experience, transcript, provenance):
        return "经营描述涉及额外购买条件，不适用于单件推演。"
    if execution_contradicted(experience, transcript, include_notes=provenance == "ai"):
        return "经营描述或店长依据显示策略当前未执行。"
    value = getattr(experience, expected)
    expected_price = (expected, value)
    if value is None or action_price_issue(experience):
        return "价格参数缺失，或与动作、策略类型不一致。"
    # A scoped item exclusion is compatible with an active reduced price on other items.
    for passage in policy_passages(experience, transcript, include_notes=provenance == "ai"):
        _, review, _ = price_turn(passage, allow_short=True)
        if review and any(contains_phrase(part, AT_LIST_PRICE) and not PERCENT.search(part) for part in clauses(passage)):
            return "经营描述中的原价或未优惠说明与所选价格冲突。"
    facts = card_price_facts(experience)
    if facts - {expected_price}:
        return "不同字段记载的价格与所选策略冲突。"
    if provenance == "ai":
        sources = {i: turn["text"] for i, turn in enumerate(transcript, 1) if turn["role"] in ("manager", "note")}
        quotes = source_clauses(experience.evidence.get(expected, []), sources)
        if not price_evidence_supported(expected, value, transcript, quotes):
            return "当前单件价格缺少可核验的原文依据。"
    else:
        # 手工录入的表单本身可提供依据；自动生成的归档便笺不能反向证明价格。
        supplied = policy_sources(transcript, False)
        written_turns = [turn for turn in transcript if turn["role"] == "assistant" or turn in supplied]
        recorded, review = transcript_prices(written_turns)
        if review or set(recorded) - {expected_price}:
            return "店长原文或补充依据存在价格冲突。"
        if expected_price not in facts and expected_price not in recorded:
            return "当前单件价格缺少经营描述或店长原文依据。"
    return None


def simulation_price_valid(experience, transcript, provenance):
    return simulation_exclusion(experience, transcript, provenance) is None


def reuses_structured_price(part, experience):
    """同卡片的标题或动作可复述单一价格，结构化价格仍须通过独立原文核验。"""
    candidates, review, _ = price_turn(part, allow_short=True)
    if review or len(candidates) != 1:
        return False
    field, value = next(iter(candidates))
    without_price = SAVINGS.sub("", PERCENT.sub("", AMOUNT.sub("", FOLD.sub("", part))))
    return getattr(experience, field) == value and not QUANTIFIED.search(without_price)


def verify(experience, transcript, require_grounding):
    """价格一致性适用于人工和 AI。AI 字段另查引文位置、句意与数字。"""
    sources = {i: turn["text"] for i, turn in enumerate(transcript, 1)
               if turn["role"] in ("manager", "note", "demo")}
    action_issue = action_price_issue(experience)
    issues: List[str] = [action_issue] if action_issue else []
    if experience.execution_status == "active" and execution_contradicted(experience, transcript, include_notes=require_grounding):
        issues.append("原文或经营动作显示策略未执行、已失效或已恢复原价，请复核执行状态。")
    expected = {"unit_discount": "discount_pct", "unit_markdown": "markdown_amount"}.get(experience.strategy_type)
    if expected and any(getattr(experience, key) is not None for key in PRICE_FIELDS if key != expected):
        issues.append("策略类型与填写的价格参数不一致，请更正类型或清空不适用参数。")
    recorded = experience.execution_status in ("planned", "cancelled", "unknown")
    for field, label in LABELS.items():
        value = getattr(experience, field)
        refs = experience.evidence.get(field, [])
        if value is None:
            if refs:
                issues.append(f"{label}：字段为空，请移除对应依据。")
            continue
        for ref in refs:
            if ref.quote not in sources.get(ref.turn, ""):
                issues.append(f"{label}：第 {ref.turn} 条依据在店长原文中找不到，请复核。")
        if not require_grounding:
            continue
        if not refs:
            issues.append(f"{label}：请补充店长原文依据，或将未知信息留空。")
            continue
        quotes = source_clauses(refs, sources)
        if field in PRICE_FIELDS:
            if not price_evidence_supported(field, value, transcript, quotes, recorded=recorded):
                issues.append(f"{label}：原文未说明该价格实际生效、存在冲突或无法核验，请复核。")
        elif field != "category":
            quoted_parts = {part for _, part in quotes}
            for part in clauses(value):
                quantified = QUANTIFIED.search(part)
                result_claim = field == "outcome" and RESULT_CLAIM.search(part)
                if not quantified and not result_claim:
                    continue
                can_reuse_price = ((field == "title" and bool(quoted_parts))
                                   or (field == "action" and any(PROMOTION.search(quote) for quote in quoted_parts)))
                if can_reuse_price and reuses_structured_price(part, experience):
                    continue
                if field == "trigger" and any(
                    quote.startswith(part) and TRIGGER_TAIL.fullmatch(quote[len(part):]) for quote in quoted_parts
                ):
                    continue
                if part not in quoted_parts or (field == "outcome" and quantified and not RESULT_LINK.search(part)):
                    issues.append(f"{label}：请引用支持该成果或数字的完整原句，主观反馈不能推导经营指标，请复核。")
                    break
    return issues
