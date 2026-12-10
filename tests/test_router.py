from __future__ import annotations

import asyncio

from app.ai.llm import LLMError, LLMResult
from app.ai.router import DEEP, FAST, RouterLLM, choose_route
from app.config import Settings


class FakeProvider:
    def __init__(
        self,
        text: str = "جواب",
        *,
        fail: bool = False,
        stream_then_fail: bool = False,
        empty: bool = False,
    ) -> None:
        self.text = text
        self.fail = fail
        self.stream_then_fail = stream_then_fail
        self.empty = empty
        self.model = "fake/model"
        self.calls = 0
        self.vision_calls = 0

    async def chat(self, messages, **kwargs):
        self.calls += 1
        on_token = kwargs.get("on_token")
        if self.stream_then_fail:
            if on_token is not None:
                await on_token("نیمه")
            raise LLMError("died mid-stream")
        if self.fail:
            raise LLMError("boom")
        if self.empty:
            return LLMResult(text="", model=self.model, error="empty answer")
        return LLMResult(text=self.text, model=self.model, prompt_tokens=7, completion_tokens=3)

    async def vision(self, prompt, image_b64, mime, *, model=None, max_tokens=None):
        self.vision_calls += 1
        return LLMResult(text=f"دیدم: {prompt}", model=self.model)


def cfg(**kwargs) -> Settings:
    return Settings(api_key="k", model="a/b", smart_route=kwargs.pop("smart_route", True), **kwargs)


def user(text: str) -> list[dict]:
    return [{"role": "user", "content": text}]


def test_route_is_free_and_sensible():
    assert choose_route(user("سلام، چطوری؟"))[0] == FAST
    assert choose_route(user("این را تحلیل کن: چرا فروش کم شد؟"))[0] == DEEP
    assert choose_route(user("```py\nprint(1)\n```"))[0] == DEEP
    assert choose_route(user("x" * 420))[0] == DEEP
    assert choose_route([{"role": "user", "content": [{"type": "text", "text": "سلام"}]}])[0] == FAST


def test_simple_message_uses_primary_only():
    async def scenario():
        primary = FakeProvider("سلام!")
        secondary = FakeProvider("سلام از دومی")
        llm = RouterLLM(cfg(), primary, secondary)
        result = await llm.chat(user("سلام"), smart=True)
        assert result.text == "سلام!"
        assert primary.calls == 1
        assert secondary.calls == 0  # exactly one request per message

    asyncio.run(scenario())


def test_deep_message_uses_secondary_only():
    async def scenario():
        primary = FakeProvider("سطحی")
        secondary = FakeProvider("عمیق و دقیق")
        llm = RouterLLM(cfg(), primary, secondary)
        result = await llm.chat(user("این کد را دیباگ کن: چرا خطا می‌دهد؟"), smart=True)
        assert result.text == "عمیق و دقیق"
        assert secondary.calls == 1
        assert primary.calls == 0
        assert llm.last_route[0] == DEEP

    asyncio.run(scenario())


def test_no_secondary_means_single_provider():
    async def scenario():
        primary = FakeProvider("تنها")
        llm = RouterLLM(cfg(), primary, None)
        result = await llm.chat(user("یک تحلیل عمیق بنویس"), smart=True)
        assert result.text == "تنها"
        assert primary.calls == 1

    asyncio.run(scenario())


def test_smart_off_uses_primary_only():
    async def scenario():
        primary = FakeProvider("تک")
        secondary = FakeProvider("دوم")
        llm = RouterLLM(cfg(smart_route=False), primary, secondary)
        result = await llm.chat(user("تحلیل کن چرا آسمان آبی است؟"), smart=True)
        assert result.text == "تک"
        assert secondary.calls == 0

    asyncio.run(scenario())


def test_failover_only_on_failure():
    async def scenario():
        primary = FakeProvider(fail=True)
        secondary = FakeProvider("نجات")
        llm = RouterLLM(cfg(), primary, secondary)
        result = await llm.chat(user("سلام"), smart=True)
        assert result.text == "نجات"
        assert primary.calls == 1 and secondary.calls == 1

    asyncio.run(scenario())


def test_no_failover_after_streaming_started():
    async def scenario():
        primary = FakeProvider(stream_then_fail=True)
        secondary = FakeProvider("نباید برسد")
        llm = RouterLLM(cfg(), primary, secondary)
        seen: list[str] = []

        async def on_token(token: str) -> None:
            seen.append(token)

        try:
            await llm.chat(user("سلام"), smart=True, on_token=on_token)
        except LLMError:
            pass
        else:
            raise AssertionError("expected LLMError")
        assert seen == ["نیمه"]
        assert secondary.calls == 0

    asyncio.run(scenario())


def test_empty_answer_triggers_backup():
    async def scenario():
        primary = FakeProvider(empty=True)
        secondary = FakeProvider("جواب دوم")
        llm = RouterLLM(cfg(), primary, secondary)
        result = await llm.chat(user("سلام"), smart=True)
        assert result.text == "جواب دوم"

    asyncio.run(scenario())


def test_vision_goes_to_secondary():
    async def scenario():
        primary = FakeProvider()
        secondary = FakeProvider()
        llm = RouterLLM(cfg(), primary, secondary)
        result = await llm.vision("این عکس چیست؟", "AAAA", "image/jpeg")
        assert result.text.startswith("دیدم")
        assert secondary.vision_calls == 1
        assert primary.vision_calls == 0

    asyncio.run(scenario())


def test_non_smart_call_keeps_primary():
    async def scenario():
        primary = FakeProvider("معمولی")
        secondary = FakeProvider("دوم")
        llm = RouterLLM(cfg(), primary, secondary)
        assert (await llm.chat(user("کد بنویس"))).text == "معمولی"
        assert secondary.calls == 0

    asyncio.run(scenario())
