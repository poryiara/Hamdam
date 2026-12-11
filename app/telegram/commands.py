"""Slash commands available in the Saved Messages chat."""
from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from ..ai.persona import summary_prompt
from ..ai.tools import find_contact_loose, send_message_now, today_report
from ..ai.triage import is_question
from . import dev
from ..config import Settings
from ..utils import extract_json, fmt_duration, parse_when, short_number, tzinfo

log = logging.getLogger(__name__)

ALIASES = {
    "start": "help",
    "راهنما": "help",
    "کمک": "help",
    "مدل": "model",
    "شخصیت": "persona",
    "حافظه": "memory",
    "فراموش": "forget",
    "یادگیری": "learn",
    "یادبگیر": "learn",
    "سبک": "style",
    "حالت": "mode",
    "کی": "who",
    "پروفایل": "who",
    "یادداشت": "note",
    "خلاصه": "summary",
    "ریست": "reset",
    "نو": "reset",
    "یادآور": "remind",
    "یادآورها": "reminders",
    "آمار": "stats",
    "وضعیت": "stats",
    "فهرست": "chats",
    "گفتگوها": "chats",
    "پشتیبان": "backup",
    "تنظیمات": "settings",
    "صدا": "voice",
    "جستجو": "search",
    "ایدی": "id",
    "بهترین": "best",
    "مغز": "brain",
    "امروز": "today",
    "توسعه": "dev",
    "لاگ": "logs",
    "ریستارت": "restart",
    "بازگشت": "rollback",
    "شمارش": "countdown",
    "تایمر": "countdown",
}

HELP = """**راهنمای همدم**

**گفتگو**
`/reset` پاک کردن تاریخچه این چت (حافظه می‌ماند)
`/summary [chat_id]` ساخت خلاصه از گفتگو
`/chats` فهرست گفتگوهای ذخیره‌شده
`/id` شناسه این چت

**حافظه و شخصیت**
`/memory` دیدن خاطره‌ها — `/memory add متن`
`/forget <id>` یا `/forget all`
`/learn [تعداد]` خواندن پیام‌های ذخیره‌شده و ساختن حافظه
`/style` یادگیری سبک نوشتاری تو
`/persona متن…` یا `/persona reset`

**دایرکت‌ها**
`/mode auto|suggest|off|ghost [chat_id]`
`/who <chat_id>` اطلاعات یک گفتگو
`/note <chat_id> متن` یادداشت درباره یک نفر
`/suggest` حالت تأیید دستی: پاسخ پیشنهاد می‌شود، با دکمه می‌فرستی

**ابزارها**
`/remind 30m متن` یادآور — `/reminders` فهرست
`/countdown 30s متن` شمارش معکوس زنده
`/model [نام]` تعویض مدل — `/model list` مدل‌های رایگان
`/brain` وضعیت دو مدل و مسیریابی — `/best on|off` مسیریابی هوشمند
`/search on|off` — `/voice on|off`
`/stats` مصرف و وضعیت — `/today` خلاصه‌ی امروز از دیتابیس — `/backup` فایل پشتیبان

**خودت رو تغییر بده**
`/dev <دستور>` ساخت تغییر با تست و دکمه تأیید — `/dev on|off`
بدون اسلش هم می‌شود: «یک دکمه‌ی سکوت اضافه کن» — همدم خودش تصمیم می‌گیرد خودش بسازد یا بسپارد
`/logs` لاگ اجرای گیت‌هاب — `/restart` اجرای تازه — `/rollback` بازگشت
"""


async def dispatch(app: Any, event: Any) -> bool:
    raw = (event.message.message or "").strip()
    if not raw.startswith("/"):
        return False
    head, _, rest = raw.partition(" ")
    name = head[1:].split("@", 1)[0].strip().lower()
    name = ALIASES.get(name, name)
    args = rest.strip()
    handler = HANDLERS.get(name)
    if handler is None:
        await app.reply(
            event,
            "این دستور را نمی‌شناسم. `/help` را بزن.",
        )
        return True
    try:
        await handler(app, event, args)
    except Exception as exc:  # noqa: BLE001
        await app.reply(event, f"⚠️ خطا در `/{name}`: {str(exc)[:300]}")
    return True


# ------------------------------------------------------------------- commands
async def cmd_help(app: Any, event: Any, args: str) -> None:
    await app.reply(event, HELP)


async def cmd_ping(app: Any, event: Any, args: str) -> None:
    started = time.perf_counter()
    sent = await app.send(app.owner_id, "…")
    latency = (time.perf_counter() - started) * 1000
    if sent:
        await app.edit(sent[0], f"🏓 پونگ — {latency:.0f}ms", parse_mode=None)


async def cmd_id(app: Any, event: Any, args: str) -> None:
    await app.reply(
        event,
        f"chat_id: `{int(event.chat_id)}`\nuser_id: `{int(event.sender_id or 0)}`\n"
        f"msg_id: `{int(event.message.id)}`",
    )


def _countdown_seconds(raw: str) -> int:
    """`30`, `30s`, `2m`, `45 ثانیه` -> seconds, clamped to 5..180."""
    match = re.fullmatch(r"(\d{1,3})\s*(s|sec|secs|second|seconds|ثانیه|m|min|دقیقه)?", raw.strip().lower())
    if not match:
        return 0
    value = int(match.group(1))
    unit = match.group(2) or ""
    if unit in {"m", "min", "دقیقه"}:
        value *= 60
    return max(5, min(180, value))


async def cmd_countdown(app: Any, event: Any, args: str) -> None:
    args = (args or "").strip()
    if args.startswith("معکوس"):
        args = args[len("معکوس"):].strip()
    head, _, label = args.partition(" ")
    seconds = _countdown_seconds(head)
    if not seconds:
        await app.reply(event, "مثال: `/countdown 30s چای` یا `/countdown 2m`")
        return
    label = label.strip()[:200]
    body = f"⏳ {seconds} ثانیه" + (f"\n{label}" if label else "")
    sent = await app.reply(event, body, parse_mode=None)
    message = sent[0] if sent else None
    for left in range(seconds - 1, -1, -1):
        await asyncio.sleep(1)
        if message is None:
            break
        text = f"⏳ {left} ثانیه" + (f"\n{label}" if label else "")
        await app.edit(message, text, parse_mode=None)
    if message is not None:
        await app.edit(
            message,
            "⏰ تمام شد" + (f"\n{label}" if label else ""),
            parse_mode=None,
        )


async def cmd_model(app: Any, event: Any, args: str) -> None:
    if not args:
        current = await app.llm.resolve_model()
        await app.reply(
            event,
            f"مدل فعلی: `{current}`\n"
            f"سقف توکن: `{app.cfg.max_tokens}`\n"
            "برای تغییر: `/model openai/gpt-4o-mini`\n"
            "برای دیدن گزینه‌های رایگان: `/model list`",
        )
        return
    if args.lower() in {"list", "لیست"}:
        models = await app.llm.list_models(refresh=True)
        free = [str(m["id"]) for m in models if str(m.get("id", "")).endswith(":free")]
        if not free:
            await app.reply(event, "فهرست مدل‌ها در دسترس نیست.")
            return
        lines = "\n".join(f"`{m}`" for m in free[:35])
        await app.reply(event, f"**مدل‌های رایگان ({len(free)}):**\n{lines}")
        return
    app.llm.set_model(args)
    await app.db.set_setting("model", args)
    await app.reply(event, f"مدل روی `{args}` تنظیم شد.")


async def cmd_persona(app: Any, event: Any, args: str) -> None:
    if not args:
        current = await app.db.get_setting("persona_extra")
        await app.reply(
            event,
            f"**دستور شخصیت فعلی:**\n{current or '—'}\n\n"
            "برای تغییر: `/persona متن دستور`\nبرای حذف: `/persona reset`",
        )
        return
    if args.lower() in {"reset", "پاک"}:
        await app.db.set_setting("persona_extra", "")
        await app.reply(event, "دستور شخصیت پاک شد.")
        return
    await app.db.set_setting("persona_extra", args[:2500])
    await app.reply(event, "دستور شخصیت ذخیره شد و از پیام بعدی اعمال می‌شود.")


async def cmd_memory(app: Any, event: Any, args: str) -> None:
    if args.lower().startswith(("add ", "اضافه ")):
        fact = args.split(" ", 1)[1].strip()
        if await app.db.add_memory(fact, None, "manual"):
            await app.reply(event, "به حافظه اضافه شد.")
        else:
            await app.reply(event, "این را از قبل می‌دانستم.")
        return
    rows = await app.db.memories(None, limit=80)
    if not rows:
        await app.reply(event, "حافظه خالی است. `/learn` را بزن یا `/memory add متن`.")
        return
    lines = [f"`{r['id']}` — {html.escape(str(r['text']))[:300]}" for r in rows[:50]]
    await app.reply(event, "**حافظه‌ها:**\n" + "\n".join(lines))


async def cmd_forget(app: Any, event: Any, args: str) -> None:
    if not args:
        await app.reply(event, "`/forget <id>` یا `/forget all`")
        return
    if args.lower() in {"all", "همه"}:
        count = await app.db.clear_memories(None)
        await app.reply(event, f"{count} مورد از حافظه پاک شد.")
        return
    try:
        memory_id = int(args)
    except ValueError:
        await app.reply(event, "شناسه باید عدد باشد.")
        return
    await app.reply(event, "پاک شد." if await app.db.delete_memory(memory_id) else "پیدا نشد.")


async def cmd_learn(app: Any, event: Any, args: str) -> None:
    limit = 150
    if args.strip().isdigit():
        limit = max(20, min(500, int(args.strip())))
    await app.reply(event, f"⏳ در حال خواندن {limit} پیام آخر و ساختن حافظه…")
    summary = await app.memory.learn_from_saved(app.owner_id, limit)
    await app.reply(
        event,
        f"✅ {summary.get('facts', 0)} خاطره جدید ذخیره شد.\n\n"
        f"**خلاصه:**\n{summary.get('summary') or '—'}",
    )


async def cmd_style(app: Any, event: Any, args: str) -> None:
    notes = await app.memory.refresh_style()
    if not notes:
        await app.reply(
            event,
            "نمونه کافی از نوشته‌های تو ندارم. چند پیام در دایرکت‌ها یا گروه‌ها بنویس یا "
            "در همین چت حرف بزن، بعد دوباره `/style` را بزن.",
        )
        return
    await app.reply(event, f"**سبک نوشتاری تو:**\n{notes[:2500]}")


async def cmd_mode(app: Any, event: Any, args: str) -> None:
    valid = {"auto", "suggest", "off", "ghost"}
    if not args:
        default = await app.db.get_setting("dm_mode", app.cfg.dm_mode)
        await app.reply(
            event,
            f"حالت پیش‌فرض دایرکت: `{default}`\n"
            "`/mode auto` پاسخ خودکار — `/mode suggest` تأیید دستی\n"
            "`/mode ghost` جواب با لحن خودت — `/mode off` خاموش\n"
            "برای یک نفر خاص: `/mode <chat_id> suggest`",
        )
        return
    tokens = args.split()
    mode = next((t.lower() for t in tokens if t.lower() in valid), "")
    chat_token = next((t for t in tokens if t.lstrip("-").isdigit()), "")
    if not mode:
        await app.reply(event, "حالت‌های مجاز: `auto`, `suggest`, `off`, `ghost`")
        return
    if chat_token:
        chat_id = int(chat_token)
        await app.db.set_profile_mode(chat_id, mode)
        profile = await app.db.profile(chat_id)
        await app.reply(
            event, f"حالت `{mode}` برای `{chat_id}` ({profile.get('title') or '—'}) تنظیم شد."
        )
        return
    app.cfg.dm_mode = mode
    await app.db.set_setting("dm_mode", mode)
    await app.reply(event, f"حالت پیش‌فرض دایرکت روی `{mode}` تنظیم شد.")


async def cmd_who(app: Any, event: Any, args: str) -> None:
    chat_id = _parse_id(args) or (int(event.chat_id) if event.is_private else 0)
    if not chat_id:
        await app.reply(event, "`/who <chat_id>`")
        return
    profile = await app.db.profile(chat_id)
    if not profile:
        await app.reply(event, f"برای `{chat_id}` چیزی ذخیره نشده.")
        return
    last_seen = (
        datetime.fromtimestamp(float(profile["last_seen"]), tzinfo(app.cfg.timezone)).strftime(
            "%Y-%m-%d %H:%M"
        )
        if profile.get("last_seen")
        else "—"
    )
    await app.reply(
        event,
        f"**{profile.get('title') or chat_id}**\n"
        f"id: `{chat_id}`\nusername: @{profile.get('username') or '—'}\n"
        f"حالت: `{profile.get('mode') or 'پیش‌فرض'}`\n"
        f"پیام‌ها: `{profile.get('msg_count') or 0}` — آخرین: {last_seen}\n"
        f"یادداشت: {profile.get('notes') or '—'}",
    )


async def cmd_note(app: Any, event: Any, args: str) -> None:
    chat_id = _parse_id(args.split(" ", 1)[0]) if args else 0
    note = args.split(" ", 1)[1].strip() if " " in args else ""
    if not chat_id or not note:
        await app.reply(event, "`/note <chat_id> متن یادداشت`")
        return
    await app.db.set_profile_notes(chat_id, note)
    await app.reply(event, "یادداشت ذخیره شد.")


async def cmd_summary(app: Any, event: Any, args: str) -> None:
    chat_id = _parse_id(args) or int(event.chat_id)
    await app.reply(event, "⏳ در حال خلاصه‌سازی…")
    result = await app.memory.summarize_now(chat_id, 90)
    if not result.get("summary"):
        await app.reply(event, "چیزی برای خلاصه کردن پیدا نشد.")
        return
    facts = result.get("facts", 0)
    await app.reply(
        event,
        f"**خلاصه:**\n{result['summary']}\n\n{facts} خاطره تازه ثبت شد.",
    )


async def cmd_reset(app: Any, event: Any, args: str) -> None:
    chat_id = _parse_id(args) or int(event.chat_id)
    removed = await app.db.clear_messages(chat_id)
    await app.db.set_summary(chat_id, "", 0)
    await app.reply(event, f"{removed} پیام از تاریخچه `{chat_id}` پاک شد. حافظه دست‌نخورده است.")


async def cmd_remind(app: Any, event: Any, args: str) -> None:
    if not args:
        await app.reply(event, "`/remind 30m متن` یا `/remind ساعت 18:30 متن`")
        return
    tokens = args.split()
    when, text = None, ""
    for size in (3, 2, 1):
        if size > len(tokens):
            continue
        candidate = " ".join(tokens[:size])
        parsed = parse_when(candidate, tz_name=app.cfg.timezone)
        if parsed:
            when, text = parsed, " ".join(tokens[size:]).strip()
            break
    if when is None:
        parsed = parse_when(args, tz_name=app.cfg.timezone)
        if parsed:
            when, text = parsed, args
    if when is None:
        await app.reply(event, "زمان را نفهمیدم. مثال: `/remind 45m تماس با علی`")
        return
    text = text or "یادآوری"
    due = datetime.fromtimestamp(when, tzinfo(app.cfg.timezone))
    await app.db.add_reminder(int(event.chat_id), text, when)
    await app.reply(event, f"⏰ ثبت شد: {due:%Y-%m-%d %H:%M} — {text}")


async def cmd_reminders(app: Any, event: Any, args: str) -> None:
    if args == "del" or args.startswith("del "):
        reminder_id = _parse_id(args.split(" ", 1)[1]) if " " in args else 0
        if reminder_id and await app.db.delete_reminder(reminder_id, int(event.chat_id)):
            await app.reply(event, "یادآور حذف شد.")
        else:
            await app.reply(event, "پیدا نشد.")
        return
    rows = await app.db.pending_reminders(int(event.chat_id))
    if not rows:
        await app.reply(event, "یادآور فعالی نداری.")
        return
    lines = []
    for row in rows:
        due = datetime.fromtimestamp(float(row["due_at"]), tzinfo(app.cfg.timezone))
        lines.append(f"`{row['id']}` — {due:%m/%d %H:%M} — {row['text']}")
    await app.reply(event, "**یادآورها:**\n" + "\n".join(lines))


async def cmd_stats(app: Any, event: Any, args: str) -> None:
    usage = await app.db.usage_stats()
    total_messages = 0
    for row in await app.db.iter_all_chats():
        total_messages += int(row["c"])
    uptime = fmt_duration(time.time() - app.started_at)
    model = await app.llm.resolve_model()
    await app.reply(
        event,
        f"**وضعیت**\n"
        f"مدل: `{model}`\n"
        f"مدت اجرا: {uptime}\n"
        f"پیام‌های ذخیره‌شده: {short_number(total_messages)}\n"
        f"درخواست‌های مدل: {usage['calls']}\n"
        f"توکن ورودی/خروجی: {short_number(usage['prompt_tokens'])} / {short_number(usage['completion_tokens'])}\n"
        f"پاسخ‌ها: {app.STATS['answered']} — پیشنهادها: {app.STATS['suggested']} — خطاها: {app.STATS['errors']}",
    )


async def cmd_today(app: Any, event: Any, args: str) -> None:
    await app.reply(event, await today_report(app.db, app.cfg))


async def cmd_chats(app: Any, event: Any, args: str) -> None:
    rows = await app.db.iter_all_chats()
    if not rows:
        await app.reply(event, "هنوز گفتگویی ذخیره نشده.")
        return
    lines = []
    for row in rows[:25]:
        profile = await app.db.profile(int(row["chat_id"]))
        title = profile.get("title") or str(row["chat_id"])
        lines.append(f"`{row['chat_id']}` — {html.escape(str(title))[:40]} ({row['c']})")
    await app.reply(event, "**گفتگوها:**\n" + "\n".join(lines))


async def cmd_backup(app: Any, event: Any, args: str) -> None:
    await app.db.checkpoint()
    path = Path(app.db.path)
    await app.send(app.owner_id, "⏳ در حال ارسال پشتیبان…")
    await app.client.send_file(
        await app.entity(app.owner_id), str(path), caption=f"پشتیبان دیتابیس — {datetime.now():%Y-%m-%d %H:%M}"
    )


async def cmd_settings(app: Any, event: Any, args: str) -> None:
    cfg: Settings = app.cfg
    model = await app.llm.resolve_model()
    await app.reply(
        event,
        f"**تنظیمات**\n"
        f"API: `{cfg.base_url}` — کلید: `{cfg.masked_key}`\n"
        f"مدل: `{model}` — vision: `{cfg.vision_model or 'auto'}`\n"
        f"حالت دایرکت: `{await app.db.get_setting('dm_mode', cfg.dm_mode)}`\n"
        f"گروه: `{cfg.group_mode}`\n"
        f"جستجوی وب: `{'روشن' if cfg.search else 'خاموش'}` — صدا: `{'روشن' if cfg.voice_replies else 'خاموش'}`\n"
        f"استریم: `{'روشن' if cfg.stream_replies else 'خاموش'}` — تأخیر: {cfg.reply_delay_min}–{cfg.reply_delay_max}s\n"
        f"region: `{cfg.timezone}` — DB: `{cfg.db_file}`",
    )


async def cmd_best(app: Any, event: Any, args: str) -> None:
    value = args.strip().lower()
    if value in {"on", "روشن", "1", "true"}:
        app.cfg.smart_route = True
    elif value in {"off", "خاموش", "0", "false"}:
        app.cfg.smart_route = False
    else:
        app.cfg.smart_route = not app.cfg.smart_route
    await app.db.set_setting("smart_route", "1" if app.cfg.smart_route else "0")
    state = "روشن" if app.cfg.smart_route else "خاموش"
    note = ""
    if getattr(app.llm, "secondary", None) is None:
        note = "\nمدل دوم تنظیم نشده، پس همه‌چیز با مدل اول جواب می‌گیرد."
    elif app.cfg.smart_route:
        note = "\nپیام ساده با مدل سریع، پیام سنگین با مدل دقیق. هر پیام فقط یک درخواست."
    await app.reply(event, f"مسیریابی هوشمند: **{state}**{note}")


PROVIDER_NAMES = {
    "second": ("جمینای", "جمنای", "جیمینای", "gemini", "گوگل"),
    "primary": ("گراک", "گروک", "قروک", "groq", "qwen", "کوئن"),
}

PRIMARY_MODEL_RE = re.compile(
    r"مدل\s*(?:اصلی|اول|پیش\s*فرض|معمولی|همیشگی|قبلی)"
    r"|(?:اصلی|اول)\s*(?:رو|را)?\s*(?:ببر|برگردون|برگردان|بذار|بزار|کن)"
    r"|(?:برو|برگرد|بپر|سوئیچ|سوییچ|ببر|برگردون)\s*"
    r"(?:روی|رو|به|سراغ)?\s*(?:مدل\s*)?(?:اصلی|اول)"
)
AUTO_MODEL_RE = re.compile(r"خودکار")
MODEL_FIELD_RE = re.compile(r"مدل|مغز|مسیر|جواب\s*ها|پاسخ\s*ها")
CONTACT_FIELD_RE = re.compile(r"مخاطب|چت|گفتگو|پروفایل|مکالمه")
CONFIRM_RE = re.compile(
    r"^\s*(?:خب\s+)?(?:مطمئنی|مطمعنی|مطمینی|مطمئن(?:ی|ید)|"
    r"واقعا|جدی|آره|درسته|درست(?:ه|ـه))\s*[؟?!.…]*\s*$"
)
SWITCH_VERBS = (
    "صحبت", "حرف", "جواب", "برو", "ببر", "ببرش", "سوئیچ", "سوییچ", "عوض",
    "استفاده", "باش", "برگرد", "برگردون", "بذار", "بزار", "کن",
)
_DB_KEEP = object()


def _model_names(app: Any) -> tuple[str, str]:
    primary = getattr(app.llm, "primary", None) or app.llm
    second = getattr(app.llm, "secondary", None)
    first_name = getattr(primary, "model", "") or ""
    second_name = getattr(second, "model", "") if second is not None else ""
    return first_name or "مدل اول", second_name or ""


def _provider_limit_note(app: Any, name: str) -> str:
    """Tell the owner up front when the chosen provider is already limited."""
    left = 0
    cooldown = getattr(app.llm, "cooldown_left", None)
    if callable(cooldown):
        left = cooldown(name)
    provider = getattr(app.llm, "secondary" if name == "second" else "primary", None)
    limits = getattr(provider, "last_limits", {}) or {}
    exhausted = any(
        str(limits.get(key, "")) == "0"
        for key in ("remaining_tokens", "remaining_requests")
    )
    if left:
        return f" البته الان حدود {left} ثانیه در محدودیت است؛ تا آن موقع با مدل دیگر جواب می‌دهم."
    if exhausted:
        return " سهمیه‌اش الان صفر شده؛ تا ریست شدنش با مدل دیگر جواب می‌دهم."
    return ""


def _provider_state_text(app: Any) -> str:
    first_name, second_name = _model_names(app)
    forced = getattr(app.llm, "forced", "") or ""
    if forced == "second" and second_name:
        now = f"**{second_name}** (جمینای)"
    elif forced == "primary":
        now = f"**{first_name}** (گراک)"
    elif second_name:
        now = f"خودکار — ساده با **{first_name}**، سنگین با **{second_name}**"
    else:
        now = f"**{first_name}**"
    return (
        f"الان روی {now} هستم.{_provider_limit_note(app, forced)}"
        "\n"
        f"مدل‌های موجود: **{first_name}** (گراک)"
        + (f" و **{second_name}** (جمینای)" if second_name else "")
        + "."
    )


async def _remember_provider_change(app: Any) -> None:
    await app.db.set_setting("provider_set_at", str(time.time()))


async def _switch_provider(app: Any, name: str) -> None:
    await app.db.set_setting("forced_provider", name)
    if hasattr(app.llm, "set_forced"):
        app.llm.set_forced(name)
    await _remember_provider_change(app)
    first_name, second_name = _model_names(app)
    if name == "second":
        label = f"**{second_name}** (جمینای)" if second_name else "مدل دوم (جمینای)"
    else:
        label = f"**{first_name}** (گراک)"
    note = _provider_limit_note(app, name)
    await app.send_owner(
        f"باشه، روی {label} گذاشتم؛ از این به بعد جواب‌ها با همین ساخته می‌شوند."
        f"{note} "
        "اگر وسط کار سقف مصرفش پر شود، موقتاً با مدل دیگر جواب می‌دهم و همان موقع "
        "بهت خبر می‌دهم. برای برگشت به حالت خودکار بگو «مدل رو خودکار کن»."
    )


async def _switch_auto(app: Any) -> None:
    await app.db.set_setting("forced_provider", "")
    if hasattr(app.llm, "set_forced"):
        app.llm.set_forced("")
    await _remember_provider_change(app)
    first_name, second_name = _model_names(app)
    if second_name:
        body = (
            f"حالت خودکار شد: پیام‌های ساده با **{first_name}** (گراک) و "
            f"پیام‌های سنگین با **{second_name}** (جمینای)."
        )
    else:
        body = f"حالت خودکار شد؛ همه‌ی پیام‌ها با **{first_name}**."
    await app.send_owner(body)


async def _mentions_contact(app: Any, text: str) -> bool:
    words = [
        word
        for word in re.findall(r"[\w\u0600-\u06FF♥️]+", text)
        if len(word) > 2
    ]
    for word in words[:10]:
        try:
            if await app.db.find_profiles(word, limit=1):
                return True
        except Exception:  # noqa: BLE001
            return False
    return False


async def _recent_provider_change(app: Any, window: float = 900) -> bool:
    raw = (await app.db.get_setting("provider_set_at") or "").strip()
    try:
        return bool(raw) and time.time() - float(raw) < window
    except ValueError:
        return False


QUOTA_RE = re.compile(
    r"سهمی(?:ه|ت|ش|م|تون|شون)|کوتا|quota|لیمیت|rate\s*limit|"
    r"چقدر\s*(?:از\s*)?(?:سهمی(?:ه|ت|ش|م|تون|شون)|لیمیت|اعتبار|مونده|مانده)|"
    r"چقدر\s*(?:توکن|درخواست)\s*(?:مونده|مانده|دارم)"
)


async def maybe_report_quota(app: Any, text: str) -> bool:
    """Answer quota questions from real headers, or say the number is unknown."""
    low = (text or "").lower().replace("\u200c", "")
    if not QUOTA_RE.search(low):
        return False
    reporter = getattr(app.llm, "quota_report", None)
    report = reporter() if callable(reporter) else ""
    if not report:
        report = "سرویس‌دهنده برای درخواست‌های اخیر عدد سهمیه نفرستاده؛ نمی‌توانم دقیق بگویم."
    await app.send_owner(
        "سهمیه‌ی الان:\n"
        f"{report}\n\n"
        "این اعداد از هدر پاسخ خود سرویس‌دهنده می‌آید، نه حدس؛ سهمیه‌ی لحظه‌ای "
        "است و سقف روزانه را سرویس‌دهنده در هدر نمی‌فرستد. اگر عددی نفرستاده باشد، "
        "صادقانه می‌گویم که نمی‌دانم. اگر ۴۲۹ بخوریم هم همان لحظه خبر می‌دهم."
    )
    return True


TODAY_RE = re.compile(
    r"(?:خلاصه|گزارش|آمار)\s*(?:ی\s*)?(?:امروز|روز)|"
    r"امروز\s*(?:چی|چیکار|چه\s*کار|چخبر|چیه|چطور)\s*(?:شد|کردم|گذشت|بود|هست)?|"
    r"(?:چند|چه)\s*(?:پیام|نفر|جواب|مخاطب)\s*.*امروز|"
    r"امروز\s*(?:چند|چه)\s*(?:پیام|نفر|جواب)"
)


async def maybe_today(app: Any, text: str) -> bool:
    """Answer 'خلاصه‌ی امروز' from real rows, never from the model's guess."""
    low = (text or "").lower().replace("\u200c", "")
    if not TODAY_RE.search(low):
        return False
    await app.send_owner(await today_report(app.db, app.cfg))
    return True


LAST_PERSON_RE = re.compile(
    r"آخرین\s*(?:نفر|کسی|شخص|مخاطب|چت|جایی|جا)"
    r"|(?:به|با)\s*کی\s*(?:پیام|چت|حرف|صحبت)\s*(?:دادی|دادم|زدی|کردم|کردی)"
    r"|آخرین\s*بار\s*(?:به\s*کی|با\s*کی|کجا)"
)


async def maybe_last_person(app: Any, text: str) -> bool:
    """Answer 'who did I message last' from real outgoing rows.

    Both the owner's own messages and the replies the bot sent on his behalf
    count, because from the outside they are the same thing: a message went
    out to that chat. Contact activity alone was never the answer.
    """
    low = (text or "").lower().replace("\u200c", "")
    if not LAST_PERSON_RE.search(low):
        return False
    owner_id = int(getattr(app.cfg, "owner_id", 0) or 0)
    rows = await app.db.last_sent_chats(limit=5, exclude=owner_id or None)
    if not rows:
        await app.send_owner(
            "به هیچ مخاطبی پیامی فرستاده نشده؛ پس نمی‌توانم بگویم آخرین نفر کی بوده."
        )
        return True

    def label(row: dict[str, Any]) -> str:
        return str(row.get("title") or row.get("username") or row["chat_id"])

    def sender(row: dict[str, Any]) -> str:
        return "خودت" if str(row.get("who") or "") == "owner" else "من به‌جای تو"

    now = time.time()
    zone = tzinfo(app.cfg.timezone)
    first = rows[0]
    when = datetime.fromtimestamp(float(first["t"]), zone)
    lines = [
        f"آخرین جایی که پیام رفت: **{label(first)}** — "
        f"{when:%H:%M} ({fmt_duration(now - float(first['t']))} پیش)، از طرف {sender(first)}"
    ]
    if len(rows) > 1:
        lines.append("قبل از او:")
        for row in rows[1:]:
            lines.append(
                f"- {label(row)} — {fmt_duration(now - float(row['t']))} پیش، از طرف {sender(row)}"
            )
    await app.send_owner("\n".join(lines))
    return True


_FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")

COUNTDOWN_WORDS = ("شمارش معکوس", "شمارش‌معکوس", "تایمر", "کرنومتر", "countdown", "timer")

_DURATION_RE = re.compile(
    r"(\d{1,3})\s*(ثانیه|ثانیه‌ای|دقیقه|دقیقه‌ای|s|sec|secs|second|seconds|m|min|mins|minute|minutes)?"
)


SEND_INTENT_RE = re.compile(
    r"(?:^|[\s،])(?:به|برای)\s+(?P<a>[^\n«»،]{2,40}?)\s+(?:پیام|مسیج|پیامک|تک)\s*(?:بده|بفرست|بزن)"
    r"|(?:^|[\s،])(?:پیام|مسیج|پیامک)\s*(?:بده|بفرست|بزن)\s*(?:به|برای)\s+(?P<b>[^\n«»،]{2,40})"
    r"|(?:^|[\s،])با\s+(?P<c>[^\n«»،]{2,40}?)\s+(?:صحبت|حرف)\s*(?:کن|بکن|بزن|کنید|بزنید)"
)

SEND_COMPOSE_SYSTEM = (
    "تو دستیار فارسی‌زبان پوریا هستی و باید متن یک پیام تلگرامی را برای یک مخاطب بنویسی. "
    "فقط خود متن پیام را بنویس: بدون توضیح، بدون عنوان، بدون نقل‌قول، بدون امضا، "
    "حداکثر سه خط، طبیعی و صمیمی و به فارسی."
)


async def maybe_send_message(app: Any, event: Any, text: str) -> bool:
    """Send a real message when the owner says «به مامان پیام بده…».

    The chat model used to answer «فرستادم» without sending anything. This
    path resolves the contact, composes (or takes) the text, and only reports
    success when the Telegram call actually succeeded.
    """
    raw = (text or "").strip()
    match = SEND_INTENT_RE.search(raw)
    if not match:
        return False
    name = (match.group("a") or match.group("b") or match.group("c") or "").strip()
    name = re.sub(r"\s+(رو|را)$", "", name).strip()
    talking = bool(match.group("c"))
    rest = raw[match.end():].strip(" :،,.-–—\n\t")

    literal = False
    if len(rest) >= 2 and rest[0] in "«\"'“" and rest[-1] in "»\"'”":
        rest = rest[1:-1].strip()
        literal = True
    elif rest.startswith("که "):
        rest = rest[3:].strip()
        literal = True

    body = rest if literal else ""
    if not body:
        context = ""
        if talking:
            rows = await find_contact_loose(app.db, name)
            if len(rows) == 1:
                recent = await app.db.recent_messages(int(rows[0]["chat_id"]), 4)
                said = [
                    f"{'او' if row['role'] == 'user' else 'من'}: {row['text'][:220]}"
                    for row in recent
                ]
                if said:
                    context = "چند پیام آخر همین گفتگو:\n" + "\n".join(said) + "\n\n"
        try:
            body = (
                await app.llm.complete(
                    [
                        {"role": "system", "content": SEND_COMPOSE_SYSTEM},
                        {
                            "role": "user",
                            "content": (
                                f"مخاطب: {name}\n{context}"
                                f"دستور پوریا: {rest or raw}\n\nمتن پیام:"
                            ),
                        },
                    ],
                    temperature=0.7,
                    max_tokens=220,
                )
            ).strip()
        except Exception as exc:  # noqa: BLE001 - be honest, never fake success
            log.warning("compose for %s failed: %s", name, exc)
            await app.reply(event, f"متن پیام را نتوانستم بنویسم ({exc}). دوباره بگو یا خود متن را بده.")
            return True
    body = body.strip().strip("«»\"'“”").strip()
    if not body:
        await app.reply(event, "متن پیام خالی درآمد؛ دوباره بگو چه بنویسم.")
        return True

    ok, message = await send_message_now(app.db, app.send, name, body)
    if ok:
        rows = await find_contact_loose(app.db, name)
        if len(rows) == 1:
            # the chat is the one he cares about right now
            await app.db.set_setting("focus_chat", str(int(rows[0]["chat_id"])))
        quoted = "\n".join(f"> {line}" for line in body.splitlines())
        await app.reply(event, f"{message}\n\n{quoted}")
    else:
        await app.reply(event, message)
    return True


async def maybe_countdown(app: Any, event: Any, text: str) -> bool:
    """Run a live countdown for '۲۰ ثانیه شمارش معکوس بذار'.

    Without this, the word «بذار» made triage treat it as a code change.
    A question with no number («شمارش معکوس داری؟») is left to the model.
    """
    low = (text or "").lower().translate(_FA_DIGITS)
    if not any(word in low for word in COUNTDOWN_WORDS):
        return False
    match = _DURATION_RE.search(low)
    if not match:
        return False
    unit = match.group(2) or ""
    seconds = _countdown_seconds(f"{match.group(1)}{'m' if unit in {'دقیقه', 'دقیقه‌ای', 'm', 'min', 'mins', 'minute', 'minutes'} else 's'}")
    if not seconds:
        return False
    label = ""
    named = re.search(r"برای\s+(.{1,60})", text or "")
    if named:
        label = re.sub(r"\s*(رو|را)?\s*(بذار|بزار|بگذار|بگذارید|بساز|بسازید)\s*$", "", named.group(1)).strip()
    await cmd_countdown(app, event, f"{seconds}s {label}".strip())
    return True


async def maybe_switch_provider(app: Any, text: str) -> bool:
    """Understand plain-language model switching, without asking the model.

    Everything here is deterministic: the confirmation names the real model,
    so the chat model can never invent "GPT-4o" or claim a switch that did
    not happen.
    """
    low = (text or "").lower().strip()
    if not low:
        return False

    if CONFIRM_RE.match(text) and await _recent_provider_change(app):
        await app.send_owner(_provider_state_text(app))
        return True

    wants_auto = bool(AUTO_MODEL_RE.search(text)) and not CONTACT_FIELD_RE.search(text)
    if wants_auto:
        has_model_word = bool(MODEL_FIELD_RE.search(text))
        has_verb = any(verb in low for verb in SWITCH_VERBS)
        if has_model_word or (has_verb and not await _mentions_contact(app, text)):
            await _switch_auto(app)
            return True

    if PRIMARY_MODEL_RE.search(text):
        asking = is_question(low) and not any(
            verb in low for verb in ("ببر", "برو", "برگرد", "برگردون", "بذار", "بزار", "کن")
        )
        if not asking:
            await _switch_provider(app, "primary")
            return True

    for name, words in PROVIDER_NAMES.items():
        for word in words:
            if word not in low:
                continue
            explicit = (
                "منظورم" in low
                or f"پیش فرض {word}" in low
                or f"پیش‌فرض {word}" in low
                or f"با {word}" in low
                or f"روی {word}" in low
                or f"به {word}" in low
                or f"از {word}" in low
            )
            if not explicit and "مدل" not in low:
                continue
            if "منظورم" not in low and not any(verb in low for verb in SWITCH_VERBS):
                continue
            if is_question(low) and "می‌خوام" not in low and "میخوام" not in low:
                # «جمینای بهتره یا گراک؟» is chat, not a setting change
                continue
            await _switch_provider(app, name)
            return True
    return False


async def cmd_brain(app: Any, event: Any, args: str) -> None:
    primary_model = await app.llm.resolve_model()
    lines = [
        f"مدل اول: `{primary_model}`",
        f"آدرس: `{app.cfg.base_url}`",
    ]
    secondary = getattr(app.llm, "secondary", None)
    if secondary is None:
        lines.append("مدل دوم: تنظیم نشده")
    else:
        try:
            second_model = await secondary.resolve_model()
        except Exception:  # noqa: BLE001
            second_model = secondary.model or "?"
        lines.append(f"مدل دوم: `{second_model}`")
        lines.append(f"آدرس دوم: `{secondary.cfg.base_url}`")
    lines.append(f"مسیریابی هوشمند: **{'روشن' if app.cfg.smart_route else 'خاموش'}**")
    forced = getattr(app.llm, "forced_label", "")
    if forced:
        lines.append(f"اجباری روی: `{forced}` — برای برگشت بگو «مدل رو خودکار کن»")
    route, reason = getattr(app.llm, "last_route", ("", ""))
    if route:
        label = "مدل دقیق" if route == "deep" else "مدل سریع"
        lines.append(f"آخرین پیام: {label} ({reason})")
    health = getattr(app.llm, "health_report", None)
    if callable(health):
        report = health()
        if report:
            lines.append("\n**سلامت سهمیه:**\n" + report)
    await app.reply(event, "\n".join(lines))


async def cmd_voice(app: Any, event: Any, args: str) -> None:
    await _toggle(app, event, args, "voice_replies", "پاسخ صوتی")


async def cmd_search(app: Any, event: Any, args: str) -> None:
    await _toggle(app, event, args, "search", "جستجوی وب")


async def _toggle(app: Any, event: Any, args: str, attr: str, label: str) -> None:
    value = args.strip().lower()
    if value in {"on", "روشن", "1", "true"}:
        setattr(app.cfg, attr, True)
    elif value in {"off", "خاموش", "0", "false"}:
        setattr(app.cfg, attr, False)
    else:
        setattr(app.cfg, attr, not getattr(app.cfg, attr))
    await app.db.set_setting(attr, "1" if getattr(app.cfg, attr) else "0")
    await app.reply(event, f"{label}: {'روشن' if getattr(app.cfg, attr) else 'خاموش'}")


def _parse_id(raw: str) -> int:
    token = (raw or "").strip().split(" ")[0]
    token = token.replace("`", "").strip()
    try:
        return int(token)
    except ValueError:
        return 0


HANDLERS = {
    "help": cmd_help,
    "ping": cmd_ping,
    "id": cmd_id,
    "model": cmd_model,
    "persona": cmd_persona,
    "memory": cmd_memory,
    "forget": cmd_forget,
    "learn": cmd_learn,
    "style": cmd_style,
    "mode": cmd_mode,
    "who": cmd_who,
    "note": cmd_note,
    "summary": cmd_summary,
    "reset": cmd_reset,
    "remind": cmd_remind,
    "reminders": cmd_reminders,
    "stats": cmd_stats,
    "today": cmd_today,
    "chats": cmd_chats,
    "backup": cmd_backup,
    "settings": cmd_settings,
    "best": cmd_best,
    "brain": cmd_brain,
    "voice": cmd_voice,
    "search": cmd_search,
    "countdown": cmd_countdown,
    "dev": dev.cmd_dev,
    "logs": dev.cmd_logs,
    "restart": dev.cmd_restart,
    "rollback": dev.cmd_rollback,
}
