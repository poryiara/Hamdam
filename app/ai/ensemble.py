"""Two models answer, a judge picks the best one.

Only used for the owner's private chat: it costs ~3x the tokens of a single
call, and duplicated tool side effects would be a bug, so the second model
gets a read-only toolset.
"""
from __future__ import annotations

import asyncio
import logging
import random
from typing import Any, Awaitable, Callable

from ..config import Settings
from ..utils import extract_json
from .llm import LLM, LLMError, LLMResult, TokenCallback

log = logging.getLogger(__name__)

READ_ONLY_TOOLS = {"web_search", "fetch_url", "current_time", "search_memory"}

JUDGE_SYSTEM = """تو یک داور بی‌طرفِ کیفیت هستی. پیام کاربر و دو پاسخ از دو مدل مختلف را می‌خوانی.
معیارها به ترتیب: درستی و دقت، مفید بودن، پاسخ دادن به خودِ سؤال، لحن طبیعی، فارسی روان.
اگر یکی از دو پاسخ بهتر است همان را انتخاب کن. اگر ترکیب دقتِ یکی با لحن یا جزئیات دیگری
واقعاً بهتر می‌شود، یک پاسخ نهاییِ واحد بنویس.
خروجی فقط JSON معتبر، بدون هیچ متن اضافه:
{"choice": "A" یا "B" یا "merge", "reason": "یک جمله", "answer": "فقط اگر merge بود"}
"""


class EnsembleLLM:
    """Drop-in replacement for LLM that can ask two models and judge them."""

    def __init__(self, cfg: Settings, primary: LLM, secondary: LLM | None = None) -> None:
        self.cfg = cfg
        self.primary = primary
        self.secondary = secondary

    # ------------------------------------------------------------- delegation
    @property
    def model(self) -> str:
        return self.primary.model

    @property
    def _resolved(self) -> str:
        return getattr(self.primary, "_resolved", self.primary.model)

    @property
    def is_openrouter(self) -> bool:
        return self.primary.is_openrouter

    def set_model(self, model: str) -> None:
        self.primary.set_model(model)

    async def resolve_model(self) -> str:
        return await self.primary.resolve_model()

    async def resolve_vision_model(self) -> str:
        return await self.primary.resolve_vision_model()

    async def list_models(self, refresh: bool = False) -> list[dict[str, Any]]:
        return await self.primary.list_models(refresh)

    async def vision(self, *args: Any, **kwargs: Any) -> LLMResult:
        return await self.primary.vision(*args, **kwargs)

    async def transcribe(self, path: Any) -> str:
        return await self.primary.transcribe(path)

    async def complete(self, messages: list[dict[str, Any]], **kwargs: Any) -> str:
        return await self.primary.complete(messages, **kwargs)

    async def close(self) -> None:
        await self.primary.close()
        if self.secondary is not None:
            await self.secondary.close()

    @property
    def enabled(self) -> bool:
        return bool(self.secondary is not None and self.cfg.best_answer)

    # ------------------------------------------------------------------- chat
    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_executor: Callable[[str, dict[str, Any]], Awaitable[str]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        on_token: TokenCallback | None = None,
        max_tool_rounds: int = 3,
        ensemble: bool = False,
    ) -> LLMResult:
        if not ensemble or not self.enabled or model is not None:
            return await self.primary.chat(
                messages,
                model=model,
                tools=tools,
                tool_executor=tool_executor,
                temperature=temperature,
                max_tokens=max_tokens,
                on_token=on_token,
                max_tool_rounds=max_tool_rounds,
            )
        return await self._best(
            messages,
            tools=tools,
            tool_executor=tool_executor,
            temperature=temperature,
            max_tokens=max_tokens,
            max_tool_rounds=max_tool_rounds,
        )

    # ------------------------------------------------------------- best of two
    async def _best(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None,
        tool_executor: Callable[[str, dict[str, Any]], Awaitable[str]] | None,
        temperature: float | None,
        max_tokens: int | None,
        max_tool_rounds: int,
    ) -> LLMResult:
        assert self.secondary is not None
        read_tools = [
            tool
            for tool in (tools or [])
            if str(tool.get("function", {}).get("name")) in READ_ONLY_TOOLS
        ]

        async def secondary_executor(name: str, args: dict[str, Any]) -> str:
            if name not in READ_ONLY_TOOLS:
                return "در حالت مقایسه، این ابزار در دسترس نیست؛ فقط از حافظه و وب استفاده کن."
            if tool_executor is None:
                return "ابزاری در دسترس نیست."
            return await tool_executor(name, args)

        primary_task = self.primary.chat(
            messages,
            tools=tools,
            tool_executor=tool_executor,
            temperature=temperature,
            max_tokens=max_tokens,
            max_tool_rounds=max_tool_rounds,
        )
        secondary_task = self.secondary.chat(
            messages,
            tools=read_tools or None,
            tool_executor=secondary_executor if read_tools else None,
            temperature=temperature,
            max_tokens=max_tokens,
            max_tool_rounds=max_tool_rounds,
        )
        first, second = await asyncio.gather(primary_task, secondary_task, return_exceptions=True)

        a = first if isinstance(first, LLMResult) and first.text.strip() else None
        b = second if isinstance(second, LLMResult) and second.text.strip() else None
        if a is None and b is None:
            error = first if isinstance(first, BaseException) else None
            raise LLMError(f"both providers failed: {error or 'empty answers'}")
        if a is not None and b is not None and a.text.strip() == b.text.strip():
            return a
        if b is None:
            log.info("ensemble: secondary failed, using primary (%s)", second)
            return a  # type: ignore[return-value]
        if a is None:
            log.info("ensemble: primary failed, using secondary (%s)", first)
            return b

        chosen = await self._judge(messages, a, b)
        return chosen

    async def _judge(self, messages: list[dict[str, Any]], a: LLMResult, b: LLMResult) -> LLMResult:
        user_message = ""
        for message in reversed(messages):
            if message.get("role") == "user":
                content = message.get("content")
                user_message = content if isinstance(content, str) else ""
                break
        if not user_message:
            return a

        # randomise order so a model's position in the prompt cannot bias the judge
        swap = random.random() < 0.5
        left, right = (b, a) if swap else (a, b)
        prompt = (
            f"پیام کاربر:\n{user_message[:3000]}\n\n"
            f"پاسخ A:\n{left.text[:4000]}\n\n"
            f"پاسخ B:\n{right.text[:4000]}"
        )
        try:
            verdict = await self.primary.complete(
                [
                    {"role": "system", "content": JUDGE_SYSTEM},
                    {"role": "user", "content": prompt},
                ],
                temperature=0.1,
                max_tokens=1500,
            )
            data = extract_json(verdict)
        except Exception as exc:  # noqa: BLE001
            log.warning("judge failed, keeping primary answer: %s", exc)
            return a

        choice = str(data.get("choice") or "").strip().lower()
        merged = str(data.get("answer") or "").strip()
        reason = str(data.get("reason") or "")[:200]
        log.info("ensemble verdict: %s (%s)", choice or "none", reason)

        if choice == "merge" and merged:
            result = LLMResult(
                text=merged,
                model=f"{self.primary.model} + {self.secondary.model if self.secondary else ''}",
                prompt_tokens=a.prompt_tokens + b.prompt_tokens,
                completion_tokens=a.completion_tokens + b.completion_tokens,
            )
            return result
        if choice == "a":
            picked = left
        elif choice == "b":
            picked = right
        else:
            return a
        picked.prompt_tokens = a.prompt_tokens + b.prompt_tokens
        picked.completion_tokens = a.completion_tokens + b.completion_tokens
        return picked
