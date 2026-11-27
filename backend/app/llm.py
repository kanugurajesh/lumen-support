"""LLM access behind a tiny streaming interface so the agent loop can be tested with a scripted fake."""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Protocol

import openai
from openai import AsyncOpenAI

from .config import Settings

log = logging.getLogger(__name__)


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # raw JSON string as produced by the model


@dataclass
class StreamEvent:
    kind: str                      # "text" | "done"
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str | None = None


class LLMError(Exception):
    """The model endpoint failed in a way the user should hear about (outage, timeout, bad config)."""


class ChatModel(Protocol):
    name: str

    def stream_chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None) -> AsyncIterator[StreamEvent]: ...

    async def complete(self, messages: list[dict[str, Any]], max_tokens: int = 300) -> str: ...


class OpenAICompatibleModel:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.name = settings.llm_model
        self.client = AsyncOpenAI(base_url=settings.llm_base_url, api_key=settings.llm_api_key,
                                  timeout=settings.llm_timeout_s, max_retries=0)

    async def stream_chat(self, messages, tools):
        attempts = self.settings.llm_max_retries + 1
        for attempt in range(attempts):
            emitted = False
            try:
                kwargs: dict[str, Any] = dict(model=self.name, messages=messages, stream=True,
                                              temperature=self.settings.llm_temperature)
                if tools:
                    kwargs["tools"] = tools
                stream = await self.client.chat.completions.create(**kwargs)
                calls: dict[int, dict[str, str]] = {}
                finish = None
                async for chunk in stream:
                    if not chunk.choices:
                        continue
                    choice = chunk.choices[0]
                    delta = choice.delta
                    if delta and delta.content:
                        emitted = True
                        yield StreamEvent(kind="text", text=delta.content)
                    if delta and delta.tool_calls:
                        for tc in delta.tool_calls:
                            slot = calls.setdefault(tc.index or 0, {"id": "", "name": "", "arguments": ""})
                            if tc.id:
                                slot["id"] = tc.id
                            if tc.function and tc.function.name:
                                slot["name"] += tc.function.name
                            if tc.function and tc.function.arguments:
                                slot["arguments"] += tc.function.arguments
                    if choice.finish_reason:
                        finish = choice.finish_reason
                tool_calls = [ToolCall(id=c["id"] or f"call_{i}", name=c["name"], arguments=c["arguments"] or "{}")
                              for i, c in sorted(calls.items()) if c["name"]]
                yield StreamEvent(kind="done", tool_calls=tool_calls, finish_reason=finish)
                return
            except (openai.APIConnectionError, openai.APITimeoutError, openai.InternalServerError, openai.RateLimitError) as e:
                log.warning("LLM call failed (attempt %s/%s): %s", attempt + 1, attempts, e)
                if emitted or attempt == attempts - 1:
                    raise LLMError(_friendly(e)) from e
                await asyncio.sleep(0.8 * (attempt + 1))
            except openai.APIStatusError as e:  # 4xx: config problem (bad model name, auth) — no retry
                raise LLMError(_friendly(e)) from e

    async def complete(self, messages, max_tokens=300):
        try:
            r = await self.client.chat.completions.create(model=self.name, messages=messages, max_tokens=max_tokens,
                                                          temperature=0.1)
            return (r.choices[0].message.content or "").strip()
        except openai.OpenAIError as e:
            raise LLMError(_friendly(e)) from e


def _friendly(e: Exception) -> str:
    if isinstance(e, openai.APITimeoutError):
        return "The language model timed out."
    if isinstance(e, openai.APIConnectionError):
        return "The language model service is unreachable."
    if isinstance(e, openai.APIStatusError):
        return f"The language model returned an error ({e.status_code})."
    return "The language model failed."


def parse_tool_arguments(raw: str) -> dict[str, Any]:
    """Models sometimes wrap JSON in code fences or emit trailing junk; be lenient but never eval."""
    raw = (raw or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw[raw.find("{"):] if "{" in raw else raw
    if not raw:
        return {}
    try:
        val = json.loads(raw)
    except json.JSONDecodeError:
        start, end = raw.find("{"), raw.rfind("}")
        if start == -1 or end <= start:
            raise
        val = json.loads(raw[start:end + 1])
    if not isinstance(val, dict):
        raise ValueError("tool arguments must be a JSON object")
    return val
