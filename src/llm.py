"""LLM 客户端（OpenAI 兼容）。失败向上抛，由调用方降级，不静默返回空串。"""
import json
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List

import requests

from . import settings


class LLMError(RuntimeError):
    pass


@dataclass
class LLMResult:
    text: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0
    raw: Dict[str, Any] = field(default_factory=dict)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


def chat(
    messages: List[Dict[str, str]],
    model: str,
    json_mode: bool = False,
    temperature: float = 0.0,
    max_tokens: int = 800,
) -> LLMResult:
    if not settings.LLM_ENABLED:
        raise LLMError("未配置 LLM_API_KEY")

    payload = {"model": model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    started = time.time()
    try:
        resp = requests.post(
            settings.LLM_BASE_URL + "/chat/completions",
            headers={"Authorization": "Bearer " + settings.LLM_API_KEY, "Content-Type": "application/json"},
            json=payload,
            timeout=settings.LLM_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise LLMError("LLM 请求失败: %s" % exc)

    if resp.status_code >= 400:
        raise LLMError("LLM 返回 %s: %s" % (resp.status_code, resp.text[:200]))

    body = resp.json()
    try:
        text = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError):
        raise LLMError("LLM 响应结构异常")

    usage = body.get("usage") or {}
    return LLMResult(
        text=text,
        model=body.get("model", model),
        prompt_tokens=int(usage.get("prompt_tokens") or 0),
        completion_tokens=int(usage.get("completion_tokens") or 0),
        latency_ms=int((time.time() - started) * 1000),
        raw=body,
    )


def parse_json(result: LLMResult) -> Dict[str, Any]:
    text = result.text.strip()
    if text.startswith("```"):
        text = text.split("```", 2)[1]
        if text.startswith("json"):
            text = text[4:]
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise LLMError("模型未返回 JSON 对象")
    return json.loads(text[start : end + 1])
