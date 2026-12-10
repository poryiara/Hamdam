"""Telethon transport: connection, sending, typing, streaming edits."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import deque
from contextlib import asynccontextmanager
from typing import Any, Iterable

from telethon import TelegramClient
from telethon.errors import FloodWaitError

from ..ai.llm import LLM
from ..ai.memory import MemoryService
from ..config import Settings
from ..db import Database
from ..formatting import md_to_html
from ..utils import chunk_markdown, human_delay

log = logging.getLogger(__name__)

_TAG_RE = re.compile(r"<[^>]+>")
_MARK_RE = re.compile(r"[*_~`]+")


def _norm(text: str) -> str:
    text = _TAG_RE.sub("", text or "")
    text = _MARK_RE.sub("", text)
    return " ".join(text.split())[:400]


class Hamdam:
    """Wraps TelegramClient with the behaviour the bot needs."""

    def __init__(self, cfg: Settings, db: Database, llm: LLM, memory: MemoryService) -> None:
        self.cfg = cfg
        self.db = db
        self.llm = llm
        self.memory = memory
        self.started_at = time.time()
        self.client = TelegramClient(
            self._build_session(),
            cfg.api_id,
            cfg.api_hash,
            device_model="Hamdam",
            system_version="Android 13",
            app_version="1.0",
            lang_code="fa",
            system_lang_code="fa",
            retry_delay=2,
            connection_retries=8,
            auto_reconnect=True,
            catch_up=True,
        )
        self.me: Any = None
        self.owner_id: int = 0
        self._outbox: deque[int] = deque(maxlen=400)
        self._outbox_set: set[int] = set()
        self._recent_out: dict[int, deque[str]] = {}
        self._chat_locks: dict[int, asyncio.Lock] = {}
        self._last_reply: dict[int, float] = {}
        self._peers: dict[int, Any] = {}
        self._background: list[asyncio.Task] = []
        self._running = asyncio.Event()
        self.STATS: dict[str, int] = {"seen": 0, "answered": 0, "suggested": 0, "errors": 0}

    # --------------------------------------------------------------- lifecycle
    def _build_session(self) -> Any:
        """Persist update state (pts) so restarting does not miss messages.

        SESSION_STRING stays the root credential; on first run it seeds a
        SQLite session file, and from then on Telethon keeps its update
        pointer there. Both files are saved in the encrypted state branch.
        """
        from telethon.sessions import SQLiteSession, StringSession

        path = self.cfg.session_path
        path.parent.mkdir(parents=True, exist_ok=True)
        session = SQLiteSession(str(path))
        if not session.auth_key and self.cfg.session_string:
            source = StringSession(self.cfg.session_string)
            if source.auth_key:
                session.set_dc(source.dc_id, source.server_address, source.port)
                session.auth_key = source.auth_key
                session.save()
                log.info("session file created from SESSION_STRING")
        return session

    async def start(self) -> None:
        await self.client.connect()
        if not await self.client.is_user_authorized():
            raise RuntimeError(
                "Session is not authorized. Run `python scripts/login.py` and paste SESSION_STRING into .env"
            )
        self.me = await self.client.get_me()
        self.owner_id = self.cfg.owner_id or int(self.me.id)
        self.cfg.owner_id = self.owner_id
        name = " ".join(part for part in [self.me.first_name, self.me.last_name] if part).strip()
        if name:
            await self.db.set_setting("owner_name", name)
        log.info("connected as @%s (id %s)", self.me.username or "—", self.owner_id)

        from .handlers import register

        register(self)
        self._background.append(asyncio.create_task(self._reminder_loop()))

    async def run(self) -> None:
        try:
            await self.client.run_until_disconnected()
        finally:
            self._running.set()
            await self.stop()

    async def stop(self) -> None:
        for task in self._background:
            task.cancel()
        for task in self._background:
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        try:
            await self.client.disconnect()
        except Exception:  # noqa: BLE001
            pass

    def is_owner(self, user_id: int) -> bool:
        return int(user_id) == int(self.owner_id)

    # ------------------------------------------------------------------ sending
    def _track(self, message: Any) -> None:
        try:
            msg_id = int(getattr(message, "id", 0))
        except (TypeError, ValueError):
            return
        if not msg_id:
            return
        self._outbox.append(msg_id)
        self._outbox_set.add(msg_id)
        if len(self._outbox) == self._outbox.maxlen:
            self._outbox_set = set(self._outbox)

    def _note_outgoing(self, chat_id: int, text: str) -> None:
        bucket = self._recent_out.setdefault(chat_id, deque(maxlen=40))
        bucket.append(_norm(text))

    def was_sent_by_me(self, chat_id: int, msg_id: int, text: str) -> bool:
        if msg_id in self._outbox_set:
            return True
        normalized = _norm(text)
        if not normalized:
            return True
        return normalized in self._recent_out.get(chat_id, ())

    async def entity(self, chat_id: int) -> Any:
        if chat_id in self._peers:
            return self._peers[chat_id]
        try:
            peer = await self.client.get_input_entity(chat_id)
        except Exception:  # noqa: BLE001
            peer = chat_id
        self._peers[chat_id] = peer
        return peer

    async def send(
        self,
        chat_id: int,
        text: str,
        *,
        reply_to: int | None = None,
        buttons: Iterable[Iterable[Any]] | None = None,
        parse_mode: str | None = "html",
        link_preview: bool = False,
        silent: bool = False,
    ) -> list[Any]:
        text = (text or "").strip()
        if not text:
            return []
        target = chat_id if chat_id == "me" else await self.entity(int(chat_id))
        parts = chunk_markdown(text, 3500)
        sent: list[Any] = []
        for index, part in enumerate(parts):
            body = md_to_html(part) if parse_mode == "html" else part
            self._note_outgoing(int(chat_id) if chat_id != "me" else self.owner_id, part)
            kwargs: dict[str, Any] = {
                "parse_mode": parse_mode,
                "link_preview": link_preview,
                "silent": silent,
            }
            if index == 0 and reply_to:
                kwargs["reply_to"] = reply_to
            if buttons and index == len(parts) - 1:
                kwargs["buttons"] = buttons
            try:
                message = await self.client.send_message(target, body, **kwargs)
            except Exception as exc:  # noqa: BLE001
                lowered = str(exc).lower()
                if "parse" in lowered or "entit" in lowered or "tag" in lowered:
                    kwargs["parse_mode"] = None
                    message = await self.client.send_message(target, body, **kwargs)
                else:
                    raise
            self._track(message)
            sent.append(message)
        return sent

    async def reply(self, event: Any, text: str, **kwargs: Any) -> list[Any]:
        sent = await self.send(
            int(event.chat_id), text, reply_to=int(event.message.id), **kwargs
        )
        return sent

    async def send_owner(self, text: str, buttons: Iterable[Iterable[Any]] | None = None) -> list[Any]:
        return await self.send("me", text, buttons=buttons)

    async def edit(self, message: Any, text: str, parse_mode: str | None = None) -> None:
        try:
            await message.edit(text[:4000], parse_mode=parse_mode, link_preview=False)
        except FloodWaitError as exc:
            log.warning("flood wait %ss while editing", exc.seconds)
            await asyncio.sleep(min(exc.seconds, 20))
        except Exception as exc:  # noqa: BLE001
            log.debug("edit skipped: %s", exc)

    @asynccontextmanager
    async def typing(self, chat_id: int):
        action = None
        try:
            action = self.client.action(await self.entity(chat_id), "typing")
            await action.__aenter__()
        except Exception:  # noqa: BLE001
            action = None
        try:
            yield
        finally:
            if action is not None:
                try:
                    await action.__aexit__(None, None, None)
                except Exception:  # noqa: BLE001
                    pass

    def lock(self, chat_id: int) -> asyncio.Lock:
        if chat_id not in self._chat_locks:
            self._chat_locks[chat_id] = asyncio.Lock()
        return self._chat_locks[chat_id]

    async def human_pause(self, chat_id: int, text: str) -> None:
        """Look human: respect a per-chat cooldown and add a small think delay."""
        last = self._last_reply.get(chat_id, 0.0)
        wait = max(0.0, self.cfg.dm_cooldown - (time.monotonic() - last))
        if wait:
            await asyncio.sleep(wait)
        await asyncio.sleep(human_delay(self.cfg.reply_delay_min, self.cfg.reply_delay_max, len(text)))
        self._last_reply[chat_id] = time.monotonic()

    # ---------------------------------------------------------------- reminders
    async def _reminder_loop(self) -> None:
        while True:
            try:
                for row in await self.db.due_reminders():
                    await self.send(
                        int(row["chat_id"]),
                        f"⏰ **یادآور:** {row['text']}",
                        silent=False,
                    )
                    await self.db.mark_reminder_sent(int(row["id"]))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("reminder loop error: %s", exc)
            await asyncio.sleep(20)

    # ------------------------------------------------------------------- stream
    async def stream_answer(
        self,
        chat_id: int,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        executor: Any = None,
        placeholder: Any = None,
        smart: bool = False,
    ) -> str:
        """Ask the model while editing a placeholder message live."""
        buffer = ""
        last_edit = 0.0
        edits = 0

        async def on_token(piece: str) -> None:
            nonlocal buffer, last_edit, edits
            buffer += piece
            now = time.monotonic()
            if placeholder is None or edits >= 14 or now - last_edit < 2.0:
                return
            last_edit = now
            edits += 1
            await self.edit(placeholder, (buffer.strip() + " ▍")[:4000], parse_mode=None)

        result = await self.llm.chat(
            messages,
            tools=tools,
            tool_executor=executor,
            on_token=on_token if placeholder is not None else None,
            smart=smart,
        )
        text = (result.text or "").strip()
        if placeholder is not None:
            if text:
                head = chunk_markdown(text, 3500)
                self._note_outgoing(chat_id, head[0])
                await self.edit(placeholder, md_to_html(head[0]), parse_mode="html")
                for extra in head[1:]:
                    await self.send(chat_id, extra)
            else:
                await self.edit(placeholder, "…", parse_mode=None)
        return text

    async def shutdown(self) -> None:
        self._running.set()
