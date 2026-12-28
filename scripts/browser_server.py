"""Chromium 回归验收服务，默认使用明确标记的模型测试替身。"""
import json
import os
import re

import httpx

from backend.ai import DeepSeek
from backend.app import create_app
from backend.business_analysis import ANALYSIS_PROMPT, direction
from backend.db import ROOT
from backend.weather import Weather


class BrowserProvider(DeepSeek):
    def __init__(self):
        self.live_business = os.environ.get("PARALLELSTORE_LIVE_BUSINESS") == "1"
        self.live_interview = os.environ.get("PARALLELSTORE_LIVE_INTERVIEW") == "1"
        if self.live_business or self.live_interview:
            super().__init__(ROOT)

    @property
    def configured(self):
        return bool(self.key) if self.live_business or self.live_interview else True

    def complete(self, messages):
        if messages[0]["content"] != ANALYSIS_PROMPT:
            payload = json.loads(messages[1]["content"])
            if "guidance" in payload:
                return json.dumps({
                    "strategy": payload["strategy"], "recommendation": payload["context"]["decision"],
                    "activity_ids": [x["activity"] for x in payload["context"]["activities"][:1]],
                    "focus": ["margin","stock","compare"],"explanation":list(payload["local_facts"])},
                )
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
        match = re.search(r"实际执行从(\d{4}-\d{2}-\d{2})至(\d{4}-\d{2}-\d{2})", turns[0]["text"])
        dates = [{"turn": 1, "quote": match[0]}]
        weather = [{"turn": 1, "quote": "仅晴天执行"}]
        metadata = {"product_id": "SKU-DOWN", "category_id": "down",
                    "executed_from": match[1], "executed_to": match[2],
                    "weather": "sunny", "weather_requirement": "required",
                    "evidence": {"executed_from": dates, "executed_to": dates, "weather": weather,
                                 "weather_requirement": weather, "product_id": [source], "category_id": [source]}}
        if "不在雨天执行" in turns[0]["text"]:
            metadata["weather"] = "rain"
            metadata["evidence"]["weather"] = [{"turn": 1, "quote": "雨天"}]
        fields = {"business_context": metadata, "title": "旧款羽绒服促销", "category": "价格促销",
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


def offline_weather(url, **kwargs):
    raise httpx.ConnectTimeout("Chromium offline weather fixture", request=httpx.Request("GET",url))


app = create_app(provider=BrowserProvider(),weather=Weather(offline_weather))


if __name__ == "__main__":
    import argparse
    import asyncio
    import uvicorn

    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port",required=True,type=int)
    port=parser.parse_args().port
    # Python 3.8 Windows Proactor 在刻意中止请求时可能报告已关闭连接的回调异常。
    if os.name=="nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    uvicorn.run(app,host="127.0.0.1",port=port)
