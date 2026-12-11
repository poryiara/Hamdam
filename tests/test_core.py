from __future__ import annotations

import asyncio
import copy

from app.ai.llm import (
    LLM,
    LLMError,
    LLMResult,
    ToolCall,
    _Retryable,
    _build_calls,
    _content_to_text,
    _parse_tool_calls,
    flatten_tool_history,
)
from app.ai.memory import MemoryService
from app.config import Settings
from app.db import Database


def make_cfg(tmp_path) -> Settings:
    return Settings(
        api_id=1,
        api_hash="x",
        session_string="s",
        api_key="k",
        db_path=str(tmp_path / "t.db"),
        summary_every=3,
        max_context_messages=10,
    )


class FakeLLM:
    def __init__(self, payload: str = "") -> None:
        self.payload = payload
        self.calls = 0

    async def complete(self, messages, **kwargs):
        self.calls += 1
        return self.payload

    async def chat(self, messages, **kwargs):
        raise AssertionError("not used")


def test_database_roundtrip(tmp_path):
    async def scenario():
        db = Database(tmp_path / "x.db")
        await db.open()
        assert await db.add_message(1, "user", "سلام") > 0
        assert await db.add_message(1, "assistant", "درود") > 0
        rows = await db.recent_messages(1, 10)
        assert [row["text"] for row in rows] == ["سلام", "درود"]
        assert await db.count_messages(1) == 2
        assert await db.add_memory("اسم من علی است") is True
        assert await db.add_memory("اسم من علی است") is False
        assert await db.search_memories("علی")
        await db.set_profile_mode(5, "ghost")
        await db.upsert_profile(5, title="سارا")
        profile = await db.profile(5)
        assert profile["mode"] == "ghost" and profile["title"] == "سارا"
        reminder = await db.add_reminder(1, "تماس", 1)
        assert [row["id"] for row in await db.due_reminders()] == [reminder]
        await db.mark_reminder_sent(reminder)
        assert await db.due_reminders() == []
        await db.close()

    asyncio.run(scenario())


def test_summarize_stores_memory(tmp_path):
    payload = '{"summary": "درباره کار صحبت شد", "facts": ["برنامه‌نویس است"], "person_facts": []}'

    async def scenario():
        cfg = make_cfg(tmp_path)
        db = Database(cfg.db_file)
        await db.open()
        for i in range(6):
            await db.add_message(9, "user", f"پیام {i}")
        memory = MemoryService(db, FakeLLM(payload), cfg)
        result = await memory.summarize_now(9, 10)
        assert result["summary"] == "درباره کار صحبت شد"
        assert result["facts"] == 1
        assert await db.memories(None)
        summary = await db.summary(9)
        assert summary["summary"] and summary["upto_id"] > 0
        await db.close()

    asyncio.run(scenario())


def test_context_order_and_roles(tmp_path):
    async def scenario():
        cfg = make_cfg(tmp_path)
        db = Database(cfg.db_file)
        await db.open()
        await db.add_memory("کاربر در تهران زندگی می‌کند")
        await db.add_message(3, "user", "سلام")
        await db.add_message(3, "assistant", "درود")
        await db.add_message(3, "owner", "خودم نوشتم")
        memory = MemoryService(db, FakeLLM(), cfg)

        # a stranger in a DM must not see the owner's private facts
        dm = await memory.context_for(3, kind="dm", prompt_kwargs={})
        assert dm[0]["role"] == "system"
        assert "تهران" not in dm[0]["content"]
        assert dm[-1]["role"] == "assistant"
        assert "خودم نوشتم" in dm[-1]["content"]
        assert [m["role"] for m in dm[1:]] == ["user", "assistant"]

        # the owner's own chat keeps the full picture
        saved = await memory.context_for(1, kind="saved", prompt_kwargs={})
        assert "تهران" in saved[0]["content"]
        await db.close()

    asyncio.run(scenario())


def test_llm_helpers():
    assert _content_to_text("hi") == "hi"
    assert _content_to_text([{"type": "text", "text": "a"}, {"type": "image_url"}]) == "a"
    calls = _parse_tool_calls(
        [{"id": "1", "function": {"name": "web_search", "arguments": '{"query": "x"}'}}]
    )
    assert calls == [ToolCall(id="1", name="web_search", arguments={"query": "x"})]
    assert _build_calls([{"name": "t", "arguments": "not json"}])[0].arguments == {}

    cfg = Settings(api_key="k", model="auto")
    llm = LLM(cfg)
    assert llm._candidates(None) == ["auto"]
    cfg.fallback_models = ["a/b", "a/b"]
    llm.set_model("x/y")
    assert llm._candidates(None) == ["x/y", "a/b"]
    asyncio.run(llm.close())


def test_dm_history_drops_the_old_referral_phrasing(tmp_path):
    async def scenario():
        cfg = make_cfg(tmp_path)
        db = Database(cfg.db_file)
        await db.open()
        await db.add_message(
            7, "assistant",
            "پیامت رو دیدم؛ تکالیف رو بهش گفتم، خودش برات جواب می‌ده.",
        )
        await db.add_message(7, "user", "سلام")
        memory = MemoryService(db, FakeLLM(), cfg)
        messages = await memory.context_for(7, kind="dm", prompt_kwargs={})
        joined = " ".join(str(m["content"]) for m in messages[1:])
        assert "خودش" not in joined
        assert "بهش گفتم" not in joined
        await db.close()

    asyncio.run(scenario())


def test_tool_history_is_flattened_for_failover():
    messages = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "سلام"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "1",
                    "type": "function",
                    "function": {"name": "read_contact", "arguments": '{"name":"مامان"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "1", "content": "پیام مامان: سلام"},
        {"role": "assistant", "content": "جواب دادم"},
    ]
    flat = flatten_tool_history(messages)
    assert all("tool_calls" not in row for row in flat)
    joined = " ".join(str(row["content"]) for row in flat)
    assert "read_contact" in joined
    assert "پیام مامان" in joined


def test_router_cools_a_rate_limited_provider(tmp_path):
    import asyncio as _asyncio

    from app.ai.router import RouterLLM

    class Provider:
        model = "p"

        def __init__(self, fail: bool) -> None:
            self.fail = fail
            self.calls = 0

        async def chat(self, messages, **kwargs):
            self.calls += 1
            if self.fail:
                raise RuntimeError('HTTP 429: try again in 5s')
            from app.ai.llm import LLMResult

            return LLMResult(text="ok", model="p")

    cfg = make_cfg(tmp_path)
    primary = Provider(fail=True)
    secondary = Provider(fail=False)
    router = RouterLLM(cfg, primary, secondary)

    async def scenario():
        first = await router.chat([{"role": "user", "content": "سلام"}])
        assert first.text == "ok"
        # the limited provider must not be tried again right away
        calls_before = primary.calls
        second = await router.chat([{"role": "user", "content": "سلام دوباره"}])
        assert second.text == "ok"
        assert primary.calls == calls_before

    _asyncio.run(scenario())


def test_second_api_key_is_tried_before_failing(tmp_path):
    cfg = make_cfg(tmp_path)
    cfg.api_key = "first"
    cfg.api_key_2 = "second"
    llm = LLM(cfg)
    try:
        assert llm._keys == ["first", "second"]
        tried = {0}
        assert llm._next_key(tried) is True
        assert llm._key_index == 1
        assert llm._next_key(tried) is False
        assert "second" in llm._auth()["Authorization"]
    finally:
        asyncio.run(llm.close())


def test_gemini_tool_replay_retries_as_plain_text(tmp_path):
    cfg = make_cfg(tmp_path)
    cfg.model = "gemini-3.5-flash"
    cfg.fallback_models = []
    llm = LLM(cfg)
    calls: list[dict] = []

    async def fake_once(payload, model):
        calls.append(copy.deepcopy(payload))
        has_calls = any("tool_calls" in m for m in payload["messages"])
        if has_calls or "tools" in payload:
            raise LLMError(
                "HTTP 400: Function call is missing a thought_signature in functionCall parts"
            )
        return LLMResult(text="ok", model=model)

    async def executor(name, args):
        return "12:30"

    llm._once = fake_once
    try:
        result = asyncio.run(
            llm.chat(
                [{"role": "user", "content": "ساعت چنده"}],
                tools=[{"type": "function", "function": {"name": "current_time"}}],
                tool_executor=executor,
            )
        )
        assert result.text == "ok"
        assert "tools" in calls[0]
        assert "tools" not in calls[-1]
        assert all("tool_calls" not in m for m in calls[-1]["messages"])
    finally:
        asyncio.run(llm.close())


def test_a_model_without_quota_moves_to_the_next_model(tmp_path):
    cfg = make_cfg(tmp_path)
    cfg.model = "first"
    cfg.fallback_models = ["second"]
    llm = LLM(cfg)
    seen: list[str] = []

    async def fake_once(payload, model):
        seen.append(model)
        if model == "first":
            raise _Retryable("HTTP 429: quota exceeded for this model")
        return LLMResult(text="ok", model=model)

    llm._once = fake_once
    try:
        result = asyncio.run(llm.chat([{"role": "user", "content": "سلام"}]))
        assert result.text == "ok"
        assert seen == ["first", "second"]
    finally:
        asyncio.run(llm.close())


def test_groq_gets_extra_models_with_their_own_quota(tmp_path):
    cfg = make_cfg(tmp_path)
    cfg.model = "qwen/qwen3.8-27b"
    cfg.fallback_models = []
    cfg.base_url = "https://api.groq.com/openai/v1"
    llm = LLM(cfg)
    try:
        chain = llm._candidates(None)
        assert chain[0] == "qwen/qwen3.8-27b"
        assert "llama-3.3-70b-versatile" in chain
    finally:
        asyncio.run(llm.close())


def test_second_provider_never_gets_the_first_providers_keys(tmp_path):
    cfg = make_cfg(tmp_path)
    cfg.api_key = "groq-one"
    cfg.api_key_2 = "groq-two"
    cfg.second_api_key = "gemini-key"
    cfg.second_base_url = "https://generativelanguage.googleapis.com/v1beta/openai"
    second = cfg.secondary()
    assert second is not None
    assert second.api_key == "gemini-key"
    assert second.api_key_2 == ""
    llm = LLM(second)
    try:
        assert llm._keys == ["gemini-key"]
    finally:
        asyncio.run(llm.close())
