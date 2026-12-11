"""RAG-lite memory: conversation context, rolling summaries, fact extraction."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from ..config import Settings
from ..db import Database
from ..utils import extract_json, scrub_referral
from .llm import LLM
from .persona import style_prompt, summary_prompt

log = logging.getLogger(__name__)

MAX_CONTEXT_CHARS = 16000


class MemoryService:
    def __init__(self, db: Database, llm: LLM, cfg: Settings) -> None:
        self.db = db
        self.llm = llm
        self.cfg = cfg
        self._locks: dict[int, asyncio.Lock] = {}

    def _lock(self, chat_id: int) -> asyncio.Lock:
        if chat_id not in self._locks:
            self._locks[chat_id] = asyncio.Lock()
        return self._locks[chat_id]

    # ------------------------------------------------------------------ context
    async def history(self, chat_id: int, limit: int | None = None) -> list[dict[str, str]]:
        rows = await self.db.recent_messages(chat_id, limit or self.cfg.max_context_messages)
        messages: list[dict[str, str]] = []
        budget = MAX_CONTEXT_CHARS
        for row in reversed(rows):
            role = "user" if row["role"] == "user" else "assistant"
            text = str(row["text"]).strip()
            if not text:
                continue
            budget -= len(text)
            if budget < 0:
                break
            messages.append({"role": role, "text": text})
        messages.reverse()

        merged: list[dict[str, str]] = []
        for message in messages:
            if merged and merged[-1]["role"] == message["role"]:
                merged[-1]["text"] += "\n" + message["text"]
            else:
                merged.append(message)
        return [{"role": m["role"], "content": m["text"]} for m in merged]

    async def facts(
        self, chat_id: int, global_only: bool = False, local_only: bool = False
    ) -> list[str]:
        rows = await self.db.memories(
            None if global_only else chat_id, limit=60, local_only=local_only
        )
        return [str(r["text"]) for r in rows]

    async def context_for(
        self, chat_id: int, *, kind: str, prompt_kwargs: dict[str, Any], extra_system: str = ""
    ) -> list[dict[str, Any]]:
        from .persona import system_prompt

        profile = await self.db.profile(chat_id)
        summary = await self.db.summary(chat_id)
        # private owner facts never leave the Saved Messages chat
        global_facts = (
            await self.facts(chat_id, global_only=True) if kind == "saved" else []
        )
        chat_facts = (
            []
            if kind == "saved"
            else await self.facts(chat_id, local_only=True)
        )
        style_notes = await self.db.get_setting("style_notes")
        owner_name = await self.db.get_setting("owner_name")
        if owner_name and "aliases" not in prompt_kwargs:
            prompt_kwargs = {**prompt_kwargs, "aliases": [owner_name]}
        style_samples = await self.db.owner_voice_samples(6) if kind == "ghost" else []

        system = system_prompt(
            self.cfg,
            kind=kind,
            chat_title=str(profile.get("title") or ""),
            person=str(profile.get("title") or ""),
            notes=str(profile.get("notes") or ""),
            global_facts=global_facts,
            chat_facts=chat_facts,
            summary=str(summary.get("summary") or ""),
            style_notes=style_notes,
            style_samples=style_samples,
            **prompt_kwargs,
        )
        if extra_system:
            system += "\n" + extra_system
        messages = [{"role": "system", "content": system}]
        history = await self.history(chat_id)
        if kind in {"dm", "ghost"}:
            # the old leaky phrasing must not teach the model to repeat it
            for row in history:
                if row.get("role") == "assistant":
                    row["content"] = scrub_referral(str(row.get("content") or ""))
            history = [row for row in history if str(row.get("content") or "").strip()]
        messages.extend(history)
        return messages

    # ---------------------------------------------------------------- summarise
    async def maybe_summarize(self, chat_id: int) -> None:
        if self.cfg.summary_every <= 0:
            return
        summary = await self.db.summary(chat_id)
        pending = await self.db.messages_after(
            chat_id, int(summary.get("upto_id") or 0), limit=self.cfg.summary_every
        )
        if len(pending) < self.cfg.summary_every:
            return
        await self.summarize_now(chat_id, self.cfg.summary_every + 20)

    async def summarize_now(self, chat_id: int, limit: int = 80) -> dict[str, Any]:
        """Compress the conversation into a summary plus durable facts."""
        lock = self._lock(chat_id)
        if lock.locked():
            return {"summary": "", "facts": 0}
        async with lock:
            summary = await self.db.summary(chat_id)
            batch = await self.db.messages_after(
                chat_id, int(summary.get("upto_id") or 0), limit=max(10, limit)
            )
            if not batch:
                batch = await self.db.recent_messages(chat_id, max(10, limit))
            if not batch:
                return {"summary": "", "facts": 0}
            transcript = "\n".join(
                f"{'او' if row['role'] == 'user' else 'من'}: {row['text'][:1200]}" for row in batch
            )
            try:
                answer = await self.llm.complete(
                    summary_prompt(str(summary.get("summary") or ""), transcript),
                    temperature=0.2,
                    max_tokens=900,
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("summary failed for %s: %s", chat_id, exc)
                return {"summary": "", "facts": 0}
            parsed = extract_json(answer)
            if not parsed:
                return {"summary": "", "facts": 0}
            new_summary = str(parsed.get("summary") or "").strip()
            if new_summary:
                await self.db.set_summary(chat_id, new_summary, int(batch[-1]["id"]))
            added = 0
            for fact in parsed.get("facts") or []:
                if await self.db.add_memory(str(fact), None, "auto"):
                    added += 1
            for fact in parsed.get("person_facts") or []:
                if await self.db.add_memory(str(fact), chat_id, "auto"):
                    added += 1
            log.info("summarised chat %s (%s messages)", chat_id, len(batch))
            return {"summary": new_summary, "facts": added}

    async def learn_from_saved(self, chat_id: int, limit: int = 200) -> dict[str, Any]:
        """Read the recent self-chat history and turn it into durable memories."""
        rows = await self.db.recent_messages(chat_id, limit)
        transcript = "\n".join(
            f"{'او' if r['role'] == 'user' else 'دستیار'}: {str(r['text'])[:800]}"
            for r in rows
            if r["role"] in {"user", "assistant"}
        )
        if len(transcript) < 40:
            return {"facts": 0}
        previous = await self.db.summary(chat_id)
        answer = await self.llm.complete(
            summary_prompt(str(previous.get("summary") or ""), transcript),
            temperature=0.2,
            max_tokens=1000,
        )
        parsed = extract_json(answer)
        added = 0
        for fact in (parsed.get("facts") or []) + (parsed.get("person_facts") or []):
            if await self.db.add_memory(str(fact), None, "learned"):
                added += 1
        if parsed.get("summary"):
            await self.db.set_summary(chat_id, str(parsed["summary"]), int(rows[-1]["id"]) if rows else 0)
        return {"facts": added, "summary": str(parsed.get("summary") or "")}

    async def refresh_style(self) -> str:
        samples = await self.db.owner_voice_samples(120)
        if len(samples) < 8:
            return ""
        text = await self.llm.complete(style_prompt(samples), temperature=0.3, max_tokens=500)
        text = text.strip()
        if text:
            await self.db.set_setting("style_notes", text)
        return text

    async def owner_name(self) -> str:
        return await self.db.get_setting("owner_name", "صاحب حساب")
