"""模型仅提供带来源的风险、假设和试点建议。经营事实由计算引擎提供。"""
import json
import re
from typing import List, Literal, Optional

from pydantic import Field, ValidationError

from .ai import ModelError
from .db import ProjectError
from .models import Record

NUMERIC_TEXT = re.compile(
    r"[\d%％￥¥]|百分之|百分点|破[百千万亿]|翻(?:了)?[一两二三]?番|"
    r"(?:[零一二两三四五六七八九十百千万亿]+)(?:元|倍|折(?!扣)|成(?!交|本)|件|万元)|"
    r"(?:赚|盈利|售出|卖出)(?:了|到|达|约)?[零一二两三四五六七八九十百千万亿]+(?=$|[，。！？；,])"
)
METRICS = {"销售收入": "revenue", "营业收入": "revenue", "销售额": "revenue", "营业额": "revenue",
           "营收": "revenue", "商品毛利润": "gross_profit", "毛利润": "gross_profit", "毛利": "gross_profit",
           "销售量": "sales", "销量": "sales", "剩余库存": "remaining", "库存消化率": "sell_through",
           "库存": "remaining", "商品毛利率": "margin", "毛利率": "margin"}
CHANGES = {"增加": "up", "上升": "up", "增长": "up", "上涨": "up", "提升": "up", "提高": "up",
           "上扬": "up", "更高": "up", "增多": "up", "走高": "up", "暴涨": "up",
           "减少": "down", "下降": "down", "下滑": "down", "降低": "down", "下跌": "down",
           "回落": "down", "受损": "down", "更低": "down", "走低": "down", "变少": "down", "暴跌": "down",
           "持平": "flat", "不变": "flat"}
CLAIM = re.compile(
    r"(?<!单件)(?P<metric>" + "|".join(METRICS) + r")(?!率|需要|假设)"
    r"(?:比对照|较对照|较基准|较原价|相比|明显|有所|显著|小幅|大幅|实际|反而|也|则|却|还|已经|已|会|将|可能|出现|略有|略)*"
    r"(?P<change>" + "|".join(CHANGES) + r")"
)
UNSUPPORTED = re.compile(
    r"必然|必定|保证(?:盈利|赚钱|获利|成功)|确保(?:盈利|赚钱|获利|成功)|"
    r"(?:一定|肯定|稳赚(?:不赔)?).{0,6}(?:赚钱|盈利|获利|回本)|稳赚|"
    r"无(?:需|须|需再)(?:人工)?(?:验证|复核|试点)|实际已经实现|已经证实|"
    r"(?:实际|真实|已|已经)(?:经营|门店|试点|结果|已|经|实现|取得|确认|观察到|证明){0,5}"
    r"(?:盈利|亏损|赚钱|获利|挣钱|回本|正收益)|"
    r"(?:方案|策略|模拟|本次|试点|门店)(?:已经|已|成功)?(?:盈利|亏损|赚钱|回本)|"
    r"排名|名列|领先(?:其他|对照|基准)|(?:表现|方案|策略|收益|毛利|销量|营收|营业额)(?:最佳|最优|最高|最好)|"
    r"(?:最优|最佳|最好)(?:策略|方案|选择)|第[一二三四五六七八九]名"
)
CONDITIONAL = re.compile(r"^(?:如果|假如|假设|若|倘若)|可能|或许|不确定|尚待验证|存在.{0,10}风险")
FACT_CONTEXT = re.compile(r"实际(?:经营|门店|试点|已经)|真实(?:经营|门店|试点)|已经|实测|证实|但本次|而本次")
SOURCE_TEXT = re.compile(r"(?:PS|SIM)[-－–—]", re.I)
Direction = Literal["up", "down", "flat"]

ANALYSIS_PROMPT = """
你是平行门店试点分析助手。输入是人工假设下的情景模拟，不是真实销量预测。
请为每个非对照策略写风险、需要验证的假设和小范围试点建议，按给出的 key 引用该策略。不得写错指定版本。
只返回一个 JSON object，不得写排序、推荐、收益、库存数量、指标方向、涨跌分析、数字、折数、市场事实或新编号。不得宣称实际试点已有结果，也不得保证盈利。
风险和假设请使用“客流响应需要验证”“仅适用于库存与尺码符合条件的旧款”等表达。
试点只写如何选择对照、记录售出与退货、何时复核，不预测结果。每项一句简短中文。
JSON 例：
{"scenarios":[{"key":"原样复用输入中的key","risk":"积压尺码不齐时可比性较弱。",
"assumption":"顾客对促销的响应需要现场确认。","trial":"选择同类门店作为对照并同步记录退货。"}]}
""".strip()


class Interpretation(Record):
    key: str = Field(min_length=1, max_length=55)
    risk: str = Field(min_length=6, max_length=220)
    assumption: Optional[str] = Field(None, min_length=6, max_length=220)
    trial: str = Field(min_length=6, max_length=220)
    # 兼容历史结果与已有客户端测试。旧说明经核验后仍不对外展示。
    revenue_change: Optional[Direction] = None
    profit_change: Optional[Direction] = None
    tradeoff: Optional[str] = Field(None, max_length=220)


class Analysis(Record):
    scenarios: List[Interpretation] = Field(min_length=1, max_length=2)
    recommendation_key: Optional[str] = Field(None, min_length=1, max_length=55)
    summary: Optional[str] = Field(None, max_length=280)


def direction(delta):
    if delta is None:
        return None
    return "up" if delta > 0 else "down" if delta < 0 else "flat"


def checked_claims(text):
    if NUMERIC_TEXT.search(text) or SOURCE_TEXT.search(text) or UNSUPPORTED.search(text):
        raise ProjectError(502, "AI 建议含未经核验的数值、来源或经营结论，计算结果已保留。")
    for sentence in re.split(r"[。！？；!?;\\n]", text):
        for hit in CLAIM.finditer(sentence):
            clause = re.split(r"[，,]", sentence[:hit.start()])[-1]
            wording = clause + hit.group()
            if not CONDITIONAL.search(wording.strip()) or FACT_CONTEXT.search(wording):
                yield hit, clause


def validate_analysis(raw, result):
    try:
        parsed = Analysis.model_validate_json(raw)
    except ValidationError:
        raise ProjectError(502, "AI 分析结构无效，计算结果已保留，可重新分析。") from None
    expected = {store["key"]: store for store in result["stores"] if store["source"]}
    versions = {}
    for key, store in expected.items():
        versions.setdefault(store["source"]["id"], []).append(key)
    # 裸编号只在本次快照中能唯一绑定时使用；模型写出的显式版本必须完全吻合。
    unique_ids = {identity: keys[0] for identity, keys in versions.items() if len(keys) == 1}
    resolved = [item.key if item.key in expected else unique_ids.get(item.key) for item in parsed.scenarios]
    if ((parsed.recommendation_key is not None and parsed.recommendation_key != result["ranked"][0])
            or len(resolved) != len(expected) or set(resolved) != set(expected)):
        raise ProjectError(502, "AI 分析的策略来源或排序与计算不符，计算结果已保留。")

    for hit, clause in checked_claims(parsed.summary or ""):
        metric, change = METRICS[hit["metric"]], CHANGES[hit["change"]]
        # 旧版摘要中的对照比较仅在快照支持时接受，摘要本身不进入展示。
        if not (re.search(r"(?:原价|基准|对照)组(?:的)?$", clause)
                and all(store["delta"].get(metric) is not None and direction(-store["delta"][metric]) == change
                        for store in expected.values())):
            raise ProjectError(502, "AI 历史摘要与后端计算无法核对，计算结果已保留。")
    safe_scenarios = []
    for item, key in zip(parsed.scenarios, resolved):
        delta = expected[key]["delta"]
        if any(value is not None and value != direction(delta[metric])
               for value, metric in ((item.revenue_change, "revenue"), (item.profit_change, "gross_profit"))):
            raise ProjectError(502, "AI 分析的变化方向与后端计算不符，计算结果已保留。")
        for hit, _ in checked_claims(item.tradeoff or ""):
            if direction(delta.get(METRICS[hit["metric"]])) != CHANGES[hit["change"]]:
                raise ProjectError(502, "AI 文字与后端经营变化矛盾，计算结果已保留。")
        public = (item.risk, item.assumption or "", item.trial)
        if any(list(checked_claims(text)) for text in public):
            raise ProjectError(502, "AI 建议含未经核验的指标变化，计算结果已保留。")
        safe_scenarios.append({"key": key, "risk": item.risk, "assumption": item.assumption, "trial": item.trial})
    return {"scenarios": safe_scenarios}


def visible_analysis(raw, result):
    """保留原快照，只提供通过当前校验的历史建议。"""
    if raw is None:
        return None
    try:
        return validate_analysis(raw, result)
    except ProjectError:
        return None


def analyze(provider, current):
    result = current["result"]
    context = {**current["input"], "stores": result["stores"], "ranked": result["ranked"],
               "sensitivity": {key: result["sensitivity"][key] for key in ("baseline_profit", "inventory_cap_at", "min", "max")}}
    messages = [{"role": "system", "content": ANALYSIS_PROMPT},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False)}]
    try:
        raw = provider.complete(messages)
    except ModelError as error:
        raise ProjectError(error.status, str(error)) from None
    return validate_analysis(raw, result)
