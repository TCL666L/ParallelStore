from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, field_validator, model_validator

Category = Literal["价格促销", "商品陈列", "关联销售", "库存管理", "顾客服务", "其他"]
EvidenceField = Literal[
    "title", "category", "product", "scenario", "trigger", "action",
    "limitations", "discount_pct", "markdown_amount", "outcome",
]

PRICE_FIELDS = ("discount_pct", "markdown_amount")
ExecutionStatus = Literal["active", "planned", "cancelled", "unknown"]
StrategyType = Literal["unit_discount", "unit_markdown", "threshold", "bundle", "gift", "other"]

LABELS = {
    "title": "经验标题",
    "category": "经验类型",
    "product": "商品或品类",
    "scenario": "适用场景",
    "trigger": "触发条件",
    "action": "经营动作",
    "limitations": "限制条件",
    "discount_pct": "折扣比例",
    "markdown_amount": "直接降价金额",
    "outcome": "经营结果",
}


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Scope(Record):
    region: Literal["beijing", "east", "south"]
    store_id: str = Field(min_length=1, max_length=40)
    manager_id: str = Field(min_length=1, max_length=40)
    role: Literal["manager", "regional"]


class Evidence(Record):
    turn: int = Field(strict=True, ge=1, le=80)
    quote: str = Field(min_length=1, max_length=1800)


class Experience(Record):
    title: str = Field(min_length=2, max_length=100)
    category: Category
    product: Optional[str] = Field(default=None, min_length=1, max_length=150)
    scenario: Optional[str] = Field(default=None, min_length=1, max_length=600)
    trigger: Optional[str] = Field(default=None, min_length=1, max_length=600)
    action: str = Field(min_length=2, max_length=800)
    limitations: Optional[str] = Field(default=None, min_length=1, max_length=600)
    discount_pct: Optional[FiniteFloat] = Field(default=None, gt=0, lt=100, strict=True)
    markdown_amount: Optional[FiniteFloat] = Field(default=None, gt=0, le=1000000, strict=True)
    execution_status: Optional[ExecutionStatus] = None
    strategy_type: Optional[StrategyType] = None
    outcome: Optional[str] = Field(default=None, min_length=1, max_length=800)
    evidence: Dict[EvidenceField, List[Evidence]] = Field(default_factory=dict)

    @field_validator("discount_pct", "markdown_amount")
    @classmethod
    def precision(cls, value):
        if value is not None and round(value, 2) != value:
            raise ValueError("价格参数最多保留两位小数")
        return value

    @field_validator("evidence")
    @classmethod
    def limit_quotes(cls, value):
        if any(not 1 <= len(quotes) <= 4 for quotes in value.values()):
            raise ValueError("每个有依据的字段须提供 1 至 4 段引文")
        return value

    @model_validator(mode="after")
    def price_category(self):
        if self.category != "价格促销" and any(getattr(self, field) is not None for field in PRICE_FIELDS):
            raise ValueError("只有价格促销可填写价格参数")
        if self.category != "价格促销" and (self.execution_status is not None or self.strategy_type is not None):
            raise ValueError("只有价格促销可填写执行状态和价格策略类型")
        return self


class ModelExperience(Experience):
    title: Optional[str] = Field(default=None, min_length=2, max_length=100)
    category: Optional[Category] = None
    action: Optional[str] = Field(default=None, min_length=2, max_length=800)


class ModelReply(Record):
    action: Literal["ask", "extract"]
    question: Optional[str] = Field(default=None, min_length=5, max_length=350)
    experience: Optional[ModelExperience] = None

    @model_validator(mode="after")
    def branch(self):
        if self.action == "ask" and self.question and self.experience is None:
            return self
        if self.action == "extract" and self.experience is not None and self.question is None:
            return self
        raise ValueError("ask 需要 question，extract 需要 experience，且不能同时填写")


class StartDraft(Record):
    scope: Scope
    mode: Literal["interview", "manual"]


class Interview(Record):
    scope: Scope
    revision: int = Field(ge=0, strict=True)
    operation: Literal["reply", "finish"]
    message: Optional[str] = Field(default=None, min_length=1, max_length=1800)

    @model_validator(mode="after")
    def reply_requires_message(self):
        if self.operation == "reply" and not self.message:
            raise ValueError("请填写店长回复")
        return self


class DraftRevision(Record):
    scope: Scope
    revision: int = Field(ge=0, strict=True)


class Confirm(DraftRevision):
    confirmed: bool = Field(strict=True)
    experience: Experience
    note: Optional[str] = Field(default=None, min_length=1, max_length=1800)


    @field_validator("confirmed")
    @classmethod
    def explicit_confirmation(cls, value):
        if not value:
            raise ValueError("请明确确认本次保存")
        return value


def missing_fields(data):
    if data is None:
        return []
    return [
        key for key in LABELS
        if data.get(key) is None
        and (key not in PRICE_FIELDS or data.get("category") == "价格促销")
    ]
