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
RESUME_WORDS = ("پاز", "pause")
RESUME_ACTIONS = (
    "در بیار",
    "درش بیار",
    "بیارش",
    "بردار",
    "خاموش",
    "خارج",
    "نکن",
    "بردارش",
)
ANSWER_WITH = re.compile(
    r"(?:^|\s)با\s+(?P<name>.+?)\s+(?:صحبت|حرف)\s*(?:کن|بزن)"
)
ANSWER_REPLY = re.compile(
    r"(?:^|\s)(?:جواب|پاسخ)\s+(?P<name>.+?)\s+(?:رو|را)\s+(?:بده|بفرست)"
)
ANSWER_HIM = re.compile(
    r"(?:با(?:هاش|ش)|باهاش|به(?:هاش|ش))\s+(?:صحبت|حرف)\s*(?:کن|بزن)"
)
ACTIVE_BARE = re.compile(
    r"^(?:نه\s+)?(?:دیگه\s+)?(?:ساکت\s+نباش|ساکتش?\s+نکن|"
    r"(?:جواب|پاسخ)\s+(?:بده|بدهش)|پیام\s+بده)(?:\s+دیگه)?\s*[.!]?$"
)
ANSWER_BARE = re.compile(
    r"^(?:خب\s+)?(?:جواب|پاسخ)(?:ش)?\s+(?:رو|را)\s+(?:بده|بفرست)"
)
RECAP_BARE = re.compile(
    r"^(?:خب\s+|پس\s+)?(?:چی|چیا)\s+(?:گفتی|گفت|جواب دادی|نوشتی)\s*[؟?]?$"
)
MODEL_WORDS = ("گراک", "گروک", "قروک", "جمینای", "جمنای", "جیمینای", "gemini", "groq", "مدل", "qwen", "کوئن")

# Anything that belongs to the owner alone never gets discussed outside Saved Messages.
PRIVATE_RE = re.compile(
    r"(\u06a9\u06cc\s*(?:\u062d\u0631\u0641|\u0635\u062d\u0628\u062a)|"          # کی حرف / کی صحبت
    r"\u0686\u06cc\s*(?:\u06af\u0641\u062a\u06cc|\u06af\u0641\u062a)|"             # چی گفتی
    r"\u0622\u062e\u0631\u06cc\u0646\s*(?:\u0628\u0627\u0631|\u067e\u06cc\u0627\u0645)|"
    r"\u0645\u062e\u0627\u0637\u0628|"                                                   # مخاطب
    r"\u0686\u062a\s*(?:\u0647\u0627|\u0647\u0627\u0645|\u0647\u0627\u06cc\u062a|\u0647\u0627\u062a)|"
    r"\u0633\u0648\u0631\u0633|\u067e\u0631\u0627\u0645\u067e\u062a|\u062a\u0648\u06a9\u0646|"
    r"\u062f\u06cc\u062a\u0627\u0628\u06cc\u0633|\u062f\u06cc\u062a\u0627\s*\u0628\u06cc\u0633|"
    r"\u0631\u06cc\s*\u0627\u0633\u062a\u0627\u0631\u062a|\u0631\u06cc\u0633\u062a\u0627\u0631\u062a|\u0644\u0627\u06af|"
    r"\u062c\u0645\u06cc\u0646\u0627\u06cc|\u062c\u0645\u0646\u0627\u06cc|\u062c\u06cc\u0645\u06cc\u0646\u0627\u06cc|"
    r"gemini|groq|qwen|\u06af\u0631\u0627\u06a9|\u06af\u0631\u0648\u06a9|\u06a9\u0648\u0626\u0646|"
    r"\u06af\u06cc\u062a\s*\u0647\u0627\u0628|github|"
    r"\u062a\u0646\u0638\u06cc\u0645\u0627\u062a(?:\u062a|\u0634|\u0631\u0628\u0627\u062a)?|"
    r"\u06a9\u062f(?:\u0634|\u062a|\u0645)?\s*(?:\u0631\u0648|\u0631\u0627)\s*"
    r"(?:\u062a\u063a\u06cc\u06cc\u0631|\u0639\u0648\u0636|\u0628\u0641\u0631\u0633\u062a|\u0628\u0646\u0648\u06cc\u0633|\u062f\u0631\u0633\u062a)|"
    r"(?:\u06a9\u062f|\u0631\u0628\u0627\u062a|\u0628\u0631\u0646\u0627\u0645\u0647)\s*(?:\u0631\u0648|\u0631\u0627)\s*"
    r"(?:\u062a\u063a\u06cc\u06cc\u0631|\u0639\u0648\u0636|\u062f\u0631\u0633\u062a)|"
    r"\u0645\u062f\u0644(?:\u0634|\u062a|\u0631\u0628\u0627\u062a)?\s*(?:\u0631\u0648|\u0631\u0627)?\s*"
    r"(?:\u0639\u0648\u0636|\u062a\u063a\u06cc\u06cc\u0631|\u06a9\u0646)|"
    r"\u062a\u063a\u06cc\u06cc\u0631\s*(?:\u0628\u062f\u0647|\u0628\u062f\u06cc|\u06a9\u0646|\u0628\u062f\u0647\u06cc)|"
    r"مدل(?:ت|ت\s*چیه|\s*تو|\s*خودت|\s*فعلی|\s*الان)|"
    r"چه\s*مدلی\s*(?:هستی|هستید)|سهمی(?:ه|ت|ش|م|تون|شون)|"
    r"کوتا|quota|لیمیت|rate\s*limit)"
)

WHY_RE = re.compile(
    r"چرا\s+(?:به\s+|با\s+)?(?P<name>[^\s،؟?!]+(?:\s+[^\s،؟?!]+)?)?\s*"
    r"(?:جواب|پاسخ|پیام)\s*(?:ندادی|نداد|نمی\s*دهی|نمی\s*دی|نرفته|نرفت)"
)
SOURCE_RE = re.compile(r"(?:سورس|\u06a9\u062f\s*(?:\u0631\u0628\u0627\u062a|\u0634|\u062a)?\s*"
                       r"(?:\u0631\u0648|\u0631\u0627)?\s*(?:\u0628\u0641\u0631\u0633\u062a|\u0646\u0634\u0648\u0646|\u0628\u0628\u06cc\u0646))")
LOGS_RE = re.compile(r"\u0644\u0627\u06af|\blog\b")
MODELS_RE = re.compile(
    r"(?:چند|چه)\s*(?:تا\s*)?مدل"
    r"|مدل\s*(?:ها|‌ها|های|‌های)"
    r"|بین\s+مدل"
    r"|کدوم\s+مدل"
    r"|(?:چند|چه)\s*(?:تا\s*)?(?:مدل|مغز)\s+(?:داری|هست)"
    r"|مدل\s*(?:رو|را)\s*(?:عوض|تغییر)\s*کن"
    r"|مدل\s*(?:اصلی|اول|دوم|قبلی)?\s*(?:چیه|چیست|چی\s*هست|کدام|کدوم)"
    r"|(?:با|روی)\s*(?:چه|کدام|کدوم)\s*مدلی"
    r"|(?:چه|کدام|کدوم)\s*مدلی"
    r"|الان\s*با\s*چی"
    r"|مدل(?:ت|ت\s*چیه|\s*تو|\s*خودت|\s*فعلی|\s*الان)"
    r"|چه\s*مدلی\s*(?:هستی|هستید|داری)"
    r"|جی\s*پی\s*تی|جی‌پی‌تی|gpt|chatgpt|اوپن\s*ای\s*ای|openai"
)
CONNECTION_WORDS = ("در ارتباطی", "در ارتباط هستی", "وصل هستی", "داره حرف می‌زنه", "دارد حرف می‌زند")

PRIVATE_REFUSAL = (
    "این موضوع خصوصی صاحب حسابه و اجازه ندارم درباره‌اش حرف بزنم. "
    "اگر پیامی برای پوریا داری، بفرست تا جوابش را برات بیاورم."
)


def is_private_question(text: str) -> bool:
    """True for owner-only topics that must never be discussed in a DM or group."""
    low = (text or "").lower().replace("\u200c", "")
    return bool(PRIVATE_RE.search(low))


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
    if "اوپن کد" in low or "open code" in low or "بسپار" in text:
        # «این را برای اوپن کد بفرست» یک درخواست تغییر است، نه دیدن سورس
        return None
    match = WHY_RE.search(text)
    if match:
        return Control("why", (match.group("name") or "").strip())
    if MODELS_RE.search(text):
        return Control("models")
    if SOURCE_RE.search(low):
        return Control("source")
    if LOGS_RE.search(low):
        return Control("logs")
    if any(word in low for word in CONNECTION_WORDS):
        return Control("connection")
    if any(word in low for word in RESUME_WORDS) and any(
        word in low for word in RESUME_ACTIONS
    ):
        return Control("resume")
    match = ANSWER_WITH.search(text) or ANSWER_REPLY.search(text)
    if match:
        return Control("answer", match.group("name").strip())
    if ANSWER_BARE.match(text) or ANSWER_HIM.search(text):
        return Control("answer")
    if ACTIVE_BARE.match(text):
        return Control("activate")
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
    if control.action == "answer":
        return await answer_contact(app, event, control.name)
    if control.action == "resume":
        return await resume_contact(app, event)
    if control.action == "activate":
        return await activate_contact(app, event)
    if control.action == "why":
        return await explain_silence(app, event, control.name)
    if control.action == "models":
        return await show_models(app, event)
    if control.action == "source":
        return await show_source(app, event)
    if control.action == "logs":
        return await show_logs(app, event)
    if control.action == "connection":
        return await explain_connection(app, event)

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
    from ..utils import strip_signature
    lines: list[str] = []
    for row in rows:
        body = strip_signature(str(row["text"])).strip()
        if not body:
            continue
        lines.append(
            f"{_clock(float(row['created_at']), tz_name)} "
            f"{ROLE_LABEL.get(str(row['role']), row['role'])}: {body[:300]}"
        )
    await app.reply(
        event,
        f"آخرین پیام‌ها با **{title}**:\n" + "\n".join(lines),
    )
    await app.db.set_setting("focus_chat", str(chat_id))
    return True


async def _pick_contact(app: Any, name: str) -> tuple[dict[str, Any] | None, str]:
    """Return (profile, error). Without a name, use the chat in focus."""
    if name:
        rows = await _resolve(app, name)
        if len(rows) == 1:
            return rows[0], ""
        if len(rows) > 1:
            return None, f"چند نفر با این نام جور شدند: {_who(rows)}. کدام را می‌گویی؟"
        return None, f"کسی با نام «{name}» پیدا نکردم."
    focus = (await app.db.get_setting("focus_chat") or "").strip()
    if focus.isdigit():
        profile = await app.db.profile(int(focus))
        if profile:
            return profile, ""
    recent = await app.db.recent_profiles(1)
    if recent:
        return recent[0], ""
    return None, "هنوز مخاطبی ثبت نشده."


async def explain_connection(app: Any, event: Any) -> bool:
    """He asks whether the bot is really talking to someone. Answer with facts."""
    await app.reply(
        event,
        "نه، من با هیچ‌کس «در ارتباط» نیستم. من پیام‌های دایرکت‌هایت را می‌بینم و "
        "برایشان جواب می‌نویسم؛ نه تماس زنده‌ای دارم و نه می‌توانم الان کسی را "
        "پیدا کنم. اگر جوابی رفته باشد، در همین چت کپی‌اش را برایت فرستاده‌ام.",
    )
    return True


async def show_models(app: Any, event: Any) -> bool:
    """List the real models instead of letting the model guess about itself."""
    lines: list[str] = []
    primary = getattr(app.llm, "primary", None) or app.llm
    model = getattr(primary, "model", "") or getattr(app.llm, "model", "—")
    used = (
        getattr(app.llm, "last_model_used", "")
        or getattr(primary, "last_model", "")
        or model
    )
    lines.append(f"- **آخرین جواب با:** {used}")
    lines.append(f"- **مدل اصلی:** {model} (Groq)")
    chain: list[str] = []
    try:
        chain = [m for m in primary._candidates(None) if m != model]  # noqa: SLF001
    except Exception:  # noqa: BLE001
        chain = []
    if chain:
        lines.append("- **مدل‌های پشتیبان:** " + "، ".join(chain))
    second = getattr(app.llm, "secondary", None)
    if second is not None:
        lines.append(f"- **مدل دوم:** {second.model} (مسیر عمیق و جایگزین)")
    forced = getattr(app.llm, "forced_label", "") or ""
    if forced:
        lines.append(f"- **اجباری روی:** {forced}")
    else:
        lines.append("- **حالت:** خودکار، بر اساس نوع پیام")
    reporter = getattr(app.llm, "quota_report", None)
    if callable(reporter):
        lines.append("\n**سهمیه‌ی آخرین درخواست:**\n" + reporter())
    lines.append(
        "\nمی‌توانم بین همین‌ها جابه‌جا شوم: «برو روی اصلی»، «با جمینای حرف بزن»، "
        "«مدل رو خودکار کن»."
    )
    await app.reply(event, "\n".join(lines))
    return True


async def show_source(app: Any, event: Any) -> bool:
    repo = getattr(app.cfg, "gh_repo", "") or "poryiara/hamdam"
    await app.reply(
        event,
        f"کد ربات روی گیت‌هاب است: `{repo}`. هر تغییری می‌خواهی، همان را فارسی بگو؛ "
        "یا خودم انجام می‌دهم یا برای برنامه‌نویس می‌فرستم. برای دیدن لاگ زنده بگو «لاگ».",
    )
    return True


async def show_logs(app: Any, event: Any) -> bool:
    from . import dev

    await dev.cmd_logs(app, event, "30")
    return True


async def explain_silence(app: Any, event: Any, name: str = "") -> bool:
    """Real reason for a silent chat: muted, paused, limit, or nothing pending."""
    profile, error = await _pick_contact(app, name)
    if profile is None:
        await app.reply(event, error)
        return True
    chat_id = int(profile["chat_id"])
    title = str(profile.get("title") or profile.get("username") or chat_id)
    mode = str(profile.get("mode") or "") or "پیش‌فرض"
    lines = [f"وضعیت **{title}**:"]
    lines.append(f"- حالت: {mode}")
    lines.append(
        "- پاز صاحب حساب: "
        + ("برداشته شده" if (await app.db.get_setting(f"no_pause:{chat_id}")) == "1" else "فعال")
    )
    rows = await app.db.recent_messages(chat_id, 20)
    pending = False
    last_user_id = 0
    for row in rows:
        if str(row.get("role")) == "user":
            last_user_id = int(row.get("id") or 0)
    for row in rows:
        if str(row.get("role")) == "assistant" and int(row.get("id") or 0) > last_user_id:
            pending = True
    lines.append("- آخرین پیام او: " + ("بی‌جواب مانده" if pending else "جواب داده شده یا چیزی نیست"))
    muted = mode == "off"
    if muted:
        lines.append("دلیل سکوت: خودت ساکتش کرده‌ای. بگو «نه دیگه ساکت نباش» تا آزاد شود.")
    elif pending:
        lines.append("دلیل سکوت: پاز یا محدودیت نرخ. بگو «جوابش رو بده» تا همین حالا جواب برود.")
    else:
        lines.append("دلیلی برای سکوت نیست؛ پیام تازه‌ای نرسیده.")
    await app.reply(event, "\n".join(lines))
    return True


async def activate_contact(app: Any, event: Any) -> bool:
    """«نه دیگه ساکت نباش»: bring the focused contact back to auto, no pause."""
    profile, error = await _pick_contact(app, "")
    if profile is None:
        await app.reply(event, error)
        return True
    chat_id = int(profile["chat_id"])
    title = str(profile.get("title") or profile.get("username") or chat_id)
    await app.db.set_profile_mode(chat_id, "auto")
    await app.db.set_setting(f"no_pause:{chat_id}", "1")
    await app.db.set_setting("focus_chat", str(chat_id))
    await app.reply(
        event,
        f"باشه، **{title}** دیگر ساکت نیست. از این به بعد پیام‌هایش را جواب می‌دهم "
        "و هر جوابی که رفت، همان لحظه برایت می‌فرستم تا بدانی واقعاً رفته.",
    )
    return True


async def resume_contact(app: Any, event: Any) -> bool:
    """«از پاز درش بیار»: undo the owner-active pause for one contact."""
    profile, error = await _pick_contact(app, "")
    if profile is None:
        await app.reply(event, error)
        return True
    chat_id = int(profile["chat_id"])
    title = str(profile.get("title") or profile.get("username") or chat_id)
    await app.db.set_setting(f"no_pause:{chat_id}", "1")
    await app.db.set_profile_mode(chat_id, "auto")
    await app.db.set_setting("focus_chat", str(chat_id))
    await app.reply(
        event,
        f"باشه، پاز **{title}** برداشته شد. تا وقتی خودت آنجا پیام ندهی، "
        "مستقیم جوابش را می‌دهم.",
    )
    return True


async def answer_contact(app: Any, event: Any, name: str) -> bool:
    """Answer the contact's last unanswered message right now."""
    profile, error = await _pick_contact(app, name)
    if profile is None:
        await app.reply(event, error)
        return True
    chat_id = int(profile["chat_id"])
    title = str(profile.get("title") or profile.get("username") or chat_id)
    rows = await app.db.recent_messages(chat_id, 20)
    last_user = next(
        (row for row in reversed(rows) if str(row.get("role")) == "user"), None
    )
    last_user_id = int((last_user or {}).get("id") or 0)
    if last_user is None:
        await app.reply(event, f"پیامی از **{title}** ثبت نشده.")
        return True
    if any(
        str(row.get("role")) == "assistant"
        and int(row.get("id") or 0) > last_user_id
        for row in rows
    ):
        await app.reply(event, f"پیام بی‌جوابی از **{title}** نیست.")
        return True

    try:
        messages = await app.memory.context_for(chat_id, kind="dm", prompt_kwargs={})
        result = await app.llm.chat(messages)
        body = (result.text or "").strip()
    except Exception as exc:  # noqa: BLE001
        log.warning("manual answer failed for %s: %s", chat_id, exc)
        await app.reply(event, f"ساختن جواب برای **{title}** نشد: {str(exc)[:150]}")
        return True
    if not body:
        await app.reply(event, f"جوابی برای **{title}** ساخته نشد.")
        return True

    from ..utils import scrub_referral
    from .handlers import _strip_self_signature

    body = scrub_referral(_strip_self_signature(body))
    if not body:
        body = "پیامت رو دیدم، جوابش رو برات می‌فرستم."
    if getattr(app.cfg, "dm_bot_notice", False) and getattr(app.cfg, "dm_notice_text", ""):
        body = f"{body}\n\n{app.cfg.dm_notice_text}"
    await app.send(chat_id, body)
    await app.db.add_message(chat_id, "assistant", body)
    await app.db.set_setting("focus_chat", str(chat_id))
    await app.db.set_setting(f"no_pause:{chat_id}", "1")
    app.STATS["answered"] = app.STATS.get("answered", 0) + 1
    await app.reply(event, f"جواب **{title}** را دادم:\n\n{body[:600]}")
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
