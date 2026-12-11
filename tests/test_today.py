from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

from app.ai.tools import ToolContext, Toolbox, today_report
from app.config import Settings
from app.db import Database
from app.telegram import commands


def make_cfg(tmp_path) -> Settings:
    return Settings(
        api_key="k",
        db_path=str(tmp_path / "t.db"),
        owner_id=900,
        timezone="Asia/Tehran",
    )


def test_today_report_counts_real_rows(tmp_path):
    cfg = make_cfg(tmp_path)

    async def scenario() -> str:
        db = Database(cfg.db_file)
        await db.open()
        await db.upsert_profile(200, title="مامان")
        await db.add_message(200, "user", "سلام")
        await db.add_message(200, "assistant", "درود")
        await db.add_message(200, "user", "کجایی؟")
        await db.upsert_profile(201, title="رضا")
        await db.add_message(201, "user", "خوبی")
        await db.add_message(201, "assistant", "مرسی")
        await db.add_message(201, "owner", "خودم جواب دادم")
        await db.add_message(900, "user", "یادت باشه نان بخرم")
        await db.add_message(900, "assistant", "ثبت شد")
        await db.add_reminder(900, "نان", time.time() + 600)
        report = await today_report(db, cfg)
        await db.close()
        return report

    report = asyncio.run(scenario())
    assert "از مخاطبین: 3 پیام از 2 نفر" in report
    assert "جواب‌های من: 2" in report
    # one message in the Saved chat plus Ramin's own message in a direct
    assert "پیام‌های خودت: 2" in report
    assert "منتظر جواب: مامان" in report
    assert "یادآورهای باز: 1" in report


def test_today_report_is_empty_when_nothing_happened(tmp_path):
    cfg = make_cfg(tmp_path)

    async def scenario() -> str:
        db = Database(cfg.db_file)
        await db.open()
        report = await today_report(db, cfg)
        await db.close()
        return report

    report = asyncio.run(scenario())
    assert "هنوز هیچ پیامی" in report


def test_phrase_answers_from_the_database_not_the_model(tmp_path):
    cfg = make_cfg(tmp_path)
    sent: list[str] = []

    class App:
        def __init__(self, db: Database) -> None:
            self.db = db
            self.cfg = cfg

        async def send_owner(self, text: str, **kwargs) -> None:
            sent.append(text)

    async def scenario() -> bool:
        db = Database(cfg.db_file)
        await db.open()
        await db.upsert_profile(200, title="مامان")
        await db.add_message(200, "user", "سلام")
        used = await commands.maybe_today(App(db), "خلاصه‌ی امروز چی شد؟")
        await db.close()
        return used

    assert asyncio.run(scenario()) is True
    assert "خلاصه‌ی امروز" in sent[-1]
    assert "مامان" in sent[-1]


def test_plain_chat_is_not_hijacked(tmp_path):
    cfg = make_cfg(tmp_path)

    class App:
        def __init__(self) -> None:
            self.db = None
            self.cfg = cfg

        async def send_owner(self, text: str, **kwargs) -> None:  # pragma: no cover
            raise AssertionError("should not answer")

    used = asyncio.run(commands.maybe_today(App(), "امروز هوا خیلی گرمه"))
    assert used is False


def test_toolbox_offers_today_summary_only_in_saved(tmp_path):
    cfg = make_cfg(tmp_path)
    saved = Toolbox(ToolContext(db=None, cfg=cfg, chat_id=900, kind="saved"))  # type: ignore[arg-type]
    names = [tool["function"]["name"] for tool in saved.schemas()]
    assert "today_summary" in names
    dm = Toolbox(ToolContext(db=None, cfg=cfg, chat_id=200, kind="dm"))  # type: ignore[arg-type]
    assert "today_summary" not in [tool["function"]["name"] for tool in dm.schemas()]
