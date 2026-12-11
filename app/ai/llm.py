"""Provider-agnostic LLM client (OpenRouter / any OpenAI-compatible endpoint)."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx

from ..config import Settings

log = logging.getLogger(__name__)

ToolExecutor = Callable[[str, dict[str, Any]], Awaitable[str]]
TokenCallback = Callable[[str], Awaitable[None]]

FREE_PREFERENCES = (
    "deepseek/deepseek-chat",
    "deepseek/deepseek-v3",
    "qwen/qwen3",
    "z-ai/glm",
    "meta-llama/llama-3.3-70b",
    "google/gemini-2.0-flash",
    "mistralai/mistral",
)


def flatten_tool_history(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Turn tool calls and tool output into plain text.

    Some providers (Gemini) reject a replayed tool-call history that was created
    by another provider, so a failover must carry the facts, not the raw parts.
    """
    out: list[dict[str, Any]] = []
    for row in messages:
        role = row.get("role")
        if role == "assistant" and row.get("tool_calls"):
            calls = []
            for call in row["tool_calls"]:
                fn = (call or {}).get("function") or {}
                calls.append(f"{fn.get('name', '?')}({fn.get('arguments', '')})")
            note = " ، ".join(calls)
            body = (row.get("content") or "").strip()
            text = f"{body}\n[ابزار: {note}]".strip()
            out.append({"role": "assistant", "content": text})
            continue
        if role == "tool":
            out.append(
                {"role": "user", "content": f"[نتیجه ابزار] {str(row.get('content') or '')[:3000]}"}
            )
            continue
        clean = {k: v for k, v in row.items() if k not in {"tool_calls", "tool_call_id", "name"}}
        out.append(clean)
    return out


class LLMError(RuntimeError):
    pass


@dataclass(slots=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(slots=True)
class LLMResult:
    text: str = ""
    model: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    error: str = ""
    used_tools: bool = False


class LLM:
    def __init__(self, cfg: Settings) -> None:
        self.cfg = cfg
        self.model = cfg.model
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(90.0, connect=15.0),
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
            headers={
                "Authorization": f"Bearer {cfg.api_key}",
                "Content-Type": "application/json",
                "HTTP-Referer": cfg.site_url,
                "X-Title": cfg.app_name,
            },
        )
        self._keys = [key for key in (cfg.api_key, cfg.api_key_2) if key]
        self._key_index = 0
        self._models_cache: list[dict[str, Any]] | None = None
        self.last_limits: dict[str, Any] = {}
        self.last_model: str = ""
        self.last_error: str = ""
        # quota health, so /brain can show real pressure instead of a guess
        self.rate_limits: dict[str, int] = {}
        self.exhausted: dict[str, float] = {}
        self.last_429: float = 0.0
        self._resolved: str = "" if cfg.model == "auto" else cfg.model
        self._vision_resolved: str = cfg.vision_model

    # ----------------------------------------------------------------- helpers
    def _auth(self) -> dict[str, str]:
        key = self._keys[self._key_index] if self._keys else ""
        return {"Authorization": f"Bearer {key}"}

    def _next_key(self, tried: set[int]) -> bool:
        """Switch to another api key of the same provider after a 429."""
        for offset in range(1, len(self._keys) + 1):
            index = (self._key_index + offset) % len(self._keys)
            if index not in tried:
                self._key_index = index
                tried.add(index)
                return True
        return False

    def note_rate_limit(self, model: str) -> None:
        """Count one real 429 response for this model."""
        model = model or self.model or "?"
        self.rate_limits[model] = self.rate_limits.get(model, 0) + 1
        self.last_429 = time.time()

    def note_exhausted(self, model: str) -> None:
        """This model's daily quota is gone; remember when it happened."""
        model = model or self.model or "?"
        self.exhausted[model] = time.time()

    def quota_health(self, window: float = 3600.0) -> dict[str, Any]:
        """Counters for /brain. Only what actually happened, nothing invented."""
        now = time.time()
        recent = {
            name: when
            for name, when in self.exhausted.items()
            if now - when < window
        }
        return {
            "rate_limits": dict(self.rate_limits),
            "exhausted": recent,
            "last_429": self.last_429,
        }

    @property
    def is_openrouter(self) -> bool:
        return "openrouter.ai" in self.cfg.base_url

    async def close(self) -> None:
        await self._client.aclose()

    async def list_models(self, refresh: bool = False) -> list[dict[str, Any]]:
        if self._models_cache is not None and not refresh:
            return self._models_cache
        try:
            resp = await self._client.get(f"{self.cfg.base_url}/models", timeout=30)
            resp.raise_for_status()
            data = resp.json().get("data", [])
            self._models_cache = [m for m in data if isinstance(m, dict) and m.get("id")]
        except Exception as exc:  # noqa: BLE001 - model list is a nice-to-have
            log.warning("could not fetch model list: %s", exc)
            self._models_cache = []
        return self._models_cache

    async def resolve_model(self) -> str:
        """Pick a sensible default: an explicit model, or the best free one."""
        if self._resolved:
            return self._resolved
        if not self.is_openrouter:
            models = await self.list_models()
            ids = [str(model.get("id")) for model in models if model.get("id")]
            if len(ids) == 1:
                self._resolved = ids[0]
                log.info("auto-selected the only model: %s", self._resolved)
                return self._resolved
            raise LLMError(
                "MODEL is 'auto' and this provider offers several models. "
                "Run `python scripts/models.py` and set MODEL in .env."
            )
        models = await self.list_models()
        text_models = [
            m
            for m in models
            if "text" in str(m.get("architecture", {}).get("output_modalities", ["text"]))
            or "text" in str(m.get("architecture", {}).get("modality", "text"))
        ]
        free = [m for m in text_models if str(m["id"]).endswith(":free")]
        for pref in FREE_PREFERENCES:
            for model in free:
                if str(model["id"]).startswith(pref):
                    self._resolved = str(model["id"])
                    log.info("auto-selected free model: %s", self._resolved)
                    return self._resolved
        if free:
            self._resolved = str(free[0]["id"])
            log.info("auto-selected first free model: %s", self._resolved)
            return self._resolved
        self._resolved = "meta-llama/llama-3.3-70b-instruct:free"
        log.warning("no free model found, falling back to %s", self._resolved)
        return self._resolved

    async def resolve_vision_model(self) -> str:
        """Pick a model that can actually see images."""
        if self._vision_resolved:
            return self._vision_resolved
        models = await self.list_models()
        free = [
            m
            for m in models
            if str(m.get("id", "")).endswith(":free")
            and "image" in str(m.get("architecture", {}).get("input_modalities", []))
        ]
        for pref in ("google/gemini", "qwen/qwen2.5-vl", "qwen/qwen3-vl", "meta-llama/llama-3.2", "mistralai/pixtral"):
            for model in free:
                if str(model["id"]).startswith(pref):
                    self._vision_resolved = str(model["id"])
                    log.info("vision model: %s", self._vision_resolved)
                    return self._vision_resolved
        if free:
            self._vision_resolved = str(free[0]["id"])
            log.info("vision model: %s", self._vision_resolved)
            return self._vision_resolved
        return await self.resolve_model()

    def set_model(self, model: str) -> None:
        self.model = model
        self._resolved = "" if model == "auto" else model

    def _candidates(self, model: str | None) -> list[str]:
        chain: list[str] = []
        for candidate in [model or self.model, *self.cfg.fallback_models]:
            if candidate and candidate not in chain:
                chain.append(candidate)
        if "api.groq.com" in self.cfg.base_url:
            for extra in (
                "openai/gpt-oss-120b",
                "llama-3.3-70b-versatile",
                "llama-3.1-8b-instant",
            ):
                if extra not in chain:
                    chain.append(extra)
        if not chain or chain == ["auto"]:
            chain = ["auto"]
        return chain

    # -------------------------------------------------------------------- core
    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_executor: ToolExecutor | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        on_token: TokenCallback | None = None,
        max_tool_rounds: int = 3,
    ) -> LLMResult:
        working = [dict(m) for m in messages]
        total_prompt = total_completion = 0
        last_error = ""
        used_model = ""
        used_tools = False

        for round_index in range(max_tool_rounds + 1):
            try:
                result = await self._request(
                    working,
                    model=model,
                    tools=tools if tool_executor and round_index < max_tool_rounds else None,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    on_token=on_token if round_index == 0 else None,
                )
            except LLMError as exc:
                last_error = str(exc)
                raise
            used_model = result.model
            total_prompt += result.prompt_tokens
            total_completion += result.completion_tokens

            if not result.tool_calls or not tool_executor:
                result.prompt_tokens = total_prompt
                result.completion_tokens = total_completion
                result.used_tools = used_tools
                return result
            used_tools = True

            assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "content": result.text or "",
                "tool_calls": [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.name,
                            "arguments": json.dumps(call.arguments, ensure_ascii=False),
                        },
                    }
                    for call in result.tool_calls
                ],
            }
            working.append(assistant_msg)
            for call in result.tool_calls:
                log.info("tool call: %s %s", call.name, call.arguments)
                try:
                    output = await asyncio.wait_for(
                        tool_executor(call.name, call.arguments), timeout=45
                    )
                except asyncio.TimeoutError:
                    output = "tool timeout: ابزار در ۴۵ ثانیه جواب نداد."
                    log.warning("tool %s timed out", call.name)
                except Exception as exc:  # noqa: BLE001 - tools must never kill the reply
                    output = f"tool error: {exc}"
                working.append(
                    {"role": "tool", "tool_call_id": call.id, "content": str(output)[:6000]}
                )

        return LLMResult(
            text="",
            model=used_model,
            error=last_error or "tool loop exceeded",
            prompt_tokens=total_prompt,
            completion_tokens=total_completion,
            used_tools=used_tools,
        )

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        temperature: float = 0.3,
        max_tokens: int = 700,
    ) -> str:
        result = await self.chat(
            messages, model=model, temperature=temperature, max_tokens=max_tokens
        )
        return result.text.strip()

    async def _request(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None,
        tools: list[dict[str, Any]] | None,
        temperature: float | None,
        max_tokens: int | None,
        on_token: TokenCallback | None,
    ) -> LLMResult:
        candidates = self._candidates(model)
        stream = bool(on_token) and self.cfg.stream_replies
        last_error = ""

        for candidate in candidates:
            resolved = await self.resolve_model() if candidate == "auto" else candidate
            payload: dict[str, Any] = {
                "model": resolved,
                "messages": messages,
                "temperature": self.cfg.temperature if temperature is None else temperature,
                "max_tokens": max_tokens or self.cfg.max_tokens,
            }
            if self.cfg.reasoning_effort:
                payload["reasoning_effort"] = self.cfg.reasoning_effort
            if tools:
                payload["tools"] = tools
                payload["tool_choice"] = "auto"
            if stream:
                payload["stream"] = True

            tried_keys = {self._key_index}
            for attempt in range(3):
                try:
                    if stream:
                        return await self._stream(payload, resolved, on_token)
                    return await self._once(payload, resolved)
                except _BadModel as exc:
                    last_error = str(exc)
                    log.warning("model %s rejected (%s), trying next", resolved, exc)
                    break
                except _Retryable as exc:
                    last_error = str(exc)
                    if "HTTP 429" in str(exc):
                        self.note_rate_limit(resolved)
                        if self._next_key(tried_keys):
                            log.warning(
                                "rate limited on %s; switching to api key %s",
                                resolved, self._key_index + 1,
                            )
                            continue
                        if len(candidates) > 1:
                            # quotas are per model, so another model may still work
                            self.note_exhausted(resolved)
                            log.warning("quota gone on %s; trying next model", resolved)
                            break
                        log.warning("rate limited on %s; failing over", resolved)
                        raise LLMError(last_error) from exc
                    log.warning("retry %s/%s for %s: %s", attempt + 1, 3, resolved, exc)
                    await asyncio.sleep(1.2 * (attempt + 1))
                except LLMError as exc:
                    last_error = str(exc)
                    if "thought_signature" in last_error.lower():
                        # this provider refuses a replayed function call; give it
                        # the same facts as plain text and no tools
                        payload.pop("tools", None)
                        payload.pop("tool_choice", None)
                        payload["messages"] = flatten_tool_history(payload["messages"])
                        log.warning(
                            "%s rejected the tool replay; retrying as plain text",
                            resolved,
                        )
                        continue
                    raise
                except httpx.HTTPError as exc:
                    last_error = str(exc)
                    await asyncio.sleep(1.0 * (attempt + 1))

        raise LLMError(last_error or "all model candidates failed")

    async def _once(self, payload: dict[str, Any], model: str) -> LLMResult:
        resp = await self._client.post(
            f"{self.cfg.base_url}/chat/completions", json=payload, headers=self._auth()
        )
        self._note_limits(resp.headers)
        self._check(resp)
        data = resp.json()
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        usage = data.get("usage") or {}
        text = _content_to_text(message.get("content"))
        calls = _parse_tool_calls(message.get("tool_calls") or [])
        self.last_model = data.get("model") or model
        return LLMResult(
            text=text,
            model=self.last_model,
            tool_calls=calls,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
        )

    async def _stream(
        self, payload: dict[str, Any], model: str, on_token: TokenCallback
    ) -> LLMResult:
        chunks: list[str] = []
        calls: dict[int, dict[str, Any]] = {}
        prompt_tokens = completion_tokens = 0
        resolved_model = model

        async with self._client.stream(
            "POST",
            f"{self.cfg.base_url}/chat/completions",
            json=payload,
            headers=self._auth(),
        ) as resp:
            self._note_limits(resp.headers)
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", "ignore")
                self._raise_for(resp.status_code, body)
            async for line in resp.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if obj.get("error"):
                    raise _Retryable(str(obj["error"])[:300])
                resolved_model = obj.get("model") or resolved_model
                usage = obj.get("usage") or {}
                if usage:
                    prompt_tokens = int(usage.get("prompt_tokens") or prompt_tokens)
                    completion_tokens = int(usage.get("completion_tokens") or completion_tokens)
                for choice in obj.get("choices") or []:
                    delta = choice.get("delta") or {}
                    piece = delta.get("content")
                    if isinstance(piece, list):
                        piece = _content_to_text(piece)
                    if piece:
                        chunks.append(piece)
                        await on_token(piece)
                    for raw_call in delta.get("tool_calls") or []:
                        index = int(raw_call.get("index", 0))
                        slot = calls.setdefault(
                            index,
                            {"id": "", "name": "", "arguments": ""},
                        )
                        if raw_call.get("id"):
                            slot["id"] = raw_call["id"]
                        fn = raw_call.get("function") or {}
                        if fn.get("name"):
                            slot["name"] = fn["name"]
                        if fn.get("arguments"):
                            slot["arguments"] += fn["arguments"]

        self.last_model = resolved_model
        return LLMResult(
            text="".join(chunks).strip(),
            model=resolved_model,
            tool_calls=_build_calls(calls.values()),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )

    def _note_limits(self, headers: Any) -> None:
        """Remember the provider's own quota numbers when it sends them."""
        remaining_requests = headers.get("x-ratelimit-remaining-requests")
        remaining_tokens = headers.get("x-ratelimit-remaining-tokens")
        if remaining_requests is None and remaining_tokens is None:
            return
        self.last_limits = {
            "remaining_requests": remaining_requests,
            "remaining_tokens": remaining_tokens,
            "reset_requests": headers.get("x-ratelimit-reset-requests", ""),
            "reset_tokens": headers.get("x-ratelimit-reset-tokens", ""),
            "at": time.time(),
        }

    @staticmethod
    def _check(resp: httpx.Response) -> None:
        if resp.status_code < 400:
            return
        LLM._raise_for(resp.status_code, resp.text)

    @staticmethod
    def _raise_for(status: int, body: str) -> None:
        snippet = (body or "")[:400]
        if status in {429, 500, 502, 503, 504, 524}:
            raise _Retryable(f"HTTP {status}: {snippet}")
        lowered = snippet.lower()
        if status in {400, 404, 422} and any(
            word in lowered for word in ("model", "not found", "no endpoints", "invalid model")
        ):
            raise _BadModel(f"HTTP {status}: {snippet}")
        raise LLMError(f"HTTP {status}: {snippet}")

    # ------------------------------------------------------------ transcription
    async def transcribe(self, audio_path: Path) -> str:
        groq_key = self.cfg.groq_api_key or (
            self.cfg.api_key if "groq" in self.cfg.base_url else ""
        )
        openai_key = self.cfg.openai_api_key or (
            self.cfg.api_key if "api.openai.com" in self.cfg.base_url else ""
        )
        provider = self.cfg.transcribe_provider
        if provider in {"", "auto"}:
            provider = "groq" if groq_key else "openai" if openai_key else "none"
        if provider == "none":
            return ""
        if provider == "groq":
            url, key = "https://api.groq.com/openai/v1/audio/transcriptions", groq_key
            model = "whisper-large-v3-turbo"
        else:
            url, key = "https://api.openai.com/v1/audio/transcriptions", openai_key
            model = "whisper-1"
        if not key:
            return ""
        data = audio_path.read_bytes()
        mime = {
            ".ogg": "audio/ogg", ".oga": "audio/ogg", ".mp3": "audio/mpeg",
            ".m4a": "audio/mp4", ".mp4": "video/mp4", ".wav": "audio/wav",
            ".webm": "audio/webm", ".opus": "audio/ogg",
        }.get(audio_path.suffix.lower(), "application/octet-stream")
        try:
            resp = await self._client.post(
                url,
                headers={"Authorization": f"Bearer {key}"},
                files={"file": (audio_path.name, data, mime)},
                data={"model": model, "response_format": "json"},
                timeout=120,
            )
            resp.raise_for_status()
            return str(resp.json().get("text") or "").strip()
        except Exception as exc:  # noqa: BLE001
            log.warning("transcription failed: %s", exc)
            return ""

    async def vision(
        self,
        prompt: str,
        image_b64: str,
        mime: str = "image/jpeg",
        *,
        model: str | None = None,
    ) -> LLMResult:
        chosen = model or await self.resolve_vision_model()
        content = [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{image_b64}"}},
        ]
        return await self.chat(
            [{"role": "user", "content": content}],
            model=chosen,
            temperature=0.4,
            max_tokens=800,
        )


class _Retryable(Exception):
    pass


class _BadModel(Exception):
    pass


def _content_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
        return "".join(parts)
    return ""


def _parse_tool_calls(raw_calls: list[dict[str, Any]]) -> list[ToolCall]:
    calls: list[ToolCall] = []
    for index, raw in enumerate(raw_calls):
        fn = raw.get("function") or {}
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {}
        calls.append(
            ToolCall(
                id=str(raw.get("id") or f"call_{index}_{int(time.time())}"),
                name=name,
                arguments=args if isinstance(args, dict) else {},
            )
        )
    return calls


def _build_calls(raw_calls) -> list[ToolCall]:
    calls: list[ToolCall] = []
    for index, raw in enumerate(raw_calls):
        name = str(raw.get("name") or "").strip()
        if not name:
            continue
        try:
            args = json.loads(raw.get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {}
        calls.append(
            ToolCall(
                id=str(raw.get("id") or f"call_{index}_{int(time.time())}"),
                name=name,
                arguments=args if isinstance(args, dict) else {},
            )
        )
    return calls
