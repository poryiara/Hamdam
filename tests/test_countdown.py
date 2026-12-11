from __future__ import annotations

import asyncio

from app.telegram import commands


class FakeMsg:
    pass


class FakeApp:
    def __init__(self) -> None:
        self.edits: list[str] = []

    async def reply(self, event, text, **kwargs):
        self.replies = getattr(self, "replies", [])
        self.replies.append(text)
        return [FakeMsg()]

    async def edit(self, message, text, **kwargs):
        self.edits.append(text)


def test_countdown_parser():
    assert commands._countdown_seconds("30") == 30
    assert commands._countdown_seconds("45s") == 45
    assert commands._countdown_seconds("2m") == 120
    assert commands._countdown_seconds("2 دقیقه") == 120
    assert commands._countdown_seconds("1") == 5  # clamped up
    assert commands._countdown_seconds("999") == 180  # clamped down
    assert commands._countdown_seconds("abc") == 0


def test_countdown_edits_until_zero(monkeypatch):
    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(commands.asyncio, "sleep", no_sleep)
    app = FakeApp()
    asyncio.run(commands.cmd_countdown(app, object(), "5s چای"))
    assert app.replies[0].startswith("⏳ 5")
    assert app.edits[-1].startswith("⏰ تمام شد")
    assert "چای" in app.edits[-1]
    assert len(app.edits) == 6  # 5..0


def test_countdown_accepts_the_persian_phrase(monkeypatch):
    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(commands.asyncio, "sleep", no_sleep)
    app = FakeApp()
    asyncio.run(commands.cmd_countdown(app, object(), "معکوس 5s تست"))
    assert app.replies[0].startswith("⏳ 5")
    assert app.edits[-1].startswith("⏰")


def test_reminder_tool_refuses_countdowns():
    from app.ai.tools import Toolbox, ToolContext
    from types import SimpleNamespace

    ctx = ToolContext(
        db=object(),
        cfg=SimpleNamespace(timezone="Asia/Tehran"),
        chat_id=1,
    )
    out = asyncio.run(
        Toolbox(ctx).execute("set_reminder", {"text": "شمارش معکوس 30 ثانیه", "when": "in 1m"})
    )
    assert "countdown" in out


def test_plain_language_countdown_is_not_a_code_change(monkeypatch):
    captured: list[str] = []

    async def fake_cmd(app, event, args):
        captured.append(args)

    monkeypatch.setattr(commands, "cmd_countdown", fake_cmd)

    class App:
        pass

    app = App()
    used = asyncio.run(
        commands.maybe_countdown(app, object(), "یه ۲۰ ثانیه شمارش معکوس بذار برای چای")
    )
    assert used is True
    assert captured == ["20s چای"]


def test_countdown_question_without_number_is_left_to_the_model():
    class App:
        pass

    used = asyncio.run(commands.maybe_countdown(App(), object(), "شمارش معکوس داری؟"))
    assert used is False
