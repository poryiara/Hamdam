from __future__ import annotations

import asyncio
from types import SimpleNamespace

from app.ai.router import RouterLLM
from app.telegram import commands
from app.telegram.handlers import _strip_self_signature


class ChatResult:
    def __init__(self, text: str, name: str) -> None:
        self.text = text
        self.name = name
        self.error = ""


class FakeLLM:
    def __init__(self, name: str, fail: bool = False) -> None:
        self.name = name
        self.fail = fail
        self.model = name
        self.calls = 0

    async def chat(self, messages, **kwargs):
        self.calls += 1
        if self.fail:
            raise RuntimeError("down")
        return ChatResult(f"{self.name} answer", self.name)


class FakeDB:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def set_setting(self, key: str, value: str) -> None:
        self.values[key] = value

    async def get_setting(self, key: str):
        return self.values.get(key)

    async def find_profiles(self, query: str, limit: int = 8):
        return [{"title": "Maman"}] if "مامان" in query else []


class FakeApp:
    def __init__(self) -> None:
        self.db = FakeDB()
        self.llm = SimpleNamespace(forced="")
        self.sent: list[str] = []

    async def send_owner(self, text: str, **kwargs) -> None:
        self.sent.append(text)


def _app():
    app = FakeApp()

    def set_forced(name: str) -> None:
        app.llm.forced = name

    app.llm.set_forced = set_forced
    return app


def test_strip_self_signature_removes_old_footers():
    text = "سلام!\n🤖 همدم (ربات دستیار پوریا) — ساخته‌شده توسط پوریا\nخدانگهدار"
    cleaned = _strip_self_signature(text)
    assert cleaned == "سلام!\nخدانگهدار"


def test_switch_to_gemini_by_chat():
    app = _app()
    used = asyncio.run(commands.maybe_switch_provider(app, "میخوام با جمینای صحبت کنم"))
    assert used is True
    assert app.db.values["forced_provider"] == "second"
    assert app.llm.forced == "second"
    assert "جمینای" in app.sent[-1]


def test_default_on_groq():
    app = _app()
    used = asyncio.run(commands.maybe_switch_provider(app, "پیش فرض روی گراک باش"))
    assert used is True
    assert app.db.values["forced_provider"] == "primary"


def test_auto_mode_clears_force():
    app = _app()
    app.llm.forced = "second"
    used = asyncio.run(commands.maybe_switch_provider(app, "مدل رو خودکار کن"))
    assert used is True
    assert app.db.values["forced_provider"] == ""
    assert app.llm.forced == ""


def test_comparison_question_does_not_switch():
    app = _app()
    used = asyncio.run(commands.maybe_switch_provider(app, "جمینای بهتره یا گراک؟"))
    assert used is False
    assert app.db.values.get("forced_provider") is None


def test_router_forced_provider_wins():
    cfg = SimpleNamespace(smart_route=True)
    primary, second = FakeLLM("groq"), FakeLLM("gemini")
    router = RouterLLM(cfg, primary, second)
    router.set_forced("second")
    result = asyncio.run(router.chat([{"role": "user", "content": "سلام"}], smart=True))
    assert result.text == "gemini answer"
    assert second.calls == 1 and primary.calls == 0


def test_router_forced_provider_falls_back():
    cfg = SimpleNamespace(smart_route=True)
    primary, second = FakeLLM("groq"), FakeLLM("gemini", fail=True)
    router = RouterLLM(cfg, primary, second)
    router.set_forced("second")
    result = asyncio.run(router.chat([{"role": "user", "content": "سلام"}], smart=True))
    assert result.text == "groq answer"


def test_router_forced_label():
    cfg = SimpleNamespace(smart_route=True)
    primary, second = FakeLLM("qwen"), FakeLLM("gemini-3.5-flash")
    router = RouterLLM(cfg, primary, second)
    assert router.forced_label == ""
    router.set_forced("second")
    assert router.forced_label == "gemini-3.5-flash"
    router.set_forced("nonsense")
    assert router.forced == ""


def test_plain_primary_model_phrase_switches_and_names_the_real_model():
    app = _app()
    used = asyncio.run(commands.maybe_switch_provider(app, "ببر به مدل اصلی"))
    assert used is True
    assert app.llm.forced == "primary"
    assert "GPT-4o" not in app.sent[-1]


def test_auto_without_the_word_model_is_understood():
    app = _app()
    app.llm.forced = "second"
    used = asyncio.run(commands.maybe_switch_provider(app, "حالا ببر رو خودکار"))
    assert used is True
    assert app.llm.forced == ""


def test_a_contact_name_keeps_auto_for_the_contact():
    app = _app()
    used = asyncio.run(commands.maybe_switch_provider(app, "مامان رو خودکار کن"))
    assert used is False


def test_confirmation_question_after_a_switch_reports_real_state():
    app = _app()
    asyncio.run(commands.maybe_switch_provider(app, "ببر به مدل اصلی"))
    app.sent.clear()
    used = asyncio.run(commands.maybe_switch_provider(app, "مطمعنی؟"))
    assert used is True
    assert "GPT-4o" not in app.sent[-1]
    assert "qwen" in app.sent[-1] or "مدل اول" in app.sent[-1]
