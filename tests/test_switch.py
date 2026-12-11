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


def test_switch_back_to_primary_with_leading_verb():
    app = _app()
    used = asyncio.run(commands.maybe_switch_provider(app, "برو روی اصلی"))
    assert used is True
    assert app.db.values["forced_provider"] == "primary"
    assert app.llm.forced == "primary"


def test_switch_by_manzooram_names_the_real_model():
    app = _app()
    app.llm.primary = SimpleNamespace(model="qwen/qwen3.8-27b")
    app.llm.secondary = SimpleNamespace(model="gemini-3.5-flash")
    used = asyncio.run(
        commands.maybe_switch_provider(app, "نه اصلی منظورم Qwen و گراک هست")
    )
    assert used is True
    assert app.db.values["forced_provider"] == "primary"
    assert "qwen/qwen3.8-27b" in app.sent[-1]


def test_quota_report_uses_real_headers_only():
    primary = SimpleNamespace(
        model="qwen/qwen3.8-27b",
        last_model="qwen/qwen3.8-27b",
        last_limits={
            "remaining_requests": "5",
            "remaining_tokens": "1234",
            "reset_tokens": "2m30s",
            "reset_requests": "1m",
        },
    )
    secondary = SimpleNamespace(model="gemini-3.5-flash", last_model="", last_limits={})
    router = RouterLLM(SimpleNamespace(), primary, secondary)
    report = router.quota_report()
    assert "1234 توکن" in report
    assert "5 درخواست" in report
    assert "2m30s" in report
    assert "نفرستاد" in report


def test_failover_notice_is_sent_once():
    router = RouterLLM(SimpleNamespace(), SimpleNamespace(model="a"), None)
    router.last_failover = {"from": "گراک", "to": "جمینای", "at": 123.0}
    first = router.pop_failover_notice()
    assert "گراک" in first and "جمینای" in first
    assert router.pop_failover_notice() == ""


def test_quota_question_is_answered_from_the_live_report():
    app = _app()
    app.llm.quota_report = lambda: "- **گراک**: 10 توکن باقی مانده."
    used = asyncio.run(commands.maybe_report_quota(app, "چقدر از سهمیت مونده؟"))
    assert used is True
    assert "10 توکن" in app.sent[-1]


def test_switch_confirmation_warns_when_provider_is_limited():
    app = _app()
    app.llm.cooldown_left = lambda provider: 45
    asyncio.run(commands.maybe_switch_provider(app, "با جمینای حرف بزن"))
    assert "45 ثانیه" in app.sent[-1]
    assert "مدل دیگر" in app.sent[-1]


def test_quota_headers_are_remembered():
    from app.ai.llm import LLM

    holder = SimpleNamespace(last_limits={})
    LLM._note_limits(
        holder,
        {
            "x-ratelimit-remaining-tokens": "900",
            "x-ratelimit-remaining-requests": "7",
            "x-ratelimit-reset-tokens": "1m",
            "x-ratelimit-reset-requests": "30s",
        },
    )
    assert holder.last_limits["remaining_tokens"] == "900"
    assert holder.last_limits["remaining_requests"] == "7"
    assert holder.last_limits["reset_tokens"] == "1m"


def test_lifecycle_notice_is_not_spammed_on_restart_loops():
    from app.main import _lifecycle_notice

    db = FakeDB()
    sent: list[str] = []

    async def send_owner(text: str) -> None:
        sent.append(text)

    app = SimpleNamespace(
        cfg=SimpleNamespace(timezone="Asia/Tehran"),
        db=db,
        send_owner=send_owner,
    )

    async def run_twice() -> None:
        await _lifecycle_notice(app, "روشن", "notice:started")
        await _lifecycle_notice(app, "روشن", "notice:started")

    asyncio.run(run_twice())
    assert len(sent) == 1
    assert "تهران" in sent[0]


def test_llm_counts_real_429s_and_exhausted_models():
    from app.ai.llm import LLM
    from app.config import Settings

    llm = LLM(Settings(model="qwen/qwen3.8-27b", api_key="k1", api_key_2="k2"))
    llm.note_rate_limit("qwen/qwen3.8-27b")
    llm.note_rate_limit("qwen/qwen3.8-27b")
    llm.note_exhausted("qwen/qwen3.8-27b")
    health = llm.quota_health()
    asyncio.run(llm.close())
    assert health["rate_limits"]["qwen/qwen3.8-27b"] == 2
    assert "qwen/qwen3.8-27b" in health["exhausted"]
    assert health["last_429"] > 0


def test_health_report_shows_counts_cooldown_and_exhaustion():
    import time as _time

    primary = SimpleNamespace(
        model="qwen/qwen3.8-27b",
        quota_health=lambda: {
            "rate_limits": {"qwen/qwen3.8-27b": 3},
            "exhausted": {"qwen/qwen3.8-27b": _time.time()},
            "last_429": _time.time(),
        },
    )
    secondary = SimpleNamespace(
        model="gemini-3.5-flash",
        quota_health=lambda: {"rate_limits": {}, "exhausted": {}, "last_429": 0.0},
    )
    router = RouterLLM(SimpleNamespace(), primary, secondary)
    router._cool(primary, 60)  # noqa: SLF001 - simulating a live cooldown
    report = router.health_report()
    assert "3 بار ۴۲۹" in report
    assert "سقف تمام‌شده" in report
    assert "در محدودیت است" in report
    assert "هنوز ۴۲۹ نداشته" in report


def test_brain_command_includes_quota_health():
    async def resolve_model() -> str:
        return "qwen/qwen3.8-27b"

    class BrainApp(FakeApp):
        def __init__(self) -> None:
            super().__init__()
            self.cfg = SimpleNamespace(base_url="https://api.groq.com/openai/v1", smart_route=True)
            self.llm = SimpleNamespace(
                secondary=None,
                forced_label="",
                last_route=("fast", "گفتگوی روزمره"),
                resolve_model=resolve_model,
                health_report=lambda: "- **گراک**: 4 بار ۴۲۹ از زمان روشن شدن.",
            )

        async def reply(self, event, text: str, **kwargs) -> None:
            self.sent.append(text)

    app = BrainApp()
    asyncio.run(commands.cmd_brain(app, object(), ""))
    assert "سلامت سهمیه" in app.sent[-1]
    assert "4 بار ۴۲۹" in app.sent[-1]
