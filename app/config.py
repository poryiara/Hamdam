"""Configuration loaded from environment / .env file."""
from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _str(key: str, default: str = "") -> str:
    value = os.getenv(key)
    return default if value is None else value.strip()


def _bool(key: str, default: bool = False) -> bool:
    raw = os.getenv(key)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "y", "بله"}


def _int(key: str, default: int) -> int:
    raw = os.getenv(key)
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return default


def _float(key: str, default: float) -> float:
    raw = os.getenv(key)
    try:
        return float(str(raw).strip())
    except (TypeError, ValueError):
        return default


def _ints(key: str) -> list[int]:
    raw = os.getenv(key, "")
    out: list[int] = []
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.append(int(part))
        except ValueError:
            continue
    return out


@dataclass(slots=True)
class Settings:
    # --- telegram credentials -------------------------------------------------
    api_id: int = 0
    api_hash: str = ""
    session_string: str = ""
    phone: str = ""

    # --- ai provider ----------------------------------------------------------
    api_key: str = ""
    api_key_2: str = ""
    base_url: str = "https://openrouter.ai/api/v1"
    model: str = "auto"
    fallback_models: list[str] = field(default_factory=list)
    vision_model: str = ""
    reasoning_effort: str = ""  # "", "none", "low", "medium", "high"
    temperature: float = 0.75
    max_tokens: int = 1200
    site_url: str = "https://github.com"
    app_name: str = "hamdam"

    # --- second provider (deep route + failover) -----------------------------
    second_api_key: str = ""
    second_base_url: str = ""
    second_model: str = ""
    second_reasoning_effort: str = ""
    smart_route: bool = True

    # --- behaviour ------------------------------------------------------------
    assistant_name: str = "همدم"
    language: str = "fa"
    owner_id: int = 0
    dm_mode: str = "auto"  # auto | suggest | off
    group_mode: str = "mention"  # mention | off
    dm_whitelist: list[int] = field(default_factory=list)
    dm_blocklist: list[int] = field(default_factory=list)
    dm_whitelist_only: bool = False
    dm_max_per_hour: int = 40
    owner_active_pause: float = 600.0  # seconds to stay quiet after the owner replies
    dm_bot_notice: bool = True
    dm_notice_text: str = "🤖 همدم (ربات دستیار پوریا)"
    dm_cooldown: float = 6.0
    reply_delay_min: float = 1.2
    reply_delay_max: float = 4.0
    max_context_messages: int = 18
    summary_every: int = 36
    stream_replies: bool = True
    voice_replies: bool = False
    vision: bool = True
    search: bool = True
    timezone: str = "Asia/Tehran"

    # --- optional providers ---------------------------------------------------
    tavily_api_key: str = ""
    groq_api_key: str = ""
    openai_api_key: str = ""
    transcribe_provider: str = ""  # groq | openai | none (auto-detect)
    tts_voice: str = "fa-IR-FaridNeural"

    # --- infra ----------------------------------------------------------------
    db_path: str = "data/hamdam.db"
    session_file: str = "data/hamdam.session"
    log_level: str = "INFO"
    health_port: int = 0
    allow_memory_tools: bool = True

    # --- self development (owner only) ---------------------------------------
    gh_token: str = ""
    gh_repo: str = ""
    db_key: str = ""
    dev_enabled: bool = True

    # --- derived --------------------------------------------------------------
    @property
    def db_file(self) -> Path:
        path = Path(self.db_path)
        return path if path.is_absolute() else ROOT / path

    @property
    def session_path(self) -> Path:
        path = Path(self.session_file)
        return path if path.is_absolute() else ROOT / path

    @property
    def masked_key(self) -> str:
        if not self.api_key:
            return "—"
        return self.api_key[:6] + "…" + self.api_key[-4:] if len(self.api_key) > 12 else "set"

    def secondary(self) -> "Settings | None":
        """A settings copy for the second provider (no fallback list, no vision)."""
        if not (self.second_api_key and self.second_base_url):
            return None
        return replace(
            self,
            api_key=self.second_api_key,
            api_key_2="",
            base_url=self.second_base_url,
            model=self.second_model or "auto",
            vision_model="",
            fallback_models=[],
            reasoning_effort=self.second_reasoning_effort or self.reasoning_effort,
            smart_route=False,
        )

    def validate(self) -> list[str]:
        problems: list[str] = []
        if not self.api_id:
            problems.append("API_ID is missing (get it from https://my.telegram.org)")
        if not self.api_hash:
            problems.append("API_HASH is missing (get it from https://my.telegram.org)")
        if not self.session_string:
            problems.append("SESSION_STRING is missing (run: python scripts/login.py)")
        if not self.api_key:
            problems.append("API_KEY is missing (OpenRouter / OpenAI-compatible key)")
        return problems

    @classmethod
    def load(cls) -> "Settings":
        session = _str("SESSION_STRING") or _str("TG_SESSION")
        return cls(
            api_id=_int("API_ID", 0),
            api_hash=_str("API_HASH"),
            session_string=session,
            phone=_str("PHONE"),
            api_key=_str("API_KEY") or _str("OPENROUTER_API_KEY") or _str("OPENAI_API_KEY"),
            api_key_2=_str("API_KEY_2"),
            base_url=_str("BASE_URL", "https://openrouter.ai/api/v1").rstrip("/"),
            model=_str("MODEL", "auto") or "auto",
            fallback_models=[m.strip() for m in _str("FALLBACK_MODELS").split(",") if m.strip()],
            vision_model=_str("VISION_MODEL"),
            reasoning_effort=_str("REASONING_EFFORT"),
            temperature=_float("TEMPERATURE", 0.75),
            max_tokens=_int("MAX_TOKENS", 1200),
            site_url=_str("SITE_URL", "https://github.com"),
            app_name=_str("APP_NAME", "hamdam"),
            second_api_key=_str("SECOND_API_KEY"),
            second_base_url=_str("SECOND_BASE_URL").rstrip("/"),
            second_model=_str("SECOND_MODEL"),
            second_reasoning_effort=_str("SECOND_REASONING_EFFORT"),
            smart_route=_bool("SMART_ROUTE", True),
            assistant_name=_str("ASSISTANT_NAME", "همدم"),
            language=_str("LANGUAGE", "fa"),
            owner_id=_int("OWNER_ID", 0),
            dm_mode=(_str("DM_MODE", "auto") or "auto").lower(),
            group_mode=(_str("GROUP_MODE", "mention") or "mention").lower(),
            dm_whitelist=_ints("DM_WHITELIST"),
            dm_blocklist=_ints("DM_BLOCKLIST"),
            dm_whitelist_only=_bool("DM_WHITELIST_ONLY", False),
            dm_max_per_hour=_int("DM_MAX_PER_HOUR", 40),
            owner_active_pause=_float("OWNER_ACTIVE_PAUSE", 600.0),
            dm_bot_notice=_bool("DM_BOT_NOTICE", True),
            dm_notice_text=_str(
                "DM_NOTICE_TEXT", "🤖 همدم (ربات دستیار پوریا)"
            ),
            dm_cooldown=_float("DM_COOLDOWN", 6.0),
            reply_delay_min=_float("REPLY_DELAY_MIN", 1.2),
            reply_delay_max=_float("REPLY_DELAY_MAX", 4.0),
            max_context_messages=_int("MAX_CONTEXT_MESSAGES", 18),
            summary_every=_int("SUMMARY_EVERY", 36),
            stream_replies=_bool("STREAM_REPLIES", True),
            voice_replies=_bool("VOICE_REPLIES", False),
            vision=_bool("VISION", True),
            search=_bool("SEARCH", True),
            timezone=_str("TIMEZONE", "Asia/Tehran"),
            tavily_api_key=_str("TAVILY_API_KEY"),
            groq_api_key=_str("GROQ_API_KEY"),
            openai_api_key=_str("OPENAI_API_KEY"),
            transcribe_provider=_str("TRANSCRIBE_PROVIDER").lower(),
            tts_voice=_str("TTS_VOICE", "fa-IR-FaridNeural"),
            db_path=_str("DB_PATH", "data/hamdam.db"),
            log_level=_str("LOG_LEVEL", "INFO").upper(),
            health_port=_int("HEALTH_PORT", _int("PORT", 0)),
            allow_memory_tools=_bool("ALLOW_MEMORY_TOOLS", True),
            session_file=_str("SESSION_FILE", "data/hamdam.session"),
            gh_token=_str("GH_TOKEN"),
            gh_repo=_str("GH_REPO"),
            db_key=_str("DB_KEY"),
            dev_enabled=_bool("DEV_ENABLED", True),
        )
