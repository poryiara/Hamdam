from __future__ import annotations

import asyncio

from app.ai.ensemble import EnsembleLLM
from app.ai.llm import LLMError, LLMResult
from app.config import Settings


class FakeProvider:
    def __init__(self, text: str = "", judge: str = "", fail: bool = False) -> None:
        self.text = text
        self.judge = judge
        self.fail = fail
        self.model = "fake/model"
        self.calls = 0
        self.seen_tools: list[str] = []

    async def chat(self, messages, **kwargs):
        self.calls += 1
        self.seen_tools = [
            str(tool.get("function", {}).get("name")) for tool in (kwargs.get("tools") or [])
        ]
        if self.fail:
            raise LLMError("boom")
        return LLMResult(text=self.text, model=self.model, prompt_tokens=5, completion_tokens=5)

    async def complete(self, messages, **kwargs):
        return self.judge


def cfg(**kwargs) -> Settings:
    return Settings(api_key="k", model="a/b", best_answer=kwargs.pop("best_answer", True), **kwargs)


def tools() -> list[dict]:
    def fn(name: str) -> dict:
        return {"type": "function", "function": {"name": name, "parameters": {}}}

    return [fn("web_search"), fn("set_reminder"), fn("search_memory"), fn("remember")]


def test_judge_picks_secondary(monkeypatch):
    monkeypatch.setattr("app.ai.ensemble.random.random", lambda: 0.9)

    async def scenario():
        primary = FakeProvider("پاسخ اول", judge='{"choice": "B", "reason": "دقیق‌تر"}')
        secondary = FakeProvider("پاسخ دوم")
        llm = EnsembleLLM(cfg(), primary, secondary)
        result = await llm.chat([{"role": "user", "content": "سلام"}], ensemble=True)
        assert result.text == "پاسخ دوم"
        assert result.prompt_tokens == 10

    asyncio.run(scenario())


def test_judge_can_merge(monkeypatch):
    monkeypatch.setattr("app.ai.ensemble.random.random", lambda: 0.1)

    async def scenario():
        primary = FakeProvider(
            "الف", judge='```json\n{"choice": "merge", "answer": "ترکیب هر دو"}\n```'
        )
        secondary = FakeProvider("ب")
        llm = EnsembleLLM(cfg(), primary, secondary)
        result = await llm.chat([{"role": "user", "content": "سؤال"}], ensemble=True)
        assert result.text == "ترکیب هر دو"

    asyncio.run(scenario())


def test_secondary_failure_falls_back():
    async def scenario():
        primary = FakeProvider("جواب سالم")
        secondary = FakeProvider(fail=True)
        llm = EnsembleLLM(cfg(), primary, secondary)
        result = await llm.chat([{"role": "user", "content": "سلام"}], ensemble=True)
        assert result.text == "جواب سالم"

    asyncio.run(scenario())


def test_second_model_gets_read_only_tools(monkeypatch):
    monkeypatch.setattr("app.ai.ensemble.random.random", lambda: 0.9)

    async def scenario():
        primary = FakeProvider("a", judge='{"choice": "A"}')
        secondary = FakeProvider("b")
        llm = EnsembleLLM(cfg(), primary, secondary)
        await llm.chat(
            [{"role": "user", "content": "خبر"}],
            tools=tools(),
            tool_executor=lambda name, args: asyncio.sleep(0, result="ok"),
            ensemble=True,
        )
        assert set(secondary.seen_tools) == {"web_search", "search_memory"}
        assert "set_reminder" in primary.seen_tools

    asyncio.run(scenario())


def test_disabled_or_single_provider_uses_primary():
    async def scenario():
        primary = FakeProvider("تک")
        secondary = FakeProvider("دوم")
        off = EnsembleLLM(cfg(best_answer=False), primary, secondary)
        assert (await off.chat([{"role": "user", "content": "x"}], ensemble=True)).text == "تک"
        assert secondary.calls == 0

        plain = EnsembleLLM(cfg(), primary, None)
        assert (await plain.chat([{"role": "user", "content": "x"}], ensemble=True)).text == "تک"

        on = EnsembleLLM(cfg(), primary, secondary)
        assert (await on.chat([{"role": "user", "content": "x"}])).text == "تک"
        assert secondary.calls == 0

    asyncio.run(scenario())


def test_both_fail_raises():
    async def scenario():
        llm = EnsembleLLM(cfg(), FakeProvider(fail=True), FakeProvider(fail=True))
        try:
            await llm.chat([{"role": "user", "content": "x"}], ensemble=True)
        except LLMError:
            return
        raise AssertionError("expected LLMError")

    asyncio.run(scenario())
