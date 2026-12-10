from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

from app.ai import github as gh
from app.ai.triage import (
    Triage,
    classify,
    looks_like_change_request,
    wants_cancel,
    wants_relay,
)
from app.telegram import dev


class ChatResult:
    def __init__(self, text: str) -> None:
        self.text = text


class FakeLLM:
    def __init__(self, reply: str | None = None) -> None:
        self.reply = reply
        self.calls: list[list[dict]] = []

    async def chat(self, messages, **kwargs):
        self.calls.append(messages)
        if self.reply is None:
            raise RuntimeError("boom")
        return ChatResult(self.reply)


class FakeDB:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def get_setting(self, key: str) -> str | None:
        return self.values.get(key)

    async def set_setting(self, key: str, value: str) -> None:
        self.values[key] = value


class FakeMessage:
    id = 9


class FakeEvent:
    chat_id = 100
    message = FakeMessage()


class FakeApp:
    owner_id = 100
    STATS = {"seen": 0, "answered": 0, "suggested": 0, "errors": 0}

    def __init__(self, llm=None) -> None:
        self.cfg = SimpleNamespace(dev_enabled=True, db_key="k", gh_token="t", gh_repo="a/b")
        self.db = FakeDB()
        self.llm = llm or FakeLLM('{"action":"self","summary":"تست"}')
        self.replies: list[str] = []
        self.edits: list[str] = []
        self.sent: list[tuple] = []

    async def reply(self, event, text, **kwargs):
        self.replies.append(text)
        return [object()]

    async def edit(self, message, text, **kwargs):
        self.edits.append(text)

    async def send(self, chat_id, text, **kwargs):
        self.sent.append((text, kwargs.get("buttons")))
        return [object()]


def test_gate_rejects_smalltalk():
    assert looks_like_change_request("سلام خوبی؟") is False
    assert looks_like_change_request("یه شعر بگو") is False
    assert looks_like_change_request("/dev x") is False


def test_gate_accepts_change_requests():
    assert looks_like_change_request("برای ربات یک دکمه سکوت اضافه کن")
    assert looks_like_change_request("قابلیت یادآور تلگرامی رو درست کن")


def test_classify_reads_json():
    triage = asyncio.run(classify(FakeLLM('{"action":"relay","summary":"بزرگ"}'), "x"))
    assert triage == Triage("relay", summary="بزرگ", question="")


def test_classify_asks_when_broken():
    assert asyncio.run(classify(FakeLLM(None), "x")).action == "ask"


def test_classify_asks_on_garbage():
    assert asyncio.run(classify(FakeLLM("نمی‌دانم"), "x")).action == "ask"


def test_classify_asks_on_vague():
    triage = asyncio.run(classify(FakeLLM('{"action":"ask","question":"کجا؟"}'), "x"))
    assert triage.action == "ask" and triage.question == "کجا؟"


def test_self_request_runs_locally(monkeypatch):
    calls: list[str] = []

    async def fake_run(app, event, instruction):
        calls.append(instruction)

    monkeypatch.setattr(dev, "run_change", fake_run)
    app = FakeApp()
    consumed = asyncio.run(dev.triage_saved(app, FakeEvent(), "یک دکمه اضافه کن به ربات"))
    assert consumed is True
    assert calls == ["یک دکمه اضافه کن به ربات"]


def test_vague_request_asks_and_waites(monkeypatch):
    async def fake_classify(llm, text):
        return Triage("ask", question="کدام بخش؟")

    monkeypatch.setattr(dev, "classify", fake_classify)
    app = FakeApp()
    asyncio.run(dev.triage_saved(app, FakeEvent(), "ربات رو درست کن"))
    stored = json.loads(app.db.values["pending_change"])
    assert stored["asked"] == 1
    assert "کدام بخش؟" in app.edits[-1]
    assert "جوابت را همین‌جا بنویس" in app.edits[-1]
    assert app.sent == []  # no "who should do it" buttons any more


def test_pending_answer_merges_into_instruction(monkeypatch):
    seen: list[str] = []

    async def fake_decide(app, event, instruction):
        seen.append(instruction)

    monkeypatch.setattr(dev, "_decide", fake_decide)
    app = FakeApp()
    app.db.values["pending_change"] = json.dumps(
        {"instruction": "ربات رو درست کن", "ts": time.time()}
    )
    asyncio.run(dev.triage_saved(app, FakeEvent(), "منظورم بخش دایرکت بود"))
    assert seen and "بخش دایرکت" in seen[0] and "ربات رو درست کن" in seen[0]


def test_relay_puts_request_in_inbox(monkeypatch):
    class FakeGH:
        def __init__(self):
            self.got = None

        async def send_inbox(self, instruction, note, password):
            self.got = (instruction, note, password)
            return "inbox/x.b64"

        async def close(self):
            pass

    fake = FakeGH()
    monkeypatch.setattr(dev, "github_from_settings", lambda cfg: fake)

    async def fake_classify(llm, text):
        return Triage("relay", summary="بزرگ")

    monkeypatch.setattr(dev, "classify", fake_classify)
    app = FakeApp()
    asyncio.run(dev.triage_saved(app, FakeEvent(), "کل مسیریابی مدل‌ها را عوض کن"))
    assert fake.got and fake.got[2] == "k"
    assert "برنامه‌نویس" in app.edits[-1]


def test_inbox_encryption_round_trip():
    text = "سلام\nاین یک درخواست است."
    blob = gh.encrypt_openssl(text.encode(), "secret")
    assert gh.decrypt_openssl(blob, "secret") == text


def test_relay_hints_are_explicit():
    assert wants_relay("این را برای اوپن کد بفرست")
    assert wants_relay("بسپار به برنامه‌نویس")
    assert not wants_relay("یک دکمه اضافه کن")
    assert wants_cancel("ولش کن")


def test_questions_about_the_bot_are_not_work_orders():
    assert not wants_relay("الان واقعا فرستادی پیام رو برای اوپن کد؟")
    assert not looks_like_change_request("خب الان شماره معکوس لایو داری؟")
    assert not looks_like_change_request("تو می‌تونی کار پس‌زمینه انجام بدهی؟")


def test_request_written_as_question_still_counts():
    assert looks_like_change_request("می‌تونی یه دکمه سکوت اضافه کنی؟")


def test_relay_hint_skips_the_classifier(monkeypatch):
    called: list[str] = []

    class FakeGH:
        async def send_inbox(self, instruction, note, password):
            return "inbox/x.b64"

        async def close(self):
            pass

    monkeypatch.setattr(dev, "github_from_settings", lambda cfg: FakeGH())

    async def fake_classify(llm, text):
        called.append(text)
        return Triage("ask", question="نه")

    monkeypatch.setattr(dev, "classify", fake_classify)
    app = FakeApp()
    asyncio.run(dev.triage_saved(app, FakeEvent(), "این را برای اوپن کد بفرست"))
    assert called == []  # never asked anything
    assert "برنامه‌نویس" in app.edits[-1]


def test_second_unclear_reply_goes_to_relay(monkeypatch):
    seen: list[tuple[str, object]] = []

    async def fake_decide(app, event, instruction, force=None):
        seen.append((instruction, force))

    monkeypatch.setattr(dev, "_decide", fake_decide)
    app = FakeApp()
    app.db.values["pending_change"] = json.dumps(
        {"instruction": "ربات رو درست کن", "ts": time.time(), "asked": 1}
    )
    asyncio.run(dev.triage_saved(app, FakeEvent(), "همون شمارش معکوس"))
    assert seen and seen[0][1] == "relay"


def test_cancel_word_drops_pending(monkeypatch):
    async def fake_decide(app, event, instruction, force=None):  # pragma: no cover
        raise AssertionError("must not run")

    monkeypatch.setattr(dev, "_decide", fake_decide)
    app = FakeApp()
    app.db.values["pending_change"] = json.dumps(
        {"instruction": "x", "ts": time.time(), "asked": 1}
    )
    asyncio.run(dev.triage_saved(app, FakeEvent(), "ولش کن"))
    assert app.db.values["pending_change"] == ""
    assert "رهاش" in app.replies[-1]


def test_question_answer_drops_pending_and_lets_chat_run(monkeypatch):
    async def fake_decide(app, event, instruction, force=None):  # pragma: no cover
        raise AssertionError("must not run")

    monkeypatch.setattr(dev, "_decide", fake_decide)
    app = FakeApp()
    app.db.values["pending_change"] = json.dumps(
        {"instruction": "x", "ts": time.time(), "asked": 1}
    )
    consumed = asyncio.run(dev.triage_saved(app, FakeEvent(), "الان چی؟"))
    assert consumed is False
    assert app.db.values["pending_change"] == ""
