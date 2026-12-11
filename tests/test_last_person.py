from __future__ import annotations

import asyncio

from app.ai.tools import ToolContext, Toolbox
from app.config import Settings
from app.db import Database
from app.telegram import commands
from app.telegram.controls import MODELS_RE


def make_cfg(tmp_path) -> Settings:
    return Settings(api_key="k", db_path=str(tmp_path / "t.db"), owner_id=900)


class App:
    def __init__(self, db: Database, cfg: Settings) -> None:
        self.db = db
        self.cfg = cfg
        self.sent: list[str] = []

    async def send_owner(self, text: str, **kwargs) -> None:
        self.sent.append(text)


def test_last_person_counts_what_the_bot_sent_on_his_behalf(tmp_path):
    cfg = make_cfg(tmp_path)

    async def scenario() -> list[str]:
        db = Database(cfg.db_file)
        await db.open()
        await db.upsert_profile(200, title="Maman")
        await db.upsert_profile(201, title="Reza")
        # Maman is the busiest chat, but the last message out went to Reza,
        # and it was the bot that sent it, not the owner.
        await db.add_message(200, "owner", "سلام مامان")
        await db.add_message(200, "assistant", "درود")
        await db.add_message(201, "user", "سلام")
        await db.add_message(201, "assistant", "درود، چه خبر؟")
        await db.add_message(900, "assistant", "این پیام در Saved است و نباید حساب شود")
        app = App(db, cfg)
        used = await commands.maybe_last_person(app, "آخرین نفر که پیام دادی کی بوده")
        await db.close()
        assert used is True
        return app.sent

    sent = asyncio.run(scenario())
    first = sent[-1].splitlines()[0]
    assert "Reza" in first
    assert "Maman" not in first
    assert "من به‌جای تو" in first


def test_last_person_answers_nothing_sent_yet(tmp_path):
    cfg = make_cfg(tmp_path)

    async def scenario() -> list[str]:
        db = Database(cfg.db_file)
        await db.open()
        await db.upsert_profile(200, title="Maman")
        await db.add_message(200, "user", "سلام")  # incoming only
        app = App(db, cfg)
        await commands.maybe_last_person(app, "آخرین نفر ها")
        await db.close()
        return app.sent

    sent = asyncio.run(scenario())
    assert "هیچ مخاطبی" in sent[-1]


def test_contact_list_separates_last_activity_from_owner_message(tmp_path):
    cfg = make_cfg(tmp_path)

    async def scenario() -> str:
        db = Database(cfg.db_file)
        await db.open()
        await db.upsert_profile(200, title="Maman")
        await db.add_message(200, "user", "سلام")
        await db.add_message(200, "assistant", "درود")
        tool = Toolbox(ToolContext(db=db, cfg=cfg, chat_id=900, kind="saved"))
        result = await tool.execute("list_contacts", {"limit": 5})
        await db.close()
        return result

    result = asyncio.run(scenario())
    assert "آخرین فعالیت" in result
    assert "هنوز پیامی نفرستادی" in result


def test_gpt_questions_are_answered_from_settings():
    assert MODELS_RE.search("الان با جی پی تی صحبت میکنم نه")
    assert MODELS_RE.search("gpt داری؟")
