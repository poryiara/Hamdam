"""Plain-language control over a specific contact, from Saved Messages.

Examples the owner can write without any slash:
  با مامان حرف نزن
  از این به بعد جواب مامان رو خودت بده
  اگه مامان پیام داد بگو پوریا درگیره، بعدا جواب می‌ده
  الان با کی حرف می‌زنم؟
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime
from dataclasses import dataclass
from typing import Any

from ..utils import fmt_duration, tzinfo

log = logging.getLogger(__name__)

MUTE = re.compile(
    r"(?:با|به)\s+(?P<name>.+?)\s+(?:دیگه\s+)?(?:حرف\s+نزن|جواب\s+نده|پاسخ\s+نده|جواب\s+نگیر)"
)
UNMUTE = re.compile(
    r"(?:از\s+این\s+به\s+بعد\s+)?(?:جواب|پاسخ)\s+(?P<name>.+?)\s+(?:رو|را)\s+(?:خودت|تو|خودتون)\s+بده"
)
AUTOREPLY_IF = re.compile(
    r"(?:اگه|اگر)\s+(?P<name>.+?)\s+پیام\s+داد\s*[،,]?\s*(?:بگو|بنویس|جواب\s+بده)\s*[:،]?\s*(?P<text>.+)"
)
AUTOREPLY_SAY = re.compile(
    r"^به\s+(?P<name>.+?)\s+بگو\s*[:،]?\s*(?P<text>.+)"
)
CLEAR_REPLY = re.compile(
    r"(?:جواب|پاسخ)\s+(?:ثابت\s+)?(?P<name>.+?)\s+(?:رو|را)\s+(?:پاک|حذف)\s+کن"
)
PRESENCE = ("با کی حرف", "با کی صحبت", "الان با کی", "با کی در حال")
RECAP_WITH = re.compile(
    r"(?:با|از)\s+(?P<name>.+?)\s+(?:چی|چیا|چی‌ها)\s+"
    r"(?:گفتی|گفت|گفتید|جواب دادی|جواب داد|نوشتی|نوشت)"
)
RECAP_LAST = re.compile(
    r"(?:آخرین|آخر)\s+پیام(?:‌های)?\s+(?P<name>.+?)"
    r"(?:\s+(?:چی|چیا|چیه|چی بود|چی هست))?\s*[؟?]?\s*$"
)
RECAP_BARE = re.compile(
    r"^(?:خب\s+|پس\s+)?(?:چی|چیا)\s+(?:گفتی|گفت|جواب دادی|نوشتی)\s*[؟?]?$"
)
MODEL_WORDS = ("گراک", "گروک", "قروک", "جمینای", "جمنای", "جیمینای", "gemini", "groq", "مدل", "qwen", "کوئن")


@dataclass(slots=True)
class Control:
    action: str  # mute | unmute | autoreply | presence
    name: str = ""
    text: str = ""


def parse_control(raw: str) -> Control | None:
    text = (raw or "").strip()
    if not text or text.startswith("/"):
        return None
    low = text.lower()
    if any(phrase in low for phrase in PRESENCE):
        return Control("presence")
    match = RECAP_WITH.search(text) or RECAP_LAST.search(text)
    if match:
        return Control("recap", match.group("name").strip())
    if RECAP_BARE.match(text):
        return Control("recap")
    match = AUTOREPLY_IF.search(text) or AUTOREPLY_SAY.search(text)
    if match:
        return Control(
            "autoreply", match.group("name").strip(), match.group("text").strip()
        )
    match = CLEAR_REPLY.search(text)
    if match:
        return Control("clear", match.group("name").strip())
    match = UNMUTE.search(text)
    if match:
        return Control("unmute", match.group("name").strip())
    match = MUTE.search(text)
    if match:
        return Control("mute", match.group("name").strip())
    return None


async def _resolve(app: Any, name: str) -> list[dict[str, Any]]:
    cleaned = name.strip().strip("«»\"'")
    cleaned = re.sub(r"\s+(رو|را)$", "", cleaned)
    return await app.db.find_profiles(cleaned)


def _who(rows: list[dict[str, Any]]) -> str:
    return "، ".join(str(r.get("title") or r.get("username") or r.get("chat_id")) for r in rows[:6])


async def apply_control(app: Any, event: Any, raw: str) -> bool:
    control = parse_control(raw)
    if control is None:
        return False
    if control.action == "presence":
        rows = await app.db.recent_owner_chats(time.time() - 45 * 60)
        if rows:
            await app.db.set_setting("focus_chat", str(rows[0]["chat_id"]))
        if not rows:
            await app.reply(event, "در ۴۵ دقیقه‌ی اخیر خودت در هیچ چتی پیام ندادی؛ پس همه‌جا من جواب می‌دهم.")
            return True
        lines = [
            f"• {row.get('title') or row.get('chat_id')} — {fmt_duration(int(time.time() - float(row['t'])))} پیش"
            for row in rows
        ]
        await app.reply(
            event,
            "در این چت‌ها خودت حاضر بوده‌ای و من ساکت می‌مانم:\n" + "\n".join(lines),
        )
        return True

    if control.action == "recap":
        return await _recap(app, event, control.name)

    rows = await _resolve(app, control.name)
    if not rows and any(word in control.name.lower() for word in MODEL_WORDS):
        # «با گراک حرف نزن» is about the model, not a contact
        return False
    if not rows:
        await app.reply(
            event,
            f"کسی با نام «{control.name}» پیدا نکردم. کمی دقیق‌تر بنویس یا `/chats` را ببین.",
        )
        return True
    if len(rows) > 1:
        await app.reply(event, f"چند نفر پیدا شدند: {_who(rows)}. کدام را می‌گویی؟")
        return True
    profile = rows[0]
    chat_id = int(profile["chat_id"])
    title = str(profile.get("title") or profile.get("username") or chat_id)

    if control.action == "mute":
        await app.db.set_profile_mode(chat_id, "off")
        await app.reply(event, f"باشه، با **{title}** حرف نمی‌زنم و فقط پیام‌هایش را ذخیره می‌کنم.")
        return True
    if control.action == "unmute":
        await app.db.set_profile_mode(chat_id, "auto")
        await app.reply(event, f"باشه، از این به بعد خودم جواب **{title}** را می‌دهم.")
        return True
    if control.action == "autoreply":
        if not control.text:
            await app.reply(event, "متن جواب را هم بگو.")
            return True
        await app.db.set_setting(f"autoreply:{chat_id}", control.text[:1500])
        await app.db.set_profile_mode(chat_id, "auto")
        await app.reply(
            event,
            f"ثبت شد. هر بار **{title}** پیام بدهد، همین را می‌فرستم:\n\n{control.text[:400]}",
        )
        return True
    if control.action == "clear":
        await app.db.set_setting(f"autoreply:{chat_id}", "")
        await app.reply(
            event,
            f"پاک شد. از این به بعد جواب **{title}** را خودم می‌سازم.",
        )
        return True
    return False


def _clock(stamp: float, tz_name: str = "Asia/Tehran") -> str:
    return datetime.fromtimestamp(stamp, tzinfo(tz_name)).strftime("%H:%M")


ROLE_LABEL = {"user": "او", "assistant": "من", "owner": "پوریا"}


async def _recap_target(app: Any, name: str) -> dict[str, Any] | None:
    if name:
        rows = await _resolve(app, name)
        if len(rows) == 1:
            return rows[0]
        if len(rows) > 1:
            return None
        # the name may be the owner's shorthand; try a loose match
        rows = await app.db.find_profiles(name.strip(), limit=3)
        return rows[0] if len(rows) == 1 else None
    focus = (await app.db.get_setting("focus_chat") or "").strip()
    if focus.isdigit():
        profile = await app.db.profile(int(focus))
        if profile:
            return profile
    rows = await app.db.recent_owner_chats(time.time() - 24 * 3600, limit=1)
    if rows:
        profile = await app.db.profile(int(rows[0]["chat_id"]))
        if profile:
            return profile
    recent = await app.db.recent_profiles(1)
    return recent[0] if recent else None


async def _recap(app: Any, event: Any, name: str) -> bool:
    """Show the real transcript instead of letting the model guess."""
    profile = await _recap_target(app, name)
    if profile is None:
        await app.reply(
            event,
            "با این نام چند نفر جور درمی‌آیند یا کسی را پیدا نکردم؛ "
            "دقیق‌تر بنویس یا `/chats` را ببین.",
        )
        return True
    chat_id = int(profile["chat_id"])
    title = str(profile.get("title") or profile.get("username") or chat_id)
    rows = await app.db.recent_messages(chat_id, 14)
    if not rows:
        await app.reply(event, f"با **{title}** هنوز پیامی رد و بدل نشده.")
        return True
    cfg = getattr(app, "cfg", None)
    tz_name = getattr(cfg, "timezone", "") or "Asia/Tehran"
    lines = [
        f"{_clock(float(row['created_at']), tz_name)} {ROLE_LABEL.get(str(row['role']), row['role'])}: "
        f"{str(row['text']).strip()[:300]}"
        for row in rows
    ]
    await app.reply(
        event,
        f"آخرین پیام‌ها با **{title}**:\n" + "\n".join(lines),
    )
    await app.db.set_setting("focus_chat", str(chat_id))
    return True


async def canned_reply(db: Any, chat_id: int) -> str:
    """The fixed sentence the owner set for this contact, if any."""
    return (await db.get_setting(f"autoreply:{chat_id}") or "").strip()


async def contacts_context(app: Any) -> str:
    """A compact picture of the owner's contacts for the saved-chat prompt."""
    lines: list[str] = []
    recent = await app.db.recent_profiles(6)
    if recent:
        names = "، ".join(
            f"{row.get('title') or row.get('username') or row.get('chat_id')}"
            f" ({int(row.get('msg_count') or 0)} پیام)"
            for row in recent
        )
        lines.append(f"مخاطبین اخیر پوریا: {names}")
    present = await app.db.recent_owner_chats(time.time() - 45 * 60)
    if present:
        names = "، ".join(
            str(row.get("title") or row.get("username") or row.get("chat_id"))
            for row in present[:6]
        )
        lines.append(
            "پوریا همین الان در این چت‌ها خودش حاضر است و تو آنجا ساکت می‌مانی: "
            f"{names}"
        )
    muted = await app.db.profiles_by_mode("off")
    if muted:
        names = "، ".join(
            str(row.get("title") or row.get("username") or row.get("chat_id"))
            for row in muted[:10]
        )
        lines.append(f"این‌ها را ساکت کرده‌ای و جوابشان را نمی‌دهی: {names}")
    fixed: list[str] = []
    for row in await app.db.profiles_by_mode("auto", limit=30):
        chat_id = int(row.get("chat_id") or 0)
        text = await canned_reply(app.db, chat_id)
        if text:
            title = str(row.get("title") or row.get("username") or chat_id)
            fixed.append(f"{title} → «{text[:120]}»")
    if fixed:
        lines.append("جواب ثابت برای این‌ها گذاشته‌ای:\n" + "\n".join(fixed[:8]))
    if not lines:
        return (
            "\nوضعیت مخاطبین: هنوز هیچ تماس ثبت‌شده یا ساکت‌شده‌ای نیست. "
            "اگر پرسید با کی حرف زده، با ابزار list_contacts چک کن؛ "
            "هرگز نگو به چت‌های دیگرش دسترسی نداری."
        )
    return (
        "\nوضعیت مخاطبین (خودکار، لازم نیست از او بپرسی):\n"
        + "\n".join(lines)
        + "\nمی‌توانی با جمله‌ی عادی این‌ها را عوض کنی: «با مامان حرف نزن»، "
        "«از این به بعد جواب مامان رو خودت بده»، "
        "«اگه مامان پیام داد بگو پوریا درگیره، بعدا جواب می‌ده»، «الان با کی حرف می‌زنم؟»"
        " برای دیدن جزئیات بیشتر از ابزار list_contacts و read_contact استفاده کن."
    )
