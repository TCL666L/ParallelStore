import json
import os
import re
from pathlib import Path

import httpx
from dotenv import dotenv_values
from pydantic import ValidationError

from .evidence import verify
from .experience_context import verify_context
from .product_identity import binding
from .models import ModelReply
from .prompts import INTERVIEW_PROMPT, REPLY_SCHEMA


class ModelError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


class DeepSeek:
    def __init__(self, directory: Path, response_observer=None):
        self.response_observer = response_observer
        local = dotenv_values(directory / ".env", interpolate=False, encoding="utf-8-sig")

        def get(name, default=""):
            return (os.environ.get(name) or local.get(name) or default).strip()

        self.key = get("DEEPSEEK_API_KEY")
        self.base = get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
        self.model = get("DEEPSEEK_MODEL", "deepseek-flash")
        self.trust_env = get("DEEPSEEK_TRUST_ENV", "true").lower() not in {"false", "0", "no"}

    @property
    def configured(self):
        return bool(self.key)

    def complete(self, messages):
        if not self.configured:
            raise ModelError("DeepSeek 尚未配置。请联系演示环境维护者，或改用手工录入。", 503)
        try:
            response = httpx.post(
                self.base + "/chat/completions",
                headers={"Authorization": "Bearer " + self.key},
                json={
                    "model": self.model, "messages": messages, "max_tokens": 2200,
                    "response_format": {"type": "json_object"}, "thinking": {"type": "disabled"},
                },
                timeout=httpx.Timeout(28.0, connect=8.0), trust_env=self.trust_env,
            )
            response.raise_for_status()
        except httpx.TimeoutException:
            raise ModelError("DeepSeek 调用超时。对话已保留，可重试或改用手工整理。", 504) from None
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            raise ModelError(f"DeepSeek 返回 HTTP {status}。请检查模型配置、额度或稍后重试。") from None
        except (httpx.RequestError, httpx.InvalidURL, ValueError):
            raise ModelError("无法连接 DeepSeek，请检查服务地址和网络。") from None
        try:
            choice = response.json()["choices"][0]
            content = choice["message"]["content"]
            finish_reason = choice.get("finish_reason")
            if self.response_observer is not None:
                self.response_observer(content if isinstance(content, str) else None, finish_reason)
            return content if finish_reason == "stop" and isinstance(content, str) else ""
        except (ValueError, TypeError, KeyError, IndexError):
            return ""


def run_interview(provider, transcript, remaining, known_store=None):
    # 每次发送完整访谈，包括已问过的问题，避免下一轮丢失语境。
    turns = [{"turn": index, **message} for index, message in enumerate(transcript, 1)]
    context = {"remaining_questions": remaining, "transcript": turns}
    if known_store:
        context["known_store"] = known_store
    base = [
        {"role": "system", "content": INTERVIEW_PROMPT + "\nJSON Schema:\n" + REPLY_SCHEMA},
        {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
    ]
    feedback = ""
    for _ in range(2):
        messages = base if not feedback else base + [{"role": "user", "content": "上一结果未通过校验，请重新返回完整 JSON：" + feedback}]
        content = provider.complete(messages)
        try:
            reply = ModelReply.model_validate_json(content)
            if remaining == 0 and reply.action == "ask":
                feedback = "已结束访谈或追问额度为零，请提取草稿，未知项填 null。"
                continue
            if reply.action == "ask":
                if len(re.findall(r"[？?]", reply.question)) > 2:
                    feedback = "每轮最多问两个相关问题，优先询问影响适用性和历史核验的条件。"
                    continue
                return reply, []
            card = reply.experience
            auxiliary = {key: refs for key, refs in card.evidence.items()
                         if key in ("execution_status", "strategy_type")}
            sources = {index: turn["text"] for index, turn in enumerate(transcript, 1)
                       if turn["role"] == "manager" or turn.get("manager_supplement")}
            bad_auxiliary = [key for key, refs in auxiliary.items()
                             if getattr(card, key) is None or any(ref.quote not in sources.get(ref.turn, "") for ref in refs)]
            if auxiliary:
                # 模型可补充状态和分类的引文。本地卡片继续沿用原有可编辑依据字段。
                card = card.model_copy(update={"evidence": {key: refs for key, refs in card.evidence.items()
                                                           if key not in auxiliary}})
                reply = reply.model_copy(update={"experience": card})
            issues = verify(card, transcript, require_grounding=True)
            if bad_auxiliary:
                issues.append("策略执行状态或类型的补充引文无对应店长原文，请由店长核对状态与类型。")
            issues.extend(verify_context(reply.experience.business_context, transcript, True))
            issues.extend(binding(reply.experience)[1])
            return reply, issues
        except ValidationError as error:
            feedback = "；".join(
                ".".join(map(str, entry["loc"])) + " " + entry["type"]
                for entry in error.errors(include_input=False, include_context=False)[:8]
            )
    raise ModelError("模型输出为空或结构校验失败，已自动重试一次。可重试模型或手工整理本次对话。")
