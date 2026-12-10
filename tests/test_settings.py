from __future__ import annotations

import os
from types import SimpleNamespace

from app.ai import persona
from app.config import Settings
from app.telegram.dev import _enabled
import asyncio


def test_settings_load_reads_github_and_dev(monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "tok-123")
    monkeypatch.setenv("GH_REPO", "poryiara/hamdam")
    monkeypatch.setenv("DB_KEY", "key-456")
    monkeypatch.setenv("DEV_ENABLED", "false")
    monkeypatch.setenv("SESSION_FILE", "data/custom.session")
    cfg = Settings.load()
    assert cfg.gh_token == "tok-123"
    assert cfg.gh_repo == "poryiara/hamdam"
    assert cfg.db_key == "key-456"
    assert cfg.dev_enabled is False
    assert cfg.session_file == "data/custom.session"
    assert cfg.session_path.name == "custom.session"


def test_dev_flag_comes_from_settings(monkeypatch):
    monkeypatch.setenv("DEV_ENABLED", "false")

    class DB:
        async def get_setting(self, key):
            return None

    app = SimpleNamespace(cfg=Settings.load(), db=DB())
    assert asyncio.run(_enabled(app)) is False


def test_dm_persona_never_tells_people_to_ask_the_owner():
    cfg = SimpleNamespace(
        assistant_name="همدم", timezone="Asia/Tehran", search=False
    )
    text = persona.system_prompt(
        cfg, kind="dm", person="مامان", notes="", aliases=["پوریا"]
    )
    assert "پیامت رو دیدم" in text
    assert "خودش جواب می‌دهد" in text  # only as a forbidden phrase
    forbidden = text.split("هرگز", 1)[1] if "هرگز" in text else ""
    assert "به پوریا بگو" in forbidden  # mentioned only to forbid it


def test_default_notice_has_no_credit_line():
    cfg = Settings.load()
    assert cfg.dm_notice_text == "🤖 همدم (ربات دستیار پوریا)"
