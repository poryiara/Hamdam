from __future__ import annotations

import asyncio

from app.ai.tools import ToolContext, Toolbox, send_message_now
from app.config import Settings
from app.db import Database
from app.telegram import commands
from app.utils import SIGNATURE_MARK


def make_cfg(tmp_path) -> Settings:
    return Settings(api_key="k", db_path=str(tmp_path / "t.db"), owner_id=900)


class Sender:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[tuple[int, str]] = []

    async def __call__(self, chat_id: int, text: str, **kwargs):
        if self.fail:
            raise RuntimeError("telegram down")
        self.sent.append((chat_id, text))
        return []


def test_send_message_now_really_sends_and_records(tmp_path):
    cfg = make_cfg(tmp_path)

    async def scenario():
        db = Database(cfg.db_file)
        await db.open()
        await db.upsert_profile(200, title="Maman")
        sender = Sender()
        ok, message = await send_message_now(db, sender, "مامان", "تولدت مبارک")
        rows = await db.recent_messages(200, 5)
        await db.close()
        return ok, message, sender.sent, rows

    ok, message, sent, rows = asyncio.run(scenario())
    assert ok is True
    assert "Maman" in message
    assert sent == [(200, f"تولدت مبارک\n\n🤖 {SIGNATURE_MARK}")]
    assert rows and rows[-1]["role"] == "assistant"


def test_send_message_now_is_honest_when_sending_fails(tmp_path):
    cfg = make_cfg(tmp_path)

    async def scenario():
        db = Database(cfg.db_file)
        await db.open()
        await db.upsert_profile(200, title="Maman")
        ok, message = await send_message_now(db, Sender(fail=True), "مامان", "سلام")
        await db.close()
        return ok, message

    ok, message = asyncio.run(scenario())
    assert ok is False
    assert "خطا داد" in message


def test_unknown_contact_is_not_sent_anywhere(tmp_path):
    cfg = make_cfg(tmp_path)

    async def scenario():
        db = Database(cfg.db_file)
        await db.open()
        sender = Sender()
        ok, message = await send_message_now(db, sender, "ناموجود", "سلام")
        await db.close()
        return ok, message, sender.sent

    ok, message, sent = asyncio.run(scenario())
    assert ok is False
    assert "پیدا نکردم" in message
    assert sent == []


class App:
    def __init__(self, db: Database, cfg: Settings, sender: Sender, draft: str = "") -> None:
        self.db = db
        self.cfg = cfg
        self.send = sender
        self.draft = draft
        self.replies: list[str] = []
        self.llm = self

    async def complete(self, messages, **kwargs) -> str:
        return self.draft

    async def reply(self, event, text, **kwargs) -> None:
        self.replies.append(text)


def test_plain_language_send_uses_the_model_draft_and_the_real_sender(tmp_path):
    cfg = make_cfg(tmp_path)
    sender = Sender()

    async def scenario() -> App:
        db = Database(cfg.db_file)
        await db.open()
        await db.upsert_profile(200, title="Maman")
        app = App(db, cfg, sender, draft="تولدت مبارک مامان جان")
        used = await commands.maybe_send_message(
            app, object(), "به مامان پیام بده تولدش رو تبریک بگو"
        )
        assert used is True
        await db.close()
        return app

    app = asyncio.run(scenario())
    assert sender.sent and sender.sent[0][0] == 200
    assert "تولدت مبارک مامان جان" in sender.sent[0][1]
    assert "فرستاده شد" in app.replies[-1]


def test_literal_send_after_keh_goes_out_unchanged(tmp_path):
    cfg = make_cfg(tmp_path)
    sender = Sender()

    async def scenario() -> App:
        db = Database(cfg.db_file)
        await db.open()
        await db.upsert_profile(200, title="Maman")
        app = App(db, cfg, sender)
        await commands.maybe_send_message(app, object(), "به مامان پیام بده که فردا میام")
        await db.close()
        return app

    app = asyncio.run(scenario())
    assert sender.sent[0][1].startswith("فردا میام")
    assert "فرستاده شد" in app.replies[-1]


def test_tool_send_message_uses_the_same_sender(tmp_path):
    cfg = make_cfg(tmp_path)
    sender = Sender()

    async def scenario() -> str:
        db = Database(cfg.db_file)
        await db.open()
        await db.upsert_profile(200, title="Maman")
        tool = Toolbox(
            ToolContext(db=db, cfg=cfg, chat_id=900, kind="saved", sender=sender)
        )
        result = await tool.execute("send_message", {"name": "مامان", "text": "سلام"})
        await db.close()
        return result

    result = asyncio.run(scenario())
    assert "فرستاده شد" in result
    assert sender.sent


def test_plain_chat_is_not_a_send_command():
    used = asyncio.run(commands.maybe_send_message(App(None, None, Sender()), object(), "امروز هوا خوبه"))
    assert used is False


def test_send_claims_are_detected_so_they_can_be_rewritten():
    from app.telegram.handlers import _false_send_claim

    assert _false_send_claim("پیام تبریک رو به Maman فرستادم.")
    assert _false_send_claim("الان می‌فرستم.")
    assert not _false_send_claim("سلام، حالت چطوره؟")


def test_talk_to_contact_really_sends_instead_of_changing_a_setting(tmp_path):
    cfg = make_cfg(tmp_path)
    sender = Sender()

    async def scenario() -> App:
        db = Database(cfg.db_file)
        await db.open()
        await db.upsert_profile(200, title="Maman", )
        await db.add_message(200, "user", "سلام خوبی؟")
        app = App(db, cfg, sender, draft="سلام مامان جان، خوبم. تو چطوری؟")
        used = await commands.maybe_send_message(app, object(), "با مامان صحبت بکن")
        assert used is True
        app.pause = await db.get_setting("no_pause:200")
        app.focus = await db.get_setting("focus_chat")
        await db.close()
        return app

    app = asyncio.run(scenario())
    assert sender.sent and sender.sent[0][0] == 200
    assert "مامان جان" in sender.sent[0][1]
    assert "فرستاده شد" in app.replies[-1]
    assert app.pause == "1"   # the bot must not stay quiet in her chat anymore
    assert app.focus == "200"
