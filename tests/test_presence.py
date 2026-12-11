from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

from app.telegram.handlers import _owner_busy


class FakeDB:
    def __init__(self, last: float) -> None:
        self.last = last
        self.calls = 0

    async def last_owner_message_at(self, chat_id: int) -> float:
        self.calls += 1
        return self.last

    async def get_setting(self, key, default=""):
        return default


def make_app(last: float, pause: float = 180.0):
    return SimpleNamespace(
        cfg=SimpleNamespace(owner_active_pause=pause),
        db=FakeDB(last),
    )


def test_owner_busy_right_after_manual_reply():
    app = make_app(time.time() - 10)
    assert asyncio.run(_owner_busy(app, 1)) is True


def test_owner_not_busy_after_pause():
    app = make_app(time.time() - 600)
    assert asyncio.run(_owner_busy(app, 1)) is False


def test_owner_never_wrote_in_this_chat():
    app = make_app(0.0)
    assert asyncio.run(_owner_busy(app, 1)) is False


def test_pause_can_be_disabled():
    app = make_app(time.time(), pause=0)
    assert asyncio.run(_owner_busy(app, 1)) is False
    assert app.db.calls == 0


def test_owner_spoke_while_generating():
    started = time.time() - 5
    app = make_app(time.time() - 1)
    assert asyncio.run(_owner_busy(app, 1, since=started)) is True
