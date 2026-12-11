"""Small helpers: time parsing, text splitting, delays, JSON extraction."""
from __future__ import annotations

import asyncio
import json
import random
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

TEHRAN_FALLBACK = timezone(timedelta(hours=3, minutes=30))


def tzinfo(name: str):
    try:
        return ZoneInfo(name)
    except Exception:
        return TEHRAN_FALLBACK


def now_str(tz_name: str = "Asia/Tehran") -> str:
    return datetime.now(tzinfo(tz_name)).strftime("%Y-%m-%d %H:%M (%A)")


BAD_REFERRAL = (
    "خودش جواب",
    "بهش می‌گم",
    "بهش گفتم",
    "بگو بهش",
    "بهش بگو",
    "به او می‌گم",
    "به ایشون می‌گم",
    "تکالیف رو بهش",
    "خودت جواب",
    "خودت بده",
    "خودت پیگیری",
    "به خودش بگو",
    "باید جوابشو خودت",
)


import re

SIGNATURE_MARK = "همدم (ربات دستیار پوریا)"


_BARE_NAME_RE = re.compile(r"^[\s\u200f🤖]*همدم[.!،]?\s*$")
_SIG_FRAGMENT_RE = re.compile(r"همدم\s*\(ربات دستیار")
_TRAILING_SIG_RE = re.compile(r"\s*🤖\s*همدم(?:\s*\([^)\n]*\)?)?\s*$")


def strip_signature(text: str) -> str:
    """Drop every line that is just the bot's footer, keeping the rest."""
    kept = [
        line
        for line in (text or "").splitlines()
        if SIGNATURE_MARK not in line
        and "ساخته‌شده توسط پوریا" not in line
        and not _SIG_FRAGMENT_RE.search(line)
        and not _BARE_NAME_RE.match(line)
    ]
    text = "\n".join(kept).strip()
    # a half-written footer at the very end (often without its closing paren)
    text = _TRAILING_SIG_RE.sub("", text).strip()
    return text


_THINK_BLOCK_RE = re.compile(r"<think(?:ing)?\b[^>]*>.*?</think(?:ing)?\b[^>]*>", re.I | re.S)
_THINK_CLOSE_RE = re.compile(r"</think(?:ing)?\b[^>\n]*>?", re.I)
_THINK_OPEN_RE = re.compile(r"<think(?:ing)?\b[^>]*>?", re.I)


def strip_reasoning(text: str) -> str:
    """Remove leaked chain-of-thought tags from a model answer.

    A reasoning model sometimes spills its closing tag into the reply and then
    starts the real answer again. When that happens, everything after the last
    closing tag is the answer; before it is a half-written draft.
    """
    raw = text or ""
    raw = _THINK_BLOCK_RE.sub("\n", raw)
    if _THINK_CLOSE_RE.search(raw):
        raw = _THINK_CLOSE_RE.split(raw)[-1]
    raw = _THINK_OPEN_RE.sub("", raw)
    return raw.strip()


def dedupe_blocks(text: str, min_len: int = 60) -> str:
    """Drop a long paragraph that repeats an earlier one almost word for word."""
    import difflib

    blocks = [p.strip() for p in re.split(r"\n\s*\n", text or "") if p.strip()]
    if len(blocks) < 2:
        return (text or "").strip()
    kept: list[str] = []
    for block in blocks:
        norm = " ".join(block.split())
        duplicate = False
        for index, old in enumerate(kept):
            other = " ".join(old.split())
            if norm == other:
                duplicate = True
                break
            if len(norm) < min_len or len(other) < min_len:
                continue
            if norm in other or other in norm:
                duplicate = True
            else:
                ratio = difflib.SequenceMatcher(None, norm, other).ratio()
                duplicate = ratio > 0.88
            if duplicate:
                if len(norm) > len(other):
                    kept[index] = block
                break
        if not duplicate:
            kept.append(block)
    return "\n\n".join(kept).strip()


def scrub_referral(text: str) -> str:
    """Drop the sentences that promise the owner will answer instead.

    The model copies these from old history even though the prompt forbids
    them, so both new replies and stored history are cleaned.
    """
    import re

    parts = re.split(r"(?<=[.!?؟\n])\s*", text or "")
    kept = [
        part
        for part in parts
        if part.strip() and not any(bad in part for bad in BAD_REFERRAL)
    ]
    return " ".join(kept).strip()


def fmt_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes, sec = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m" if sec == 0 else f"{minutes}m {sec}s"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h" if minutes == 0 else f"{hours}h {minutes}m"
    days, hours = divmod(hours, 24)
    return f"{days}d {hours}h"


_NUM_WORDS = {
    "نیم": 0.5,
    "یک": 1,
    "یه": 1,
    "دو": 2,
    "سه": 3,
    "چهار": 4,
    "پنج": 5,
    "شش": 6,
    "شیش": 6,
    "هفت": 7,
    "هشت": 8,
    "نه": 9,
    "ده": 10,
    "پانزده": 15,
    "بیست": 20,
    "سی": 30,
    "چهل": 40,
    "پنجاه": 50,
    "یک ساعت": 60,
    "دو ساعت": 120,
    "سه ساعت": 180,
}


_UNIT_FACTORS = {
    "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1, "ثانیه": 1,
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60, "دقیقه": 60,
    "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600, "ساعت": 3600,
    "d": 86400, "day": 86400, "days": 86400, "روز": 86400,
}


def _factor(unit: str) -> int:
    return _UNIT_FACTORS.get((unit or "m").lower(), 60)


def _to_number(raw: str) -> float | None:
    raw = raw.strip()
    if raw in _NUM_WORDS:
        return _NUM_WORDS[raw]
    try:
        return float(raw.replace("٫", "."))
    except ValueError:
        return None


def parse_when(text: str, *, tz_name: str = "Asia/Tehran") -> float | None:
    """Understands: 'in 10m', '10 دقیقه دیگه', 'at 18:30', 'tomorrow 9:00', ISO date.

    Returns an epoch timestamp or None.
    """
    raw = (text or "").strip().lower()
    if not raw:
        return None
    now = datetime.now(tzinfo(tz_name))

    iso = raw.replace("z", "+00:00")
    try:
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tzinfo(tz_name))
        return dt.timestamp()
    except ValueError:
        pass

    bare = re.fullmatch(
        r"\s*([0-9]+(?:[.,][0-9]+)?)\s*(s|sec|secs|second|seconds|ثانیه|الان|"
        r"m|min|mins|minute|minutes|دقیقه|h|hr|hrs|hour|hours|ساعت|d|day|days|روز)\s*",
        raw,
    )
    if bare:
        amount = _to_number(bare.group(1)) or 1.0
        return (now + timedelta(seconds=amount * _factor(bare.group(2)))).timestamp()

    m = re.search(
        r"(?:in|after|بعد از|تا)\s*([0-9]+(?:[.,][0-9]+)?|[آ-ی]+)\s*"
        r"(s|sec|secs|second|seconds|ثانیه|m|min|mins|minute|minutes|دقیقه|دقیقه|"
        r"h|hr|hrs|hour|hours|ساعت|d|day|days|روز)"
        r"|([0-9]+)\s*(ثانیه|دقیقه|دقیقه|ساعت|روز)\s*(?:دیگه|بعد|بعدا)",
        raw,
    )
    if m:
        amount_raw = m.group(1) or m.group(3) or "1"
        unit = (m.group(2) or m.group(4) or "m").lower()
        amount = _to_number(amount_raw)
        if amount is None:
            amount = 1.0
        return (now + timedelta(seconds=amount * _factor(unit))).timestamp()

    m = re.search(r"(?:at|ساعت|برای)\s*(\d{1,2})[:.](\d{2})", raw)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2))
        if 0 <= hour < 24 and 0 <= minute < 60:
            target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if target <= now:
                target += timedelta(days=1)
            return target.timestamp()

    if "فردا" in raw or "tomorrow" in raw:
        m = re.search(r"(\d{1,2})[:.](\d{2})", raw)
        hour, minute = (int(m.group(1)), int(m.group(2))) if m else (9, 0)
        target = (now + timedelta(days=1)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        return target.timestamp()

    return None


def human_delay(lo: float, hi: float, length: int = 0) -> float:
    """A natural-looking pause before replying, longer for longer messages."""
    base = random.uniform(lo, hi)
    extra = min(3.5, length / 90.0)
    return round(base + extra, 2)


def extract_json(text: str) -> dict[str, Any]:
    """Pull the first JSON object out of a model answer."""
    if not text:
        return {}
    cleaned = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.S)
    if fenced:
        cleaned = fenced.group(1)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end <= start:
        return {}
    candidate = cleaned[start : end + 1]
    for attempt in (candidate, re.sub(r",\s*([}\]])", r"\1", candidate)):
        try:
            parsed = json.loads(attempt)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            continue
    return {}


def split_text(text: str, limit: int = 3900) -> list[str]:
    """Split a long plain text on paragraph / line / space boundaries."""
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    remaining = text
    while len(remaining) > limit:
        window = remaining[:limit]
        cut = window.rfind("\n\n")
        if cut < limit // 2:
            cut = window.rfind("\n")
        if cut < limit // 2:
            cut = window.rfind(" ")
        if cut <= 0:
            cut = limit
        chunks.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
    if remaining:
        chunks.append(remaining)
    return chunks


def truncate(text: str, limit: int = 3500) -> str:
    text = text or ""
    return text if len(text) <= limit else text[: limit - 1] + "…"


def chunk_markdown(text: str, limit: int = 3800) -> list[str]:
    """Split markdown while keeping fenced code blocks intact where possible."""
    if len(text) <= limit:
        return [text]
    parts: list[str] = []
    current = ""
    in_fence = False
    for line in (text or "").splitlines(keepends=True):
        fence = line.lstrip().startswith("```")
        if len(current) + len(line) > limit and current:
            parts.append(current)
            current = ""
            if in_fence:
                # close and reopen the fence so each chunk stays valid
                parts[-1] += "```\n"
                current = "```\n"
        current += line
        if fence:
            in_fence = not in_fence
    if current.strip():
        parts.append(current)
    return parts


async def gather_with_timeout(*coros, timeout: float = 30.0):
    return await asyncio.wait_for(asyncio.gather(*coros, return_exceptions=True), timeout=timeout)


def short_number(value: int) -> str:
    for suffix, scale in (("B", 1_000_000_000), ("M", 1_000_000), ("K", 1_000)):
        if abs(value) >= scale:
            return f"{value / scale:.1f}{suffix}"
    return str(value)
