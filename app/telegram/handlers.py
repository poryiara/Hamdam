"""Routing and the three conversation pipelines: saved chat, DMs, groups."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

from telethon import Button, events
from telethon.tl.types import Channel, Chat, User

from ..ai.llm import LLMError
from ..ai.tools import Toolbox, ToolContext
from ..utils import dedupe_blocks, human_delay, scrub_referral, strip_reasoning, strip_signature
from . import commands, controls, media

log = logging.getLogger(__name__)


def register(app: Any) -> None:
    async def message_handler(event: Any) -> None:
        await on_message(app, event)

    async def callback_handler(event: Any) -> None:
        await on_callback(app, event)

    app.client.add_event_handler(message_handler, events.NewMessage())
    app.client.add_event_handler(callback_handler, events.CallbackQuery())
    log.info("handlers registered")


# --------------------------------------------------------------------- routing
async def on_message(app: Any, event: Any) -> None:
    try:
        await _route(app, event)
    except Exception as exc:  # noqa: BLE001
        app.STATS["errors"] += 1
        log.exception("handler failed: %s", exc)


async def _route(app: Any, event: Any) -> None:
    message = event.message
    if message is None:
        return
    if getattr(message, "action", None) is not None:  # joins, pins, calls
        return
    chat_id = int(event.chat_id)
    text = (message.message or "").strip()
    own_chat = chat_id == app.owner_id
    recent = time.time() - 600
    try:
        is_recent = message.date.timestamp() >= recent
    except Exception:  # noqa: BLE001
        is_recent = True

    if getattr(message, "out", False):
        if own_chat:
            if app.was_sent_by_me(chat_id, int(message.id), text):
                return
            app.STATS["seen"] += 1
            await handle_saved(app, event)
        elif text and not app.was_sent_by_me(chat_id, int(message.id), text):
            # the owner typed this himself: useful for style learning
            await app.db.add_message(chat_id, "owner", text, int(message.id))
            await app.db.set_setting(f"no_pause:{chat_id}", "")
        return

    if not is_recent:
        return

    if event.is_private:
        app.STATS["seen"] += 1
        await handle_dm(app, event)
    elif event.is_group and app.cfg.group_mode != "off":
        app.STATS["seen"] += 1
        await handle_group(app, event)


# ------------------------------------------------------------- reply context
_REPLY_QUOTE_LIMIT = 500


async def _reply_prefix(app: Any, event: Any, chat_id: int) -> str:
    """The message this one answers, as a short quoted line for the model.

    Without it a reply looks like a brand-new message and the model has no
    idea what "this", "that one" or "its answer" refers to.
    """
    message = getattr(event, "message", None)
    if message is None or not getattr(message, "reply_to", None):
        return ""
    try:
        target = await message.get_reply_message()
    except Exception:  # noqa: BLE001
        return ""
    if target is None:
        return ""
    raw = target.message or ""
    quoted = " ".join(raw.split()).strip()
    if not quoted:
        return ""
    if len(quoted) > _REPLY_QUOTE_LIMIT:
        quoted = quoted[:_REPLY_QUOTE_LIMIT].rstrip() + "…"
    if getattr(target, "out", False):
        if app.was_sent_by_me(chat_id, int(getattr(target, "id", 0) or 0), raw):
            who = "پیام قبلی من (همدم)"
        else:
            who = "پیام قبلی خودت"
    else:
        sender = getattr(target, "sender", None)
        name = _display_name(sender) if sender is not None else ""
        who = f"پیام قبلی {name}" if name and name != "ناشناس" else "پیام قبلی طرف مقابل"
    return f"[در پاسخ به {who}: «{quoted}»]\n"


# ----------------------------------------------------------------- saved chat
def _persona_extra(db_text: str) -> str:
    if not db_text:
        return ""
    return f"\nدستور اضافه از صاحب حساب:\n{db_text[:2500]}\n"


async def handle_saved(app: Any, event: Any) -> None:
    message = event.message
    text = (message.message or "").strip()

    if text.startswith("/"):
        if await commands.dispatch(app, event):
            return

    if await commands.maybe_report_quota(app, text):
        return

    if await commands.maybe_today(app, text):
        return

    if await commands.maybe_last_person(app, text):
        return

    if await commands.maybe_countdown(app, event, text):
        return

    if await commands.maybe_send_message(app, event, text):
        return

    if await commands.maybe_switch_provider(app, text):
        return

    if await controls.apply_control(app, event, text):
        return

    from . import dev

    if await dev.triage_saved(app, event, text):
        return

    extra = await media.enrich(app, event)
    if not text and not extra:
        return
    full_text = "\n".join(part for part in (text, extra) if part).strip()
    if not full_text:
        return
    quoted = await _reply_prefix(app, event, app.owner_id)
    if quoted:
        full_text = f"{quoted}{full_text}"

    await app.db.add_message(app.owner_id, "user", full_text, int(message.id))

    async with app.lock(app.owner_id):
        placeholder = None
        try:
            if app.cfg.stream_replies:
                sent = await app.send(app.owner_id, "▍ در حال فکر کردن…", silent=True)
                placeholder = sent[0] if sent else None
            else:
                async with app.typing(app.owner_id):
                    await asyncio.sleep(0.6)
            persona_extra = await app.db.get_setting("persona_extra")
            extra_system = _persona_extra(persona_extra) + await controls.contacts_context(app)
            messages = await app.memory.context_for(
                app.owner_id,
                kind="saved",
                prompt_kwargs={},
                extra_system=extra_system,
            )
            box = Toolbox(
                ToolContext(
                    db=app.db, cfg=app.cfg, chat_id=app.owner_id, kind="saved", sender=app.send
                )
            )
            answer = await app.stream_answer(
                app.owner_id,
                messages,
                tools=box.schemas(),
                executor=box.execute,
                placeholder=placeholder,
                smart=True,
            )
            answer = _clean_answer(answer)
            if _false_send_claim(answer) and not getattr(box, "sent_ok", False):
                answer = (
                    "این پیام را نفرستادم؛ ابزار ارسال اجرا نشد و نمی‌خواهم دروغ بگویم. "
                    "اگر می‌خواهی همین حالا بفرستم، بگو «بفرست»."
                )
        except Exception as exc:  # noqa: BLE001
            app.STATS["errors"] += 1
            log.exception("saved-chat failure: %s", exc)
            # never show a provider's raw error to the owner
            if isinstance(exc, LLMError) and "429" in str(exc):
                error_text = (
                    "الان هر دو مغزم به سقف مصرف خورده‌اند. یک دقیقه صبر کن و "
                    "دوباره بفرست؛ جوابت را می‌دهم."
                )
            else:
                error_text = (
                    "الان نتوانستم جواب را کامل کنم. یک بار دیگر بفرست یا "
                    "چند ثانیه بعد امتحان کن."
                )
            if placeholder is not None:
                await app.edit(placeholder, error_text, parse_mode=None)
            else:
                await app.send(app.owner_id, error_text)
            return

    if not answer:
        return
    if _is_junk(answer):
        await app.reply(event, "این را نگرفتم؛ یک بار دیگر و کمی روشن‌تر بگو.")
        return
    if _denies_access(answer):
        # the model forgot its own abilities; show the real transcript instead
        if not await controls.apply_control(app, event, "چی گفتی"):
            await app.reply(
                event,
                "به چت‌های خصوصی‌ات دسترسی دارم و پیام‌هایشان را می‌بینم؛ "
                "فقط برای این یکی داده‌ای نداشتم که نشان بدهم.",
            )
        return
    await app.db.add_message(app.owner_id, "assistant", answer)
    app.STATS["answered"] += 1
    asyncio.create_task(app.memory.maybe_summarize(app.owner_id))

    if app.cfg.voice_replies and 0 < len(answer) < 900:
        task = asyncio.create_task(media.send_voice(app, app.owner_id, answer))
        app._background.append(task)


# ------------------------------------------------------------------------ DMs
async def handle_dm(app: Any, event: Any) -> None:
    message = event.message
    sender = await event.get_sender()
    chat_id = int(event.chat_id)
    text = (message.message or "").strip()

    if getattr(sender, "bot", False):
        return
    title = _display_name(sender)
    username = getattr(sender, "username", "") or ""

    if chat_id == int(app.owner_id) and not getattr(message, "out", False):
        # never treat his own chat as a contact, whatever the client flags say
        return

    profile = await app.db.profile(chat_id)
    mode = _resolve_mode(app, chat_id, profile)
    is_new = int(profile.get("msg_count") or 0) == 0

    await app.db.upsert_profile(chat_id, title=title, username=username)

    if text.startswith("/"):
        return

    enriched = await media.enrich(app, event)
    if not text and not enriched:
        return
    full_text = "\n".join(part for part in (text, enriched) if part).strip()
    quoted = await _reply_prefix(app, event, chat_id)
    if quoted:
        full_text = f"{quoted}{full_text}"
    await app.db.add_message(chat_id, "user", full_text, int(message.id))

    if mode == "off":
        log.info("muted contact %s (%s); stored only", chat_id, title)
        if is_new:
            await app.send_owner(
                f"👤 **پیام جدید از {title}** (@{username or '—'})\n\n{full_text[:600]}\n\n"
                f"برای فعال‌کردن پاسخ خودکار: `/mode {chat_id} auto`"
            )
        return

    if await _owner_busy(app, chat_id):
        log.info("owner is active in %s; staying quiet", chat_id)
        return

    if controls.is_private_question(full_text):
        # owner-only topics never get answered outside Saved Messages
        log.info("private topic refused for %s", chat_id)
        await app.reply(event, controls.PRIVATE_REFUSAL)
        return

    canned = (await app.db.get_setting(f"autoreply:{chat_id}") or "").strip()
    if canned:
        try:
            await event.mark_read()
        except Exception:  # noqa: BLE001
            pass
        await app.send(chat_id, canned, reply_to=int(message.id))
        await app.db.add_message(chat_id, "assistant", canned)
        app.STATS["answered"] += 1
        now = time.time()
        notices = getattr(app, "_canned_notice", {})
        if now - notices.get(chat_id, 0) > 1800:
            notices[chat_id] = now
            app._canned_notice = notices
            await app.send_owner(f"📨 به **{title}** گفتم:\n\n{canned[:300]}")
        return

    if await app.db.assistant_replies_last_hour(chat_id) >= app.cfg.dm_max_per_hour:
        log.info("hourly limit reached for %s", chat_id)
        now = time.time()
        if now - getattr(app, "_limit_notice", {}).get(chat_id, 0) > 3600:
            app._limit_notice = getattr(app, "_limit_notice", {})
            app._limit_notice[chat_id] = now
            await app.send_owner(
                f"⏸ به سقف {app.cfg.dm_max_per_hour} پاسخ در ساعت برای **{title}** رسیدم. "
                "پیام‌هایش را خواندم و ذخیره کردم؛ اگر لازم است خودت جواب بده."
            )
        return

    if mode == "suggest":
        await _suggest(app, event, chat_id, title, full_text, mode)
        return

    started = time.time()
    kind = "ghost" if mode == "ghost" else "dm"
    async with app.lock(chat_id):
        try:
            messages = await app.memory.context_for(chat_id, kind=kind, prompt_kwargs={})
            box = Toolbox(ToolContext(db=app.db, cfg=app.cfg, chat_id=chat_id, kind=kind))
            async with app.typing(chat_id):
                await app.human_pause(chat_id, full_text)
                result = await app.llm.chat(
                    messages, tools=box.schemas(), tool_executor=box.execute
                )
            answer = (result.text or "").strip()
        except Exception as exc:  # noqa: BLE001
            app.STATS["errors"] += 1
            log.exception("dm failure for %s: %s", chat_id, exc)
            await app.send_owner(f"⚠️ پاسخ به {title} ناموفق بود: {str(exc)[:200]}")
            return

    if not answer:
        return
    if await _owner_busy(app, chat_id, since=started):
        log.info("owner replied while generating for %s; dropping the draft", chat_id)
        return
    answer = _clean_answer(answer)
    if mode != "ghost":
        answer = _scrub_referral(answer)
        answer = _scrub_tech_talk(answer)
        if _is_echo(answer, full_text):
            answer = ""
        if not answer:
            # the model slipped into the old phrasing; ask once, plainly
            try:
                retry_messages = list(messages) + [
                    {
                        "role": "system",
                        "content": (
                            "جواب قبلی‌ات حذف شد چون می‌گفتی پیام را به پوریا می‌رسانی. "
                            "حالا فقط خودِ جواب را بنویس، بدون اشاره به پوریا یا ارسال پیام."
                        ),
                    }
                ]
                again = await app.llm.chat(retry_messages)
                retry_text = _scrub_referral(
                    _scrub_tech_talk(_clean_answer((again.text or "").strip()))
                )
                if retry_text and not _is_echo(retry_text, full_text):
                    answer = retry_text
            except Exception as exc:  # noqa: BLE001
                log.info("dm retry failed for %s: %s", chat_id, exc)
        if not answer:
            answer = "پیامت رو دیدم، جوابش رو برات می‌فرستم."
    if app.cfg.dm_bot_notice and mode != "ghost" and text and app.cfg.dm_notice_text:
        answer = f"{answer.rstrip()}\n\n{app.cfg.dm_notice_text}"
    try:
        await event.mark_read()
    except Exception:  # noqa: BLE001
        pass
    await app.send(chat_id, answer, reply_to=int(message.id))
    await app.db.add_message(chat_id, "assistant", answer)
    app.STATS["answered"] += 1
    if (await app.db.get_setting(f"no_pause:{chat_id}") or "") == "1":
        # he asked for this contact to be answered; show him that it happened
        await app.send_owner(f"📨 به **{title}** جواب دادم:\n\n{answer[:400]}")

    if mode == "ghost":
        note = f"👻 به‌جای تو به **{title}** جواب دادم:\n\n{answer[:500]}"
        if len(answer) > 500:
            note += "\n…"
        await app.send_owner(note)
    await app.db.set_setting("focus_chat", str(chat_id))
    asyncio.create_task(app.memory.maybe_summarize(chat_id))


async def _owner_busy(app: Any, chat_id: int, since: float = 0.0) -> bool:
    """True when the owner is typing in this chat himself.

    Keeps the bot from talking over him: if he wrote in the last
    OWNER_ACTIVE_PAUSE seconds (or after `since`), the bot stays silent.
    """
    if (await app.db.get_setting(f"no_pause:{chat_id}") or "") == "1":
        log.info("pause override active for %s", chat_id)
        return False
    pause = float(getattr(app.cfg, "owner_active_pause", 0) or 0)
    if pause <= 0:
        return False
    last = await app.db.last_owner_message_at(chat_id)
    if not last:
        return False
    return time.time() - last < pause or last > since > 0


def _resolve_mode(app: Any, chat_id: int, profile: dict[str, Any]) -> str:
    if chat_id in app.cfg.dm_blocklist:
        return "off"
    if app.cfg.dm_whitelist_only and chat_id not in app.cfg.dm_whitelist:
        return "off"
    mode = str(profile.get("mode") or "").strip().lower()
    if mode in {"auto", "suggest", "off", "ghost"}:
        return mode
    if chat_id in app.cfg.dm_whitelist:
        return "auto"
    return app.cfg.dm_mode if app.cfg.dm_mode in {"auto", "suggest", "off", "ghost"} else "auto"


async def _suggest(app: Any, event: Any, chat_id: int, title: str, incoming: str, mode: str) -> None:
    kind = "ghost" if mode == "ghost" else "dm"
    try:
        messages = await app.memory.context_for(chat_id, kind=kind, prompt_kwargs={})
        answer = await app.llm.complete(messages, temperature=0.7, max_tokens=600)
    except Exception as exc:  # noqa: BLE001
        log.warning("suggestion failed: %s", exc)
        answer = ""
    answer = (answer or "").strip()
    if not answer:
        return
    answer = _clean_answer(answer)
    if mode != "ghost":
        answer = _scrub_referral(answer) or "پیامت رو دیدم، جوابش رو برات می‌فرستم."
    if app.cfg.dm_bot_notice and mode != "ghost" and app.cfg.dm_notice_text:
        answer = f"{answer}\n\n{app.cfg.dm_notice_text}"
    suggestion_id = await app.db.add_message(chat_id, "suggestion", answer, int(event.message.id))
    body = (
        f"💬 **پیشنهاد پاسخ به {title}**\n\n"
        f"پیام او: {incoming[:400]}\n\n"
        f"پاسخ پیشنهادی:\n{answer}"
    )
    await app.send_owner(
        body,
        buttons=[
            [
                Button.inline("ارسال ✅", f"s:{chat_id}:{suggestion_id}".encode()),
                Button.inline("حذف ❌", f"x:{suggestion_id}".encode()),
            ]
        ],
    )
    app.STATS["suggested"] += 1


# ---------------------------------------------------------------------- groups
async def handle_group(app: Any, event: Any) -> None:
    message = event.message
    text = (message.message or "").strip()
    username = (getattr(app.me, "username", "") or "").lower()
    name = app.cfg.assistant_name
    mentioned = (
        bool(getattr(message, "mentioned", False))
        or (bool(username) and f"@{username}" in text.lower())
        or (bool(name) and name in text)
    )
    if not mentioned:
        return
    chat = await event.get_chat()
    chat_id = int(event.chat_id)
    if not text:
        return
    if controls.is_private_question(text):
        log.info("private topic refused in group %s", chat_id)
        await app.reply(event, controls.PRIVATE_REFUSAL)
        return

    enriched = await media.enrich(app, event)
    full_text = "\n".join(part for part in (text, enriched) if part).strip()
    quoted = await _reply_prefix(app, event, chat_id)
    if quoted:
        full_text = f"{quoted}{full_text}"
    await app.db.add_message(chat_id, "user", full_text, int(message.id))
    await app.db.upsert_profile(chat_id, title=_display_name(chat))

    try:
        async with app.lock(chat_id):
            messages = await app.memory.context_for(chat_id, kind="group", prompt_kwargs={})
            box = Toolbox(ToolContext(db=app.db, cfg=app.cfg, chat_id=chat_id, kind="group"))
            async with app.typing(chat_id):
                await asyncio.sleep(human_delay(0.8, 2.2, len(full_text)))
                result = await app.llm.chat(
                    messages, tools=box.schemas(), tool_executor=box.execute
                )
        answer = _clean_answer((result.text or "").strip())
        if not answer:
            return
        await app.send(chat_id, answer, reply_to=int(message.id))
        await app.db.add_message(chat_id, "assistant", answer)
        app.STATS["answered"] += 1
    except Exception as exc:  # noqa: BLE001
        log.warning("group reply failed: %s", exc)


# ------------------------------------------------------------------- callbacks
async def on_callback(app: Any, event: Any) -> None:
    if not app.is_owner(int(getattr(event, "sender_id", 0) or 0)):
        await event.answer("این دکمه‌ها مخصوص صاحب حسابه.", alert=True)
        return
    try:
        data = (event.data or b"").decode()
    except Exception:  # noqa: BLE001
        return
    if data.startswith(("d:", "t:")):
        from . import dev

        if await dev.on_dev_callback(app, event, data):
            return
        if await dev.on_triage_callback(app, event, data):
            return
    if data.startswith("x:"):
        suggestion_id = _int(data[2:])
        if suggestion_id:
            await app.db.delete_message(suggestion_id)
        await event.answer("حذف شد")
        await event.delete()
        return
    if not data.startswith("s:"):
        await event.answer()
        return
    _, chat_raw, id_raw = (data.split(":", 2) + ["", ""])[:3]
    chat_id, suggestion_id = _int(chat_raw), _int(id_raw)
    row = await app.db.message_by_id(suggestion_id) if suggestion_id else None
    if not row or row.get("role") != "suggestion":
        await event.answer("این پیشنهاد دیگر معتبر نیست")
        return
    try:
        await app.send(chat_id, str(row["text"]), reply_to=int(row.get("msg_id") or 0) or None)
        await app.db.set_message_role(suggestion_id, "assistant")
        await event.answer("ارسال شد")
        await event.edit(f"✅ ارسال شد:\n\n{str(row['text'])[:3000]}")
        app.STATS["answered"] += 1
    except Exception as exc:  # noqa: BLE001
        log.warning("send suggestion failed: %s", exc)
        await event.answer(f"خطا: {str(exc)[:150]}")


# -------------------------------------------------------------------- helpers
_DENIAL_MARKS = (
    "بهچتهایدیگهاتدسترسیندارم",
    "بهچتهایدیگرتدسترسیندارم",
    "بهچتهایخصوصیاتدسترسیندارم",
    "فقطتویهمینپیامهایذخیرهشده",
    "فقطدرهمینپیامهایذخیرهشده",
    "ببینمچت",
    "ببینمچتهای",
    "دسترسیبهچتهای",
)


def _denies_access(text: str) -> bool:
    """Catch the model claiming it cannot see the owner's other chats."""
    squashed = re.sub(r"[\u200c\u200f\s]+", "", text or "")
    return any(mark in squashed for mark in _DENIAL_MARKS)


_scrub_referral = scrub_referral


TECH_TALK = ("رمز", "توکن", "کد ورود", "دیتابیس", "پرامپت")


def _scrub_tech_talk(text: str) -> str:
    """A DM never needs to talk about passwords, tokens or prompts."""
    parts = re.split(r"(?<=[.!?؟\n])\s*", text or "")
    kept = [part for part in parts if part.strip() and not any(t in part for t in TECH_TALK)]
    return " ".join(kept).strip()


def _norm_text(text: str) -> str:
    return " ".join(re.sub(r"[\W_]+", " ", (text or "").lower()).split())


def _is_echo(answer: str, asked: str) -> bool:
    """True when the model just repeated the question back."""
    a, q = _norm_text(answer), _norm_text(asked)
    if not a or not q:
        return False
    return a == q or (len(a) <= len(q) + 8 and q in a)


_JUNK_RE = re.compile(r"^[\s.\-–—_…،,؛;:!?؟]*$")


def _is_junk(text: str) -> bool:
    """A lone dot or punctuation is not an answer."""
    return bool(_JUNK_RE.match(text or "")) or len((text or "").strip()) == 0


def _clean_answer(text: str) -> str:
    """One gate for every outgoing answer: no reasoning tags, no duplicates."""
    return dedupe_blocks(strip_reasoning(_strip_self_signature(text)))


def _strip_self_signature(text: str) -> str:
    """The model sometimes copies an old footer; the bot adds its own once."""
    return strip_signature(text)


_SEND_CLAIM_RE = re.compile(
    r"(?:فرستادم|بفرستادم|ارسال\s*کردم|ارسال\s*شد|پیام\s*دادم|می‌فرستم|میفرستم)"
)


def _false_send_claim(text: str) -> bool:
    """True when the reply claims a message went out to someone.

    Paired with a real send tool, this makes «فرستادم» impossible unless the
    Telegram call actually happened in this same turn.
    """
    return bool(_SEND_CLAIM_RE.search(text or ""))


def _display_name(entity: Any) -> str:
    if entity is None:
        return "ناشناس"
    if isinstance(entity, User):
        name = " ".join(part for part in [entity.first_name, entity.last_name] if part).strip()
        return name or (entity.username or str(entity.id))
    name = " ".join(
        part
        for part in (getattr(entity, "first_name", ""), getattr(entity, "last_name", ""))
        if part
    ).strip()
    if name:
        return name
    if isinstance(entity, (Chat, Channel)):
        return entity.title or str(entity.id)
    return str(getattr(entity, "title", "") or getattr(entity, "id", "ناشناس"))


def _int(raw: str) -> int:
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return 0
