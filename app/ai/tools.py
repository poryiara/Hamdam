"""Tool calling: web search, page reading, memory writes, reminders."""
from __future__ import annotations

import html as html_lib
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import httpx

from ..config import Settings
from ..db import Database
from ..utils import (
    SIGNATURE_MARK,
    fmt_duration,
    now_str,
    parse_when,
    strip_signature,
    tzinfo,
)

log = logging.getLogger(__name__)

UA = "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122 Mobile Safari/537.36"


@dataclass(slots=True)
class ToolContext:
    db: Database
    cfg: Settings
    chat_id: int
    kind: str = "saved"
    sender: Any = None


async def today_report(db: Database, cfg: Settings) -> str:
    """Count today's activity straight from the database.

    No model is involved: every number here is a real row, so the bot can
    never invent how many messages or who is waiting for an answer.
    """
    now = datetime.now(tzinfo(cfg.timezone))
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    rows = await db.activity_since(start.timestamp(), limit=40)
    owner_id = int(getattr(cfg, "owner_id", 0) or 0)

    incoming = replies = owned = 0
    waiting: list[str] = []
    top: list[tuple[str, int]] = []
    for row in rows:
        chat_id = int(row.get("chat_id") or 0)
        got = int(row.get("incoming") or 0)
        said = int(row.get("owner_msgs") or 0)
        answered = int(row.get("replies") or 0)
        if owner_id and chat_id == owner_id:
            owned += got + said
            continue
        incoming += got
        replies += answered
        owned += said
        if got:
            name = str(row.get("title") or row.get("username") or chat_id).strip()
            top.append((name, got))
            if str(row.get("last_role") or "") == "user":
                waiting.append(name)

    stamp = now.strftime("%H:%M")
    if not (incoming or replies or owned):
        return f"**خلاصه‌ی امروز** — تا ساعت {stamp}\nامروز هنوز هیچ پیامی ثبت نشده."

    top.sort(key=lambda row: -row[1])
    lines = [f"**خلاصه‌ی امروز** — تا ساعت {stamp}"]
    lines.append(f"- از مخاطبین: {incoming} پیام از {len(top)} نفر")
    lines.append(f"- جواب‌های من: {replies}")
    lines.append(f"- پیام‌های خودت: {owned}")
    if waiting:
        lines.append("- منتظر جواب: " + "، ".join(waiting[:6]))
    if top:
        best = "، ".join(f"{name} ({count})" for name, count in top[:5])
        lines.append(f"- فعال‌ترین‌ها: {best}")
    reminders = await db.pending_reminders()
    if reminders:
        lines.append(f"- یادآورهای باز: {len(reminders)}")
    return "\n".join(lines)


_FA_LATIN = str.maketrans(
    {
        "ا": "a", "آ": "a", "ب": "b", "پ": "p", "ت": "t", "ث": "s", "ج": "j",
        "چ": "ch", "ح": "h", "خ": "kh", "د": "d", "ذ": "z", "ر": "r", "ز": "z",
        "ژ": "zh", "س": "s", "ش": "sh", "ص": "s", "ض": "z", "ط": "t", "ظ": "z",
        "ع": "", "غ": "gh", "ف": "f", "ق": "gh", "ک": "k", "ك": "k", "گ": "g",
        "ل": "l", "م": "m", "ن": "n", "ه": "h", "و": "v", "ی": "y", "ي": "y",
        "ء": "", "ئ": "y", "أ": "a", "إ": "e", "ؤ": "o", "ة": "h",
    }
)


def contact_key(text: str) -> str:
    """A consonant skeleton so «مامان» and «Maman♥️» land on the same person."""
    low = (text or "").lower().translate(_FA_LATIN)
    low = re.sub(r"[^a-z]", "", low)
    return re.sub(r"[aeiou]", "", low)


async def find_contact_loose(
    db: Database, name: str, limit: int = 3
) -> list[dict[str, Any]]:
    """Exact match first, then a phonetic match when the name is Persian."""
    rows = await db.find_profiles(name, limit=limit) if name else []
    if rows:
        return rows
    key = contact_key(name)
    if len(key) < 2:
        return []
    matches: list[dict[str, Any]] = []
    for row in await db.recent_profiles(80):
        if contact_key(str(row.get("title") or "")) == key or contact_key(
            str(row.get("username") or "")
        ) == key:
            matches.append(row)
    return matches[:limit]


async def send_message_now(
    db: Database, sender: Any, name: str, text: str
) -> tuple[bool, str]:
    """Send a real Telegram message to one contact, with the footer.

    Returns (ok, message). Never claims success without the send going through.
    """
    name = (name or "").strip().strip("«»\"'")
    body = strip_signature((text or "").strip()).strip()
    if not body:
        return False, "متنی برای فرستادن نبود."
    rows = await find_contact_loose(db, name)
    if not rows:
        return False, f"مخاطبی با نام «{name}» پیدا نکردم." if name else "اسم مخاطب را نگفتی."
    if len(rows) > 1:
        names = "، ".join(
            str(r.get("title") or r.get("username") or r["chat_id"]) for r in rows
        )
        return False, f"چند نفر با این نام جور درمی‌آیند: {names}. دقیق‌تر بگو."
    row = rows[0]
    title = str(row.get("title") or row.get("username") or row["chat_id"])
    if not callable(sender):
        return False, "دسترسی به تلگرام در این لحظه آماده نیست."
    if SIGNATURE_MARK not in body:
        body = f"{body}\n\n🤖 {SIGNATURE_MARK}"
    try:
        await sender(int(row["chat_id"]), body)
    except Exception as exc:  # noqa: BLE001 - report the real failure
        log.warning("send to %s failed: %s", title, exc)
        return False, f"فرستادن به **{title}** خطا داد: {exc}"
    await db.add_message(int(row["chat_id"]), "assistant", body)
    # a real send means the owner wants this chat handled, so drop the pause
    await db.set_setting(f"no_pause:{row['chat_id']}", "1")
    return True, f"پیام واقعاً به **{title}** فرستاده شد."


class Toolbox:
    def __init__(self, ctx: ToolContext) -> None:
        self.ctx = ctx
        self.sent_ok = False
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
        if self.ctx.kind == "saved":
            tools.append(
                _fn(
                    "list_contacts",
                    "فهرست مخاطبین پوریا با آخرین فعالیت، تعداد پیام و وضعیت جواب‌دادن. "
                    "برای سوال‌هایی مثل «الان با کی حرف زدم؟» یا «چند نفر ساکت‌اند؟».",
                    {
                        "limit": {
                            "type": "integer",
                            "description": "چند نفر (۱ تا ۲۰)",
                            "minimum": 1,
                            "maximum": 20,
                        }
                    },
                )
            )
            tools.append(
                _fn(
                    "read_contact",
                    "آخرین پیام‌های رد و بدل‌شده با یک مخاطب را می‌خواند. با نام یا بخشی از نام.",
                    {
                        "name": {"type": "string", "description": "نام مخاطب"},
                        "limit": {
                            "type": "integer",
                            "description": "تعداد پیام (۱ تا ۳۰)",
                            "minimum": 1,
                            "maximum": 30,
                        },
                    },
                    ["name"],
                )
            )
            tools.append(
                _fn(
                    "control_contact",
                    "وضعیت جواب‌دادن به یک مخاطب را عوض می‌کند: ساکت، خودکار، یا جواب ثابت.",
                    {
                        "name": {"type": "string", "description": "نام مخاطب"},
                        "mode": {
                            "type": "string",
                            "enum": ["off", "auto", "canned", "clear"],
                            "description": "off=ساکت، auto=خودکار، canned=جواب ثابت، clear=پاک‌کردن جواب ثابت",
                        },
                        "text": {
                            "type": "string",
                            "description": "متن جواب ثابت؛ فقط برای mode=canned",
                        },
                    },
                    ["name", "mode"],
                )
            )
            tools.append(
                _fn(
                    "send_message",
                    "پیام واقعی در تلگرام به یک مخاطب می‌فرستد. تنها راه فرستادن پیام است: "
                    "بدون صدا زدن این ابزار هیچ پیامی نمی‌رود و هر ادعایی دروغ است. "
                    "برای «به مامان پیام بده…»، «به رضا بگو…»، «تولدش رو تبریک بگو».",
                    {
                        "name": {"type": "string", "description": "نام مخاطب"},
                        "text": {
                            "type": "string",
                            "description": "متن دقیق پیام؛ طبیعی، کوتاه و آماده‌ی ارسال",
                        },
                    },
                    ["name", "text"],
                )
            )
            tools.append(
                _fn(
                    "today_summary",
                    "خلاصه‌ی امروز از دیتابیس: چند پیام از چند مخاطب آمده، چند جواب داده شده، "
                    "چه کسی منتظر جواب است و چند یادآور باز است. برای «امروز چی شد»، "
                    "«خلاصه‌ی امروز» و «چند تا جواب دادی». هر عدد واقعی است.",
                    {},
                )
            )
            tools.append(
                _fn(
                    "active_owner_chats",
                    "چت‌هایی که خود پوریا در ۴۵ دقیقه‌ی اخیر در آن‌ها پیام داده و ربات باید ساکت بماند.",
                    {},
                )
            )
        if self.ctx.cfg.allow_memory_tools and self.ctx.kind == "saved":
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
            tools.append(
                _fn(
                    "forget_memory",
                    "حافظه‌ها را پاک می‌کند: همه، فقط حقیقت‌های صاحب حساب، یا فقط خاطرات این چت. "
                    "برای «حافظه‌ات را خالی کن» یا «فلان چیز را فراموش کن».",
                    {
                        "scope": {
                            "type": "string",
                            "enum": ["all", "owner", "this_chat"],
                            "description": "all = همه حافظه‌ها، owner = حقیقت‌های صاحب حساب، this_chat = خاطرات این چت",
                        }
                    },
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
            "forget_memory": self._forget_memory,
            "list_contacts": self._list_contacts,
            "read_contact": self._read_contact,
            "control_contact": self._control_contact,
            "active_owner_chats": self._active_owner_chats,
            "today_summary": self._today_summary,
            "send_message": self._send_message,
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

    async def _today_summary(self, _: dict[str, Any]) -> str:
        return await today_report(self.ctx.db, self.ctx.cfg)

    async def _send_message(self, args: dict[str, Any]) -> str:
        ok, message = await send_message_now(
            self.ctx.db,
            self.ctx.sender,
            str(args.get("name") or ""),
            str(args.get("text") or ""),
        )
        if ok:
            self.sent_ok = True
            return message
        return f"نفرستادم: {message}"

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

    async def _forget_memory(self, args: dict[str, Any]) -> str:
        scope = str(args.get("scope") or "this_chat")
        if scope == "owner":
            rows = await self.ctx.db.memories(None, limit=5000)
            count = 0
            for row in rows:
                if await self.ctx.db.delete_memory(int(row["id"])):
                    count += 1
            return f"{count} حافظه درباره صاحب حساب پاک شد."
        chat_id = None if scope == "all" else self.ctx.chat_id
        count = await self.ctx.db.clear_memories(chat_id)
        return f"{count} حافظه پاک شد." if count else "چیزی برای پاک‌کردن نبود."

    # --------------------------------------------------------------- contacts
    async def _list_contacts(self, args: dict[str, Any]) -> str:
        limit = max(1, min(20, int(args.get("limit") or 10)))
        rows = await self.ctx.db.recent_profiles(limit)
        if not rows:
            return "هنوز هیچ مخاطبی ثبت نشده."
        now = time.time()
        out: list[str] = []
        for row in rows:
            name = str(row.get("title") or row.get("username") or row.get("chat_id"))
            mode = str(row.get("mode") or "")
            label = {"off": "ساکت", "auto": "خودکار", "suggest": "پیشنهاد", "ghost": "به‌جای او"}.get(
                mode, "پیش‌فرض"
            )
            canned = (await self.ctx.db.get_setting(f"autoreply:{int(row['chat_id'])}")).strip()
            if canned:
                label = f"جواب ثابت: {canned[:60]}"
            last = float(row.get("last_msg") or row.get("last_seen") or 0)
            ago = fmt_duration(now - last) if last else "—"
            mine = float(row.get("owner_last") or 0)
            mine_ago = f"{fmt_duration(now - mine)} پیش" if mine else "هنوز پیامی نفرستادی"
            out.append(
                f"- {name} ({row['chat_id']}): {label}، آخرین فعالیت {ago} پیش، "
                f"آخرین پیام خودت {mine_ago}"
            )
        return "\n".join(out)

    async def _find_contact(self, name: str) -> dict[str, Any] | None:
        rows = await self.ctx.db.find_profiles(name, limit=3)
        return rows[0] if len(rows) == 1 else None

    async def _read_contact(self, args: dict[str, Any]) -> str:
        name = str(args.get("name") or "").strip()
        limit = max(1, min(30, int(args.get("limit") or 12)))
        profile = await self._find_contact(name)
        if profile is None:
            return f"مخاطب «{name}» را پیدا نکردم یا چند نفر شبیهش هستند؛ از list_contacts استفاده کن."
        chat_id = int(profile["chat_id"])
        rows = await self.ctx.db.recent_messages(chat_id, limit)
        if not rows:
            return "پیامی با این مخاطب ثبت نشده."
        title = str(profile.get("title") or chat_id)
        label = {"user": "او", "assistant": "من", "owner": "پوریا", "suggestion": "پیشنهاد"}
        return f"آخرین پیام‌ها با {title}:\n" + "\n".join(
            f"- {label.get(str(r['role']), r['role'])}: {str(r['text'])[:200]}"
            for r in rows
        )

    async def _control_contact(self, args: dict[str, Any]) -> str:
        name = str(args.get("name") or "").strip()
        mode = str(args.get("mode") or "").strip()
        profile = await self._find_contact(name)
        if profile is None:
            return f"مخاطب «{name}» را پیدا نکردم یا چند نفر شبیهش هستند."
        chat_id = int(profile["chat_id"])
        title = str(profile.get("title") or chat_id)
        if mode == "off":
            await self.ctx.db.set_profile_mode(chat_id, "off")
            await self.ctx.db.set_setting(f"no_pause:{chat_id}", "")
            return f"{title} ساکت شد؛ جوابی نمی‌فرستم و پیام‌هایش ذخیره می‌شود."
        if mode == "auto":
            await self.ctx.db.set_profile_mode(chat_id, "auto")
            await self.ctx.db.set_setting(f"no_pause:{chat_id}", "1")
            return (
                f"{title} برگشت به جواب خودکار و دیگر به‌خاطر حضور پوریا ساکت نمی‌ماند."
            )
        if mode == "clear":
            await self.ctx.db.set_setting(f"autoreply:{chat_id}", "")
            return f"جواب ثابت {title} پاک شد."
        if mode == "canned":
            text = str(args.get("text") or "").strip()
            if not text:
                return "برای جواب ثابت، متن هم لازم است."
            await self.ctx.db.set_setting(f"autoreply:{chat_id}", text[:1500])
            await self.ctx.db.set_profile_mode(chat_id, "auto")
            return f"از این به بعد هر بار {title} پیام بدهد این را می‌فرستم: {text[:200]}"
        return "mode نامعتبر است."

    async def _active_owner_chats(self, args: dict[str, Any]) -> str:
        rows = await self.ctx.db.recent_owner_chats(time.time() - 45 * 60)
        if not rows:
            return "در ۴۵ دقیقه‌ی اخیر پوریا در هیچ چتی پیام نداده."
        now = time.time()
        return "\n".join(
            f"- {r.get('title') or r.get('username') or r['chat_id']} — "
            f"{fmt_duration(now - float(r['t']))} پیش"
            for r in rows
        )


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
