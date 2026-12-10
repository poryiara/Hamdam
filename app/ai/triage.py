"""Decide what to do with a change request written in plain Persian.

The owner should not have to remember commands. When he asks for a change
in normal words, this module picks one of three doors:

* self  -> small, local change: the bot edits it through the /dev pipeline
* relay -> larger or risky change: queued for the senior coder (outside)
* ask   -> the request is vague: the bot asks one clarifying question
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ..utils import extract_json

ACTIONS = {"self", "relay", "ask"}

# If the owner names the senior coder, there is nothing to classify.
RELAY_HINTS = (
    "اوپن کد",
    "اوپنکد",
    "اپن کد",
    "open code",
    "opencode",
    "open-code",
    "برنامه نویس",
    "برنامه‌نویس",
    "برنامهنویس",
    "بسپار",
    "بفرست برای",
    "بفرستش برای",
    "به اوپن",
)

CANCEL_HINTS = ("ولش کن", "بیخیال", "بی‌خیال", "لغو کن", "نمیخوام", "نمی‌خواهم")

# Verbs that turn "mentioning the coder" into an actual hand-off.
RELAY_ACTIONS = ("بفرست", "بسپار", "بده", "انجام بده", "پیاده کن", "بنویس", "بساز")


# Words that strongly suggest "change the product", not "chat with me".
_CHANGE_WORDS = (
    "اضافه کن",
    "اضافه کنی",
    "حذف کن",
    "حذف کنی",
    "تغییر بده",
    "عوض کن",
    "درست کن",
    "فیکس کن",
    "بساز",
    "بسازش",
    "بنویس",
    "نصب کن",
    "بزار",
    "بذار",
    "بده بهش",
    "قابلیت",
    "دکمه",
    "باگ",
    "خطا میده",
    "کار نمیکنه",
    "کار نمی‌کند",
    "ریفکتور",
    "بهینه",
    "پنل",
    "تنظیماتش",
    "دستورش",
)
_CODE_WORDS = (
    "کد",
    "کدنویسی",
    "ربات",
    "همدم",
    "برنامه",
    "فایل",
    "تابع",
    "دیتابیس",
    "دیتابیس",
    "api",
    "اپی",
    "تلگرام",
    "گیت‌هاب",
    "گیت هاب",
    "ورک‌فلو",
    "اکشن",
    "لاگ",
)

SYSTEM = """تو «مدیر فنی» ربات همدم هستی. پوریا در Saved Messages با زبان عادی
دستور تغییر محصول می‌دهد، بدون اسلش. باید تصمیم بگیری کار را چه کسی انجام دهد.

سه گزینه:
- self: تغییر کوچک و روشن که یک مدل برنامه‌نویس همان لحظه می‌تواند در ۱ تا ۳ فایل
  انجام دهد و تست‌ها هم سریع جواب می‌دهند. مثال: تغییر متن، اضافه‌کردن یک تنظیم،
  یک دکمه، اصلاح یک شرط، تغییر عدد پیش‌فرض.
- relay: کار بزرگ، چندفایلی، معماری‌ای، حساس یا پرریسک که باید با دقت و بازبینی
  نوشته شود. مثال: بازنویسی مسیریابی مدل‌ها، تغییر ساختار حافظه، افزودن یک سرویس
  جدید، تعمیر باگی که جای نامعلومی دارد، هر چیزی که «چند جا» را دست می‌زند.
- ask: فقط وقتی دستور واقعاً مبهم است و نمی‌فهمی چه رفتاری می‌خواهد؛ یک سوال
  کوتاه و دقیق درباره‌ی *رفتار* بپرس. برای دستور روشن، ask نده.
  هرگز درباره‌ی «این کار را چه کسی انجام بدهد» سوال نکن؛ این تصمیم با توست.

قواعد تصمیم:
- اگر دستور دو کار جدا دارد یا بیش از سه فایل را درگیر می‌کند: relay.
- اگر ریسک از کار افتادن ربات یا از دست رفتن حافظه دارد: relay.
- اگر فقط ظاهر، متن، یک عدد یا یک رفتار کوچک است: self.
- اگر جمله به سوال شبیه است نه دستور: ask با سوال «دقیقاً چه رفتاری می‌خواهی؟».
- اگر بین self و relay شک داری: relay.
- اگر اسم «اوپن کد» یا «برنامه‌نویس» آمده: همیشه relay، حتی اگر جمله کوتاه باشد.

فقط JSON بده، بدون توضیح اضافه:
{"action":"self|relay|ask","question":"سوال کوتاه فارسی فقط برای ask","summary":"یک جمله فارسی درباره فهم تو از خواسته"}
"""


@dataclass(slots=True)
class Triage:
    action: str
    summary: str = ""
    question: str = ""

    @property
    def valid(self) -> bool:
        return self.action in ACTIONS


def is_question(text: str) -> bool:
    low = (text or "").strip().lower()
    if not low:
        return False
    if "؟" in low or "?" in low:
        return True
    return low.startswith(
        ("آیا", "مگه", "مگر", "چرا", "چطور", "چگونه", "کجا", "چند", "الان ", "تو ")
    )


def wants_relay(text: str) -> bool:
    low = (text or "").lower()
    mention = any(hint in low for hint in RELAY_HINTS)
    action = any(verb in low for verb in RELAY_ACTIONS)
    return mention and action


def wants_cancel(text: str) -> bool:
    low = (text or "").strip().lower()
    return any(hint in low for hint in CANCEL_HINTS)


def looks_like_change_request(text: str) -> bool:
    """Cheap gate so everyday chat never reaches the classifier."""
    low = (text or "").lower().strip()
    if len(low) < 8 or len(low) > 1500:
        return False
    if low.startswith("/"):
        return False
    if wants_relay(low):
        return True
    if is_question(low) and not any(w in low for w in _CHANGE_WORDS):
        # «شمارش معکوس لایو داری؟» is chat, not a work order
        return False
    change = any(w in low for w in _CHANGE_WORDS)
    code = any(w in low for w in _CODE_WORDS)
    if change and (code or len(low) < 90):
        return True
    if code and any(v in low for v in ("روشن", "خاموش", "فعال", "غیرفعال")) and change:
        return True
    return False


async def classify(llm: Any, instruction: str) -> Triage:
    if wants_relay(instruction):
        return Triage("relay", summary="سپردن به برنامه‌نویس ارشد")
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": f"دستور پوریا:\n{instruction[:3000]}"},
    ]
    try:
        result = await llm.chat(
            messages,
            temperature=0.1,
            max_tokens=300,
            max_tool_rounds=0,
        )
    except Exception:  # noqa: BLE001 - a failed classifier must not block chat
        return Triage("ask", question="دقیقاً چه تغییری می‌خواهی و کجای ربات؟")
    data = extract_json(result.text or "")
    action = str(data.get("action") or "").strip().lower()
    if action not in ACTIONS:
        # second chance: look for the bare word
        match = re.search(r"\b(self|relay|ask)\b", (result.text or "").lower())
        action = match.group(1) if match else ""
    if action not in ACTIONS:
        return Triage("ask", question="دقیقاً چه تغییری می‌خواهی و کجای ربات؟")
    return Triage(
        action=action,
        summary=str(data.get("summary") or "").strip()[:400],
        question=str(data.get("question") or "").strip()[:500],
    )
