from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

from app.ai.tools import ToolContext, Toolbox
from app.telegram import controls


class FakeDB:
    def __init__(self) -> None:
        self.settings: dict[str, str] = {}
        self.profiles: list[dict] = [
            {"chat_id": 111, "title": "مامان", "username": "", "mode": "", "last_seen": time.time()},
            {"chat_id": 222, "title": "دوست کار", "username": "", "mode": "off", "last_seen": time.time()},
        ]
        self.messages: dict[int, list[dict]] = {
            111: [
                {"role": "user", "text": "سلام پوریا"},
                {"role": "assistant", "text": "سلام، خوبی؟"},
            ]
        }
        self.owner_chats: list[dict] = []

    async def recent_profiles(self, limit: int = 12):
        return self.profiles[:limit]

    async def find_profiles(self, query: str, limit: int = 8):
        return [p for p in self.profiles if query in p["title"]][:limit]

    async def recent_messages(self, chat_id: int, limit: int = 26):
        return self.messages.get(chat_id, [])[:limit]

    async def profiles_by_mode(self, mode: str, limit: int = 20):
        return [p for p in self.profiles if p.get("mode") == mode][:limit]

    async def recent_owner_chats(self, since: float, limit: int = 8):
        return [r for r in self.owner_chats if r["t"] >= since][:limit]

    async def set_profile_mode(self, chat_id: int, mode: str) -> None:
        for p in self.profiles:
            if p["chat_id"] == chat_id:
                p["mode"] = mode

    async def set_setting(self, key: str, value: str) -> None:
        self.settings[key] = value

    async def get_setting(self, key: str, default: str = "") -> str:
        return self.settings.get(key, default)


class FakeApp:
    def __init__(self) -> None:
        self.db = FakeDB()
        self.replies: list[str] = []

    async def reply(self, event, text, **kwargs):
        self.replies.append(text)
        return []


def _box(db: FakeDB) -> Toolbox:
    cfg = SimpleNamespace(search=False, allow_memory_tools=False, timezone="Asia/Tehran")
    return Toolbox(ToolContext(db=db, cfg=cfg, chat_id=1, kind="saved"))


def test_saved_chat_gets_contact_tools():
    names = [t["function"]["name"] for t in _box(FakeDB()).schemas()]
    assert {"list_contacts", "read_contact", "control_contact", "active_owner_chats"} <= set(names)


def test_dm_chat_does_not_get_them():
    cfg = SimpleNamespace(search=False, allow_memory_tools=False, timezone="Asia/Tehran")
    box = Toolbox(ToolContext(db=FakeDB(), cfg=cfg, chat_id=5, kind="dm"))
    names = [t["function"]["name"] for t in box.schemas()]
    assert "list_contacts" not in names


def test_list_contacts_reports_mode_and_messages():
    db = FakeDB()
    out = asyncio.run(_box(db).execute("list_contacts", {"limit": 5}))
    assert "مامان" in out and "دوست کار" in out
    assert "ساکت" in out


def test_read_contact_shows_history():
    out = asyncio.run(_box(FakeDB()).execute("read_contact", {"name": "مامان"}))
    assert "سلام پوریا" in out and "خوبی" in out


def test_read_contact_unknown_name():
    out = asyncio.run(_box(FakeDB()).execute("read_contact", {"name": "ناموجود"}))
    assert "پیدا نکردم" in out


def test_control_contact_mutes_through_the_model():
    db = FakeDB()
    out = asyncio.run(_box(db).execute("control_contact", {"name": "مامان", "mode": "off"}))
    assert "ساکت" in out
    assert next(p for p in db.profiles if p["title"] == "مامان")["mode"] == "off"


def test_control_contact_sets_canned_reply():
    db = FakeDB()
    asyncio.run(
        _box(db).execute(
            "control_contact",
            {"name": "مامان", "mode": "canned", "text": "پوریا درگیره، بعدا جواب می‌ده"},
        )
    )
    assert db.settings["autoreply:111"].startswith("پوریا درگیره")


def test_active_owner_chats_lists_presence():
    db = FakeDB()
    db.owner_chats = [{"chat_id": 111, "title": "مامان", "t": time.time() - 120}]
    out = asyncio.run(_box(db).execute("active_owner_chats", {}))
    assert "مامان" in out


def test_empty_contacts_block_still_denies_nothing():
    app = FakeApp()
    app.db.profiles.clear()
    text = asyncio.run(controls.contacts_context(app))
    assert "دسترسی نداری" in text  # only as a prohibition, never as a claim
