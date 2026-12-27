"""Chromium 测试服务，默认使用模型测试替身。"""
import json
import os

from backend.ai import DeepSeek
from backend.app import create_app
from backend.business_analysis import ANALYSIS_PROMPT, direction
from backend.db import ROOT


class BrowserProvider(DeepSeek):
    def __init__(self):
        self.live_business = os.environ.get("PARALLELSTORE_LIVE_BUSINESS") == "1"
        self.live_interview = os.environ.get("PARALLELSTORE_LIVE_INTERVIEW") == "1"
        if self.live_business or self.live_interview:
            super().__init__(ROOT)

    @property
    def configured(self):
        return super().configured if self.live_business or self.live_interview else True

    def complete(self, messages):
        if messages[0]["content"] != ANALYSIS_PROMPT:
            return super().complete(messages) if self.live_interview else self.interview_fixture(messages)
        if self.live_business:
            return super().complete(messages)
        context = json.loads(messages[1]["content"])
        fixture = self.analysis_fixture(context)
        if context["stores"][1]["uplift"] == 30:
            fixture["scenarios"][0]["risk"] = "营业额减少，毛利增加，方案一定赚钱。"
        return json.dumps(fixture, ensure_ascii=False)

    @staticmethod
    def interview_fixture(messages):
        turns = json.loads(messages[1]["content"])["transcript"]
        if len(turns) == 1:
            return json.dumps({"action": "ask", "question": "当时对旧款羽绒服打了几折？"}, ensure_ascii=False)
        source = {"turn": 1, "quote": "我给积压的旧款厚羽绒服打折"}
        fields = {"title": "旧款羽绒服促销", "category": "价格促销",
                  "product": "厚羽绒服", "action": "我给积压的旧款厚羽绒服打折",
                  "discount_pct": 90, "strategy_type": "unit_discount", "execution_status": "active"}
        evidence = {key: [source] for key in ("title", "category", "product", "action")}
        evidence["discount_pct"] = [{"turn": 3, "quote": "九折"}]
        return json.dumps({"action": "extract", "experience": {**fields, "evidence": evidence}}, ensure_ascii=False)

    @staticmethod
    def analysis_fixture(context):
        return {
            "recommendation_key": context["ranked"][0],
            "summary": "浏览器测试替身：排序基于当前目标的后端结果。",
            "scenarios": [
                {"key": row["key"], "revenue_change": direction(row["delta"]["revenue"]),
                 "profit_change": direction(row["delta"]["gross_profit"]),
                 "tradeoff": "较低单件毛利需要更多销量弥补。",
                 "risk": "客流转化仍是情景假设。", "trial": "先在同类型门店进行小范围比较。"}
                for row in context["stores"] if row["source"]
            ],
        }


app = create_app(provider=BrowserProvider())
