from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

from app.telegram import controls


class FakeDB:
    def __init__(self) -> None:
        self.settings: dict[str, str] = {}
        self.profiles: dict[int, dict] = {}
        self.owner_chats: list[dict] = []
        self.messages: dict[int, list[dict]] = {
            111: [
                {"id": 1, "role": "user", "text": "سلام پوریا", "created_at": 1765000000.0},
                {"id": 2, "role": "assistant", "text": "سلام، خوبی؟", "created_at": 1765000060.0},
            ]
        }

    async def find_profiles(self, query: str, limit: int = 8):
        return [p for p in self.profiles.values() if query in str(p.get("title", ""))][:limit]

    async def recent_owner_chats(self, since: float, limit: int = 8):
        return [row for row in self.owner_chats if row["t"] >= since][:limit]

    async def recent_profiles(self, limit: int = 12):
        return list(self.profiles.values())[:limit]

    async def profiles_by_mode(self, mode: str, limit: int = 20):
        return [p for p in self.profiles.values() if p.get("mode") == mode][:limit]

    async def set_profile_mode(self, chat_id: int, mode: str) -> None:
        self.profiles.setdefault(chat_id, {"chat_id": chat_id, "title": "", "mode": ""})
        self.profiles[chat_id]["mode"] = mode

    async def profile(self, chat_id: int):
        return self.profiles.get(chat_id, {})

    async def recent_messages(self, chat_id: int, limit: int = 26):
        return self.messages.get(chat_id, [])[:limit]

    async def add_message(self, chat_id, role, text, msg_id=None):
        self.messages.setdefault(chat_id, []).append(
            {"id": 99, "role": role, "text": text, "created_at": time.time()}
        )

    async def set_setting(self, key: str, value: str) -> None:
        self.settings[key] = value

    async def get_setting(self, key: str, default: str = "") -> str:
        return self.settings.get(key, default)


class FakeApp:
    def __init__(self) -> None:
        self.db = FakeDB()
        self.db.profiles[111] = {"chat_id": 111, "title": "مامان", "mode": ""}
        self.db.profiles[222] = {"chat_id": 222, "title": "دوست کار", "mode": ""}
        self.replies: list[str] = []
        self.sent: list[tuple] = []
        self.STATS = {"answered": 0}
        self.cfg = SimpleNamespace(dm_bot_notice=False, dm_notice_text="")
        self.llm = SimpleNamespace(chat=self._chat)
        self.memory = SimpleNamespace(context_for=self._context)

    async def _chat(self, messages, **kwargs):
        return SimpleNamespace(text="سلام! حالم خوبه")

    async def _context(self, chat_id, **kwargs):
        return []

    async def send(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text))
        return []

    async def reply(self, event, text, **kwargs):
        self.replies.append(text)
        return []


def test_parse_mute_and_unmute():
    assert controls.parse_control("با مامان حرف نزن").action == "mute"
    assert controls.parse_control("با مامان دیگه حرف نزن").name == "مامان"
    assert controls.parse_control("از این به بعد جواب مامان رو خودت بده").action == "unmute"
    assert controls.parse_control("الان با کی حرف می‌زنم؟").action == "presence"
    assert controls.parse_control("یک دکمه اضافه کن") is None


def test_parse_canned_reply_both_shapes():
    c1 = controls.parse_control("اگه مامان پیام داد بگو پوریا درگیره، بعدا جواب می‌ده")
    assert c1.action == "autoreply"
    assert c1.name == "مامان"
    assert "درگیره" in c1.text
    c2 = controls.parse_control("به دوست کار بگو فردا تماس می‌گیرم")
    assert c2.action == "autoreply"
    assert c2.name == "دوست کار"


def test_mute_contact_by_chatting():
    app = FakeApp()
    used = asyncio.run(controls.apply_control(app, object(), "با مامان حرف نزن"))
    assert used is True
    assert app.db.profiles[111]["mode"] == "off"
    assert "مامان" in app.replies[-1]


def test_unmute_contact_by_chatting():
    app = FakeApp()
    app.db.profiles[111]["mode"] = "off"
    asyncio.run(controls.apply_control(app, object(), "از این به بعد جواب مامان رو خودت بده"))
    assert app.db.profiles[111]["mode"] == "auto"


def test_canned_reply_is_stored():
    app = FakeApp()
    asyncio.run(
        controls.apply_control(
            app, object(), "اگه مامان پیام داد بگو پوریا درگیره، بعدا جواب می‌ده"
        )
    )
    assert app.db.settings["autoreply:111"].startswith("پوریا درگیره")


def test_clear_canned_reply():
    app = FakeApp()
    app.db.settings["autoreply:111"] = "قدیمی"
    asyncio.run(controls.apply_control(app, object(), "جواب مامان رو پاک کن"))
    assert app.db.settings["autoreply:111"] == ""


def test_model_name_is_not_a_contact():
    app = FakeApp()
    used = asyncio.run(controls.apply_control(app, object(), "با گراک حرف نزن"))
    assert used is False


def test_presence_lists_owner_chats():
    app = FakeApp()
    app.db.owner_chats = [{"chat_id": 111, "title": "مامان", "t": time.time() - 60}]
    asyncio.run(controls.apply_control(app, object(), "الان با کی حرف می‌زنم؟"))
    assert "مامان" in app.replies[-1]


def test_contacts_context_mentions_muted_and_fixed():
    app = FakeApp()
    app.db.profiles[111]["mode"] = "off"
    app.db.profiles[222]["mode"] = "auto"
    app.db.settings["autoreply:222"] = "پوریا درگیره"
    app.db.owner_chats = [{"chat_id": 333, "title": "سارا", "t": time.time() - 30}]
    text = asyncio.run(controls.contacts_context(app))
    assert "مامان" in text and "سارا" in text and "پوریا درگیره" in text


def test_parse_recap_forms():
    assert controls.parse_control("چی گفتی").action == "recap"
    assert controls.parse_control("با مامان چی گفتی").name == "مامان"
    assert controls.parse_control("آخرین پیام مامان چی بود").name == "مامان"
    assert controls.parse_control("با مامان حرف نزن").action == "mute"


def test_recap_shows_real_transcript_not_a_guess():
    app = FakeApp()
    asyncio.run(controls.apply_control(app, object(), "با مامان چی گفتی"))
    body = app.replies[-1]
    assert "سلام پوریا" in body
    assert "سلام، خوبی؟" in body
    assert "مامان" in body


def test_recap_uses_focus_chat_when_no_name():
    app = FakeApp()
    app.db.settings["focus_chat"] = "111"
    asyncio.run(controls.apply_control(app, object(), "چی گفتی"))
    assert "سلام پوریا" in app.replies[-1]


def test_presence_sets_focus():
    app = FakeApp()
    app.db.owner_chats = [{"chat_id": 111, "title": "مامان", "t": time.time() - 60}]
    asyncio.run(controls.apply_control(app, object(), "الان با کی حرف می‌زنم؟"))
    assert app.db.settings["focus_chat"] == "111"


def test_denial_guard_catches_the_false_sentence():
    from app.telegram.handlers import _denies_access

    assert _denies_access(
        "من فقط توی همین «پیام‌های ذخیره‌شده» با خودت حرف می‌زنم و "
        "به چت‌های دیگه‌ات دسترسی ندارم."
    )
    assert _denies_access("من نمی‌تونم ببینم چت‌های دیگه‌ات رو")
    assert not _denies_access("مامان گفت فردا بیا")


def test_parse_answer_and_resume():
    assert controls.parse_control("با مامان صحبت کن").action == "answer"
    assert controls.parse_control("با مامان صحبت کن").name == "مامان"
    assert controls.parse_control("جواب مامان رو بده").action == "answer"
    assert controls.parse_control("جوابش رو بده").action == "answer"
    assert controls.parse_control("منظورم این بود از پاز درش بیار").action == "resume"
    assert controls.parse_control("پازش نکن").action == "resume"
    assert controls.parse_control("از این به بعد جواب مامان رو خودت بده").action == "unmute"


def test_resume_clears_the_pause():
    app = FakeApp()
    asyncio.run(controls.resume_contact(app, object()))
    assert app.db.settings["no_pause:111"] == "1"
    assert "پاز" in app.replies[-1]


def test_answer_sends_a_real_reply_to_the_contact():
    app = FakeApp()
    app.db.messages[111].append(
        {"id": 3, "role": "user", "text": "امروز میای؟", "created_at": 1765000200.0}
    )
    asyncio.run(controls.answer_contact(app, object(), "مامان"))
    assert app.sent and app.sent[0][0] == 111
    assert app.sent[0][1].startswith("سلام")
    assert "مامان" in app.replies[-1]


def test_answer_skips_when_nothing_is_pending():
    app = FakeApp()
    app.db.messages[111] = [
        {"id": 1, "role": "user", "text": "سلام", "created_at": 1765000000.0},
        {"id": 2, "role": "assistant", "text": "جواب دادم", "created_at": 1765000060.0},
    ]
    asyncio.run(controls.answer_contact(app, object(), "مامان"))
    assert app.sent == []
    assert "بی‌جواب" in app.replies[-1]


def test_parse_activate_forms():
    assert controls.parse_control("نه دیگه ساکت نباش").action == "activate"
    assert controls.parse_control("ساکتش نکن").action == "activate"
    assert controls.parse_control("باهاش صحبت کن").action == "answer"


def test_activate_clears_mute_and_pause():
    app = FakeApp()
    app.db.profiles[111]["mode"] = "off"
    asyncio.run(controls.activate_contact(app, object()))
    assert app.db.profiles[111]["mode"] == "auto"
    assert app.db.settings["no_pause:111"] == "1"
    assert app.db.settings["focus_chat"] == "111"
    assert "ساکت نیست" in app.replies[-1]


def test_model_questions_are_answered_from_the_real_config():
    assert controls.parse_control("چند تا مدل داری").action == "models"
    assert controls.parse_control("میتونی بین مدل ها عوض کنی").action == "models"
    assert controls.parse_control("مدل رو عوض کن").action == "models"
    assert controls.parse_control("با جمینای حرف بزن") is None or \
        controls.parse_control("با جمینای حرف بزن").action != "models"


def test_asking_which_model_is_running_never_reaches_the_model():
    for text in (
        "مدل اصلی چیه",
        "الان با چه مدلی حرف می‌زنی",
        "چه مدلی داری",
        "کدوم مدل جواب می‌ده",
        "مدلت چیه",
        "تو چه مدلی هستی",
    ):
        control = controls.parse_control(text)
        assert control is not None, text
        assert control.action == "models", text
