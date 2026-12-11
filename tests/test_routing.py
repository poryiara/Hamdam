from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from app.telegram import handlers


class FakeMessage:
    def __init__(self, text: str, out: bool) -> None:
        self.id = 7
        self.message = text
        self.out = out
        self.action = None
        self.date = datetime.now(timezone.utc)


class FakeEvent:
    def __init__(self, text: str, chat_id: int, out: bool) -> None:
        self.message = FakeMessage(text, out)
        self.chat_id = chat_id
        self.is_private = True
        self.is_group = False


class FakeDB:
    def __init__(self) -> None:
        self.saved: list[tuple] = []

    async def get_setting(self, key, default=""):
        return default

    async def set_setting(self, key, value):
        return None

    async def add_message(self, *args) -> None:
        self.saved.append(args)


class FakeApp:
    owner_id = 100

    def __init__(self) -> None:
        self.STATS = {"seen": 0, "answered": 0, "suggested": 0, "errors": 0}
        self.db = FakeDB()

    def was_sent_by_me(self, chat_id: int, message_id: int, text: str) -> bool:
        return False


def test_outgoing_message_in_saved_chat_is_handled(monkeypatch):
    seen: list[str] = []

    async def fake_saved(app, event):
        seen.append(event.message.message)

    monkeypatch.setattr(handlers, "handle_saved", fake_saved)
    app = FakeApp()
    asyncio.run(handlers._route(app, FakeEvent("سلام", app.owner_id, out=True)))
    assert seen == ["سلام"]
    assert app.STATS["seen"] == 1


def test_outgoing_dm_is_kept_for_style_not_answered(monkeypatch):
    async def boom(app, event):  # pragma: no cover - must not run
        raise AssertionError("outgoing DM must not be auto-answered")

    monkeypatch.setattr(handlers, "handle_dm", boom)
    app = FakeApp()
    asyncio.run(handlers._route(app, FakeEvent("خودم نوشتم", 555, out=True)))
    assert app.db.saved and app.db.saved[0][1] == "owner"
