"""One request per message: the right model for the job.

No battle, no judge, no duplicated call. A free heuristic picks between the
two configured providers; the other provider is contacted only when the chosen
one fails before it streamed anything. Total cost of a normal reply: 1 request.
"""
from __future__ import annotations

import asyncio
import logging
import time
import re
from typing import Any, Awaitable, Callable

from ..config import Settings
from .llm import LLM, LLMError, LLMResult, TokenCallback, flatten_tool_history

log = logging.getLogger(__name__)

FAST = "fast"
DEEP = "deep"

# words that suggest the answer needs real reasoning, not a quick line
_DEEP_KEYWORDS = (
    "تحلیل",
    "مقایسه",
    "بررسی کن",
    "توضیح بده",
    "چرا",
    "چطور کار",
    "بنویس",
    "مقاله",
    "کد",
    "برنامه",
    "باگ",
    "دیباگ",
    "ترجمه",
    "خلاصه",
    "قدم به قدم",
    "طراحی",
    "معماری",
    "نقشه",
    "استدلال",
    "محاسبه",
    "ریفکتور",
    "debug",
    "refactor",
    "explain",
    "analyze",
    "translate",
    "summarize",
)
_CODE_BLOCK = re.compile(r"```")


def _last_user_text(messages: list[dict[str, Any]]) -> str:
    for message in reversed(messages):
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = [
                str(part.get("text", ""))
                for part in content
                if isinstance(part, dict) and part.get("type") == "text"
            ]
            return "\n".join(parts)
    return ""


def choose_route(messages: list[dict[str, Any]]) -> tuple[str, str]:
    """Return (route, reason). Pure, instant, zero tokens."""
    text = _last_user_text(messages)
    if len(text) > 400:
        return DEEP, "پیام بلند"
    if _CODE_BLOCK.search(text) or text.count("\n") >= 8:
        return DEEP, "کد یا متن چندخطی"
    lowered = text.lower()
    for keyword in _DEEP_KEYWORDS:
        if keyword in lowered:
            return DEEP, f"کلیدواژه: {keyword}"
    return FAST, "گفتگوی روزمره"


class RouterLLM:
    """Drop-in LLM facade that sends each message to one provider only."""

    def __init__(self, cfg: Settings, primary: LLM, secondary: LLM | None = None) -> None:
        self.cfg = cfg
        self.primary = primary
        self.secondary = secondary
        self._last_route: tuple[str, str] = ("", "")
        self.forced: str = ""  # "", "primary" or "second"
        self._cooldown: dict[int, float] = {}
        self._last_model: str = ""
        self.last_failover: dict[str, Any] = {}
        self._failover_notified: float = 0.0
        self.failovers: int = 0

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

    @property
    def enabled(self) -> bool:
        return bool(self.secondary is not None and self.cfg.smart_route)

    @property
    def last_route(self) -> tuple[str, str]:
        return self._last_route

    @property
    def last_model_used(self) -> str:
        return self._last_model or self.forced_label or ""

    def cooldown_left(self, provider: str) -> int:
        target = self.secondary if provider == "second" else self.primary
        if target is None:
            return 0
        return max(0, int(self._cooldown.get(id(target), 0.0) - time.time()))

    def quota_report(self) -> str:
        """Real numbers from the providers' response headers, never guesses."""
        lines: list[str] = []
        for label, provider in (("گراک", self.primary), ("جمینای", self.secondary)):
            if provider is None:
                continue
            limits = getattr(provider, "last_limits", {}) or {}
            model = getattr(provider, "last_model", "") or provider.model
            if limits:
                requests = limits.get("remaining_requests")
                tokens = limits.get("remaining_tokens")
                reset = limits.get("reset_tokens") or limits.get("reset_requests") or "—"
                parts = []
                if tokens not in (None, ""):
                    parts.append(f"{tokens} توکن")
                if requests not in (None, ""):
                    parts.append(f"{requests} درخواست")
                body = " و ".join(parts) if parts else "عدد نامشخص"
                lines.append(f"- **{label}** ({model}): {body} باقی مانده؛ ریست تا {reset}.")
            else:
                lines.append(f"- **{label}** ({model}): سرور برای آخرین درخواست عدد سهمیه نفرستاد.")
            left = self.cooldown_left("second" if label == "جمینای" else "primary")
            if left:
                lines.append(f"  - الان حدود {left} ثانیه در محدودیت است.")
        return "\n".join(lines) or "سهمیه‌ای برای گزارش پیدا نکردم."

    def health_report(self) -> str:
        """Quota health from real counters: 429s, dead models, live cooldowns."""
        lines: list[str] = []
        for label, provider, which in (
            ("گراک", self.primary, "primary"),
            ("جمینای", self.secondary, "second"),
        ):
            if provider is None:
                continue
            health = getattr(provider, "quota_health", None)
            data = health() if callable(health) else {}
            counts = data.get("rate_limits") or {}
            total = sum(int(n) for n in counts.values())
            if total:
                lines.append(f"- **{label}**: {total} بار ۴۲۹ از زمان روشن شدن.")
            else:
                lines.append(f"- **{label}**: هنوز ۴۲۹ نداشته.")
            for model, count in sorted(counts.items(), key=lambda row: -row[1]):
                if count:
                    lines.append(f"  - `{model}`: {count} بار")
            for model, when in (data.get("exhausted") or {}).items():
                minutes = max(0, int((time.time() - float(when)) / 60))
                lines.append(f"  - سقف تمام‌شده: `{model}` ({minutes} دقیقه پیش)")
            left = self.cooldown_left(which)
            if left:
                lines.append(f"  - الان {left} ثانیه در محدودیت است.")
        if self.failovers:
            lines.append(f"- **جابه‌جایی خودکار:** {self.failovers} بار")
        return "\n".join(lines) or "شمارنده‌ای برای گزارش نیست."

    def pop_failover_notice(self) -> str:
        """One message per failover, so a quota problem is never silent."""
        event = self.last_failover or {}
        when = float(event.get("at") or 0.0)
        if not when or when <= self._failover_notified:
            return ""
        self._failover_notified = when
        source = event.get("from", "مدل اول")
        target = event.get("to", "مدل دوم")
        reason = (
            "به سقف مصرف خورد"
            if "429" in str(event.get("error", ""))
            else "جواب نداد"
        )
        return (
            f"⚠️ **{source}** {reason}. "
            f"الان موقتاً با **{target}** جواب می‌دهم."
        )

    def set_model(self, model: str) -> None:
        self.primary.set_model(model)

    def set_forced(self, provider: str) -> None:
        """Pin every reply to one provider until the owner says otherwise."""
        self.forced = provider if provider in {"primary", "second"} else ""

    @property
    def forced_label(self) -> str:
        if self.forced == "primary":
            return self.primary.model
        if self.forced == "second" and self.secondary is not None:
            return self.secondary.model
        return ""

    async def resolve_model(self) -> str:
        return await self.primary.resolve_model()

    async def resolve_vision_model(self) -> str:
        if self.secondary is not None:
            try:
                return await self.secondary.resolve_vision_model()
            except Exception as exc:  # noqa: BLE001 - fall back to primary
                log.warning("secondary vision model unavailable: %s", exc)
        return await self.primary.resolve_vision_model()

    async def list_models(self, refresh: bool = False) -> list[dict[str, Any]]:
        return await self.primary.list_models(refresh)

    async def complete(self, messages: list[dict[str, Any]], **kwargs: Any) -> str:
        return await self.primary.complete(messages, **kwargs)

    async def close(self) -> None:
        await self.primary.close()
        if self.secondary is not None:
            await self.secondary.close()

    async def transcribe(self, path: Any) -> str:
        return await self.primary.transcribe(path)

    async def vision(
        self,
        prompt: str,
        image_b64: str,
        mime: str,
        *,
        model: str | None = None,
        max_tokens: int | None = None,
    ) -> LLMResult:
        # Groq offers no vision chat model; images belong to the second provider.
        if self.secondary is not None:
            try:
                return await self.secondary.vision(
                    prompt, image_b64, mime, model=model, max_tokens=max_tokens
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("secondary vision failed (%s); trying primary", exc)
        return await self.primary.vision(
            prompt, image_b64, mime, model=model, max_tokens=max_tokens
        )

    # ------------------------------------------------------------------- chat
    def _cooling(self, provider: Any) -> bool:
        return self._cooldown.get(id(provider), 0.0) > time.time()

    def _cool(self, provider: Any, seconds: float = 120.0) -> None:
        self._cooldown[id(provider)] = time.time() + seconds

    async def _ask(self, provider: Any, messages: list[dict[str, Any]], **options: Any) -> Any:
        if self._cooling(provider):
            raise LLMError("provider cooling down after a rate limit")
        try:
            result = await provider.chat(messages, **options)
            self._last_model = getattr(result, "model", "") or self._last_model
            return result
        except Exception as exc:  # noqa: BLE001
            if "429" in str(exc):
                wait = 120.0
                match = re.search(r"try again in ([0-9.]+)s", str(exc))
                if match:
                    wait = min(180.0, max(30.0, float(match.group(1)) * 3))
                self._cool(provider, wait)
                log.warning("cooling %s for %.0fs", provider.model, wait)
            raise

    async def _last_resort(
        self, first: Any, messages: list[dict[str, Any]], error: Exception, **options: Any
    ) -> Any:
        """Every provider refused; wait out the window and try once more."""
        text = str(error)
        if "429" not in text:
            raise error
        wait = 8.0
        match = re.search(r"try again in ([0-9.]+)s", text)
        if match:
            wait = min(20.0, max(6.0, float(match.group(1)) + 1.0))
        log.warning("all providers limited; waiting %.0fs for one last try", wait)
        await asyncio.sleep(wait)
        if options.get("on_token") is not None:
            # streaming already failed once; do not re-stream into a dead message
            options = {k: v for k, v in options.items() if k != "on_token"}
        return await first.chat(messages, **options)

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
        smart: bool = False,
    ) -> LLMResult:
        options: dict[str, Any] = {
            "tools": tools,
            "tool_executor": tool_executor,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "max_tool_rounds": max_tool_rounds,
        }
        if model is not None:
            return await self.primary.chat(
                messages, model=model, on_token=on_token, **options
            )

        secondary_ready = self.secondary is not None
        primary_ready = not self._cooling(self.primary)
        second_ready = secondary_ready and not self._cooling(self.secondary)

        if self.forced in {"primary", "second"} and secondary_ready:
            first = self.primary if self.forced == "primary" else self.secondary
            backup = self.secondary if self.forced == "primary" else self.primary
            self._last_route = ("forced", "به انتخاب صاحب حساب")
            log.info("forced provider: %s", self.forced)
            try:
                return await self._ask(first, messages, on_token=on_token, **options)
            except Exception as exc:  # noqa: BLE001 - keep the bot alive
                source = "گراک" if self.forced == "primary" else "جمینای"
                target = "جمینای" if self.forced == "primary" else "گراک"
                self.last_failover = {
                    "from": source,
                    "to": target,
                    "error": str(exc)[:160],
                    "at": time.time(),
                }
                log.warning("forced provider failed (%s); using backup", exc)
                self.failovers += 1
                try:
                    return await self._ask(
                        backup, flatten_tool_history(messages), on_token=on_token, **options
                    )
                except Exception as again:  # noqa: BLE001
                    return await self._last_resort(
                        first, flatten_tool_history(messages), again,
                        on_token=on_token, **options,
                    )

        route = "fast"
        reason = "گفتگوی روزمره"
        if smart and self.enabled:
            route, reason = choose_route(messages)
        self._last_route = (route, reason)

        first, backup = (
            (self.secondary, self.primary) if route == DEEP else (self.primary, self.secondary)
        )
        if first is self.primary and not primary_ready and second_ready:
            first, backup = self.secondary, self.primary
        elif first is self.secondary and not second_ready and primary_ready:
            first, backup = self.primary, self.secondary
        label = "second" if first is self.secondary else "primary"
        if smart and self.enabled:
            log.info("route: %s (%s) -> %s", route, reason, label)

        streamed = 0

        async def counting(token: str) -> None:
            nonlocal streamed
            streamed += 1
            if on_token is not None:
                await on_token(token)

        try:
            result = await self._ask(
                first,
                messages,
                on_token=counting if on_token is not None else None,
                **options,
            )
        except Exception as exc:  # noqa: BLE001 - failover is the whole point
            if streamed:
                raise
            if backup is None or (on_token is not None and self._cooling(backup)):
                raise
            log.warning("route %s failed (%s); retrying with backup", label, exc)
            self.failovers += 1
            try:
                return await self._ask(
                    backup, flatten_tool_history(messages), on_token=on_token, **options
                )
            except Exception as again:  # noqa: BLE001
                return await self._last_resort(
                    first, flatten_tool_history(messages), again,
                    on_token=on_token, **options,
                )

        if not result.text.strip() and backup is not None and not streamed:
            log.warning("route %s returned empty (%s); retrying with backup", label, result.error)
            return await self._ask(
                backup, flatten_tool_history(messages), on_token=on_token, **options
            )
        return result
