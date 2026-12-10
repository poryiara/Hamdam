"""Tool calling: web search, page reading, memory writes, reminders."""
from __future__ import annotations

import html as html_lib
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import httpx

from ..config import Settings
from ..db import Database
from ..utils import now_str, parse_when, tzinfo

log = logging.getLogger(__name__)

UA = "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122 Mobile Safari/537.36"


@dataclass(slots=True)
class ToolContext:
    db: Database
    cfg: Settings
    chat_id: int
    kind: str = "saved"


class Toolbox:
    def __init__(self, ctx: ToolContext) -> None:
        self.ctx = ctx

    # ----------------------------------------------------------------- schemas
    def schemas(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = [
            _fn("current_time", "زمان و تاریخ دقیق فعلی را برمی‌گرداند.", {}),
            _fn(
                "set_reminder",
                "یادآور برای اطلاع‌دادن در آینده می‌سازد (مثل 'in 20m' یا 'ساعت 18:30'). "
                "برای شمارش معکوس زنده استفاده نکن؛ شمارش معکوس دستور /countdown است و "
                "این ابزار پیام آینده می‌فرستد، نه شمارش ثانیه‌به‌ثانیه.",
                {
                    "text": {"type": "string", "description": "متن یادآور"},
                    "when": {"type": "string", "description": "زمان یادآوری"},
                },
                ["text", "when"],
            ),
        ]
        if self.ctx.cfg.search:
            tools.append(
                _fn(
                    "web_search",
                    "جست‌وجوی وب برای اطلاعات تازه، اخبار، قیمت‌ها و واقعیت‌های قابل بررسی.",
                    {
                        "query": {"type": "string", "description": "عبارت جست‌وجو"},
                        "max_results": {
                            "type": "integer",
                            "description": "تعداد نتایج (۱ تا ۶)",
                            "minimum": 1,
                            "maximum": 6,
                        },
                    },
                    ["query"],
                )
            )
            tools.append(
                _fn(
                    "fetch_url",
                    "محتوای یک صفحه وب را به متن ساده تبدیل می‌کند.",
                    {"url": {"type": "string", "description": "آدرس http یا https"}},
                    ["url"],
                )
            )
        if self.ctx.cfg.allow_memory_tools:
            tools.append(
                _fn(
                    "remember",
                    "یک حقیقت پایدار درباره صاحب حساب یا این گفتگو را در حافظه دائمی ذخیره می‌کند.",
                    {
                        "fact": {"type": "string", "description": "جمله کوتاه و دقیق"},
                        "scope": {
                            "type": "string",
                            "enum": ["owner", "this_chat"],
                            "description": "owner = درباره صاحب حساب، this_chat = درباره این گفتگو",
                        },
                    },
                    ["fact"],
                )
            )
            tools.append(
                _fn(
                    "search_memory",
                    "در حافظه‌های ذخیره‌شده جست‌وجو می‌کند.",
                    {"query": {"type": "string", "description": "کلیدواژه"}},
                    ["query"],
                )
            )
        return tools

    # ---------------------------------------------------------------- dispatch
    async def execute(self, name: str, args: dict[str, Any]) -> str:
        handlers = {
            "current_time": self._current_time,
            "set_reminder": self._set_reminder,
            "web_search": self._web_search,
            "fetch_url": self._fetch_url,
            "remember": self._remember,
            "search_memory": self._search_memory,
        }
        handler = handlers.get(name)
        if not handler:
            return f"ابزار ناشناخته: {name}"
        try:
            return await handler(args)
        except Exception as exc:  # noqa: BLE001
            log.warning("tool %s failed: %s", name, exc)
            return f"خطا در اجرای {name}: {exc}"

    async def _current_time(self, _: dict[str, Any]) -> str:
        return now_str(self.ctx.cfg.timezone)

    async def _set_reminder(self, args: dict[str, Any]) -> str:
        text = str(args.get("text") or "").strip()
        when = str(args.get("when") or "").strip()
        if "شمارش معکوس" in text or "countdown" in text.lower():
            return (
                "این شمارش معکوس است، نه یادآور. برای شمارش زنده از دستور "
                "`/countdown 30s` استفاده کن؛ یادآور فقط پیام آینده می‌فرستد."
            )
        due = parse_when(when, tz_name=self.ctx.cfg.timezone)
        if not text:
            return "متن یادآور خالی است."
        if not due:
            return "زمان را نفهمیدم. مثال: 'in 30m' یا 'ساعت 18:30'."
        await self.ctx.db.add_reminder(self.ctx.chat_id, text, due)
        local = datetime.fromtimestamp(due, tzinfo(self.ctx.cfg.timezone))
        return f"یادآور ثبت شد برای {local:%Y-%m-%d %H:%M} — {text}"

    # -------------------------------------------------------------------- web
    async def _web_search(self, args: dict[str, Any]) -> str:
        query = str(args.get("query") or "").strip()
        if not query:
            return "عبارت جست‌وجو خالی است."
        limit = max(1, min(6, int(args.get("max_results") or 4)))
        if self.ctx.cfg.tavily_api_key:
            result = await self._tavily(query, limit)
            if result:
                return result
        return await self._duckduckgo(query, limit)

    async def _tavily(self, query: str, limit: int) -> str:
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                resp = await client.post(
                    "https://api.tavily.com/search",
                    json={
                        "api_key": self.ctx.cfg.tavily_api_key,
                        "query": query,
                        "max_results": limit,
                        "include_answer": True,
                        "search_depth": "basic",
                    },
                )
                resp.raise_for_status()
                data = resp.json()
            lines: list[str] = []
            if data.get("answer"):
                lines.append(f"پاسخ کوتاه: {data['answer']}")
            for item in (data.get("results") or [])[:limit]:
                lines.append(
                    f"- {item.get('title', '')}: {str(item.get('content', ''))[:400]} ({item.get('url', '')})"
                )
            return "\n".join(lines) or "نتیجه‌ای پیدا نشد."
        except Exception as exc:  # noqa: BLE001
            log.warning("tavily failed: %s", exc)
            return ""

    async def _duckduckgo(self, query: str, limit: int) -> str:
        try:
            async with httpx.AsyncClient(
                timeout=12, follow_redirects=True, headers={"User-Agent": UA}
            ) as client:
                resp = await client.get("https://html.duckduckgo.com/html/", params={"q": query})
                resp.raise_for_status()
                page = resp.text
        except Exception as exc:  # noqa: BLE001
            return f"جست‌وجو در دسترس نیست: {exc}"
        blocks = re.findall(
            r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>.*?'
            r'class="result__snippet"[^>]*>(.*?)</a>',
            page,
            re.S,
        )
        if not blocks:
            return "نتیجه‌ای پیدا نشد."
        lines = []
        for href, title, snippet in blocks[:limit]:
            lines.append(
                f"- {_clean(title)}: {_clean(snippet)[:350]} ({_decode_ddg(href)})"
            )
        return "\n".join(lines)

    async def _fetch_url(self, args: dict[str, Any]) -> str:
        url = str(args.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            return "فقط آدرس http یا https پذیرفته می‌شود."
        try:
            async with httpx.AsyncClient(
                timeout=20, follow_redirects=True, headers={"User-Agent": UA}
            ) as client:
                resp = await client.get(url)
                resp.raise_for_status()
                content_type = resp.headers.get("content-type", "")
                if "html" not in content_type and "text" not in content_type:
                    return f"نوع محتوا پشتیبانی نمی‌شود: {content_type}"
                text = _html_to_text(resp.text)
        except Exception as exc:  # noqa: BLE001
            return f"خواندن صفحه ناموفق بود: {exc}"
        return text[:5000] or "صفحه خالی بود."

    # ----------------------------------------------------------------- memory
    async def _remember(self, args: dict[str, Any]) -> str:
        fact = str(args.get("fact") or "").strip()
        scope = str(args.get("scope") or "owner")
        chat_id = None if scope == "owner" else self.ctx.chat_id
        if await self.ctx.db.add_memory(fact, chat_id, "tool"):
            return "ذخیره شد."
        return "قبلاً همین را می‌دانستم."

    async def _search_memory(self, args: dict[str, Any]) -> str:
        query = str(args.get("query") or "").strip()
        found = await self.ctx.db.search_memories(query, self.ctx.chat_id, limit=6)
        if not found:
            return "چیزی در حافظه پیدا نشد."
        return "\n".join(f"- {item}" for item in found)


def _fn(
    name: str, description: str, properties: dict[str, Any], required: list[str] | None = None
) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required or [],
            },
        },
    }


def _clean(raw: str) -> str:
    return " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", raw or "")).split())


def _decode_ddg(href: str) -> str:
    if href.startswith("//"):
        href = "https:" + href
    parsed = urlparse(href)
    if "duckduckgo.com" in parsed.netloc and "uddg" in parsed.query:
        return unquote(parse_qs(parsed.query)["uddg"][0])
    return href


def _html_to_text(raw: str) -> str:
    text = re.sub(r"(?is)<(script|style|noscript|svg|head)[^>]*>.*?</\1>", " ", raw or "")
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(p|div|li|h[1-6]|tr)>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html_lib.unescape(text)
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()
