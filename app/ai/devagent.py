"""Owner-only coding session: read the repo, propose file replacements.

The model never runs commands. It can only list files, read files and stage
whole-file replacements, which then go to a dev branch for CI + owner review.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from .github import GitHub, GitHubError

log = logging.getLogger(__name__)

MAX_FILES = 5
MAX_FILE_CHARS = 80_000
MAX_TOTAL_CHARS = 200_000

ALLOWED_PREFIXES = ("app/", "tests/", "scripts/", "deploy/", ".github/")
ALLOWED_ROOT = {
    "requirements.txt",
    "requirements-dev.txt",
    "requirements-optional.txt",
    "Dockerfile",
    "docker-compose.yml",
    "pytest.ini",
    "Makefile",
    "Procfile",
    "fly.toml",
    "render.yaml",
    "railway.json",
    "README.md",
}
BLOCKED = (".env", "data/", "logs/", ".git/")


class DevError(RuntimeError):
    pass


@dataclass(slots=True)
class DevResult:
    summary: str
    files: dict[str, str] = field(default_factory=dict)
    notes: str = ""


def _allowed(path: str) -> bool:
    path = path.strip().lstrip("/")
    if not path or ".." in path or path.startswith(BLOCKED):
        return False
    if any(part in path for part in (".env", "/.env")):
        return False
    return path in ALLOWED_ROOT or path.startswith(ALLOWED_PREFIXES)


def _fn(name: str, description: str, params: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": params, "required": required},
        },
    }


SYSTEM = """تو یک برنامه‌نویس ارشد پایتون هستی که روی ریپوی شخصی «همدم» کار می‌کند.
وظیفه: دستور پوریا را با کمترین تغییر ممکن اجرا کن.

قواعد:
- اول با list_files و read_file فایل‌های مرتبط را ببین. حدس نزن.
- هر فایل را که عوض می‌کنی، کامل و نهایی با write_file بنویس؛ فقط بخش تغییرکرده را نه، کل فایل.
- تغییر را کوچک و سازگار با سبک همان فایل نگه دار. وابستگی جدید اضافه نکن مگر دستور صریح باشد.
- فایل‌های تست را هم اگر منطق عوض شد به‌روز کن.
- به .env، پوشه data و کلیدها دست نزن؛ اجازه نداری.
- حداکثر ۵ فایل. اگر کار بزرگ‌تر است، فقط مهم‌ترین بخش را انجام بده و در summary بنویس بقیه مانده.
- در پایان با done خلاصه‌ی فارسی بنویس: چه فایلی، چه تغییری، چه چیزی تست نشده.
"""


class DevSession:
    def __init__(self, gh: GitHub, provider: Any, instruction: str) -> None:
        self.gh = gh
        self.provider = provider
        self.instruction = instruction
        self.files: dict[str, str] = {}
        self.summary = ""
        self.tree: list[str] = []

    async def run(self) -> DevResult:
        try:
            self.tree = await self.gh.tree()
        except GitHubError as exc:
            raise DevError(f"GitHub در دسترس نیست: {exc}") from exc

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM},
            {
                "role": "user",
                "content": (
                    f"ساختار ریپو (فقط مسیرها):\n"
                    + "\n".join(self.tree[:400])
                    + f"\n\nدستور پوریا:\n{self.instruction[:4000]}"
                ),
            },
        ]
        result = await self.provider.chat(
            messages,
            tools=self._schemas(),
            tool_executor=self._execute,
            temperature=0.2,
            max_tokens=3500,
            max_tool_rounds=14,
            smart=True,  # coding goes to the deep provider (Groq caps output at 1000/min)
        )
        text = (result.text or "").strip()
        if not self.summary:
            self.summary = text[:1200] or "بدون توضیح"
        if not self.files:
            raise DevError(text[:800] or "مدل هیچ تغییری پیشنهاد نداد.")
        return DevResult(summary=self.summary, files=self.files, notes=text[:1200])

    # ------------------------------------------------------------------ tools
    def _schemas(self) -> list[dict[str, Any]]:
        return [
            _fn(
                "list_files",
                "لیست مسیرهای فایل‌های ریپو؛ می‌توانی با prefix محدود کنی.",
                {"prefix": {"type": "string", "description": "مثلاً app/telegram/"}},
                [],
            ),
            _fn(
                "read_file",
                "محتوای کامل یک فایل متنی ریپو را می‌خواند.",
                {"path": {"type": "string", "description": "مسیر نسبی فایل"}},
                ["path"],
            ),
            _fn(
                "write_file",
                "نسخه‌ی کامل و نهایی یک فایل را ثبت می‌کند (جایگزینی کل فایل).",
                {
                    "path": {"type": "string", "description": "مسیر نسبی فایل"},
                    "content": {"type": "string", "description": "محتوای کامل فایل"},
                },
                ["path", "content"],
            ),
            _fn(
                "done",
                "پایان کار؛ خلاصه‌ی فارسی تغییرات را بده.",
                {"summary": {"type": "string", "description": "خلاصه کوتاه"}},
                ["summary"],
            ),
        ]

    async def _execute(self, name: str, args: dict[str, Any]) -> str:
        try:
            if name == "list_files":
                prefix = str(args.get("prefix") or "")
                paths = [p for p in self.tree if p.startswith(prefix)]
                return "\n".join(paths[:300]) or "خالی"
            if name == "read_file":
                path = str(args.get("path") or "").strip()
                if not _allowed(path):
                    return "این مسیر مجاز نیست."
                content = await self.gh.read_file(path)
                if len(content) > MAX_FILE_CHARS:
                    return content[:MAX_FILE_CHARS] + "\n… (بریده شد)"
                return content or "خالی"
            if name == "write_file":
                path = str(args.get("path") or "").strip()
                content = str(args.get("content") or "")
                if not _allowed(path):
                    return "این مسیر مجاز نیست."
                if not content.strip():
                    return "محتوای خالی پذیرفته نمی‌شود."
                if len(content) > MAX_FILE_CHARS:
                    return "فایل بیش از حد بزرگ است."
                if path not in self.files and len(self.files) >= MAX_FILES:
                    return f"حداکثر {MAX_FILES} فایل در هر دستور."
                total = sum(len(v) for v in self.files.values()) + len(content)
                if total > MAX_TOTAL_CHARS:
                    return "حجم کل تغییرات بیش از حد است."
                self.files[path] = content
                return f"ثبت شد: {path} ({len(content)} کاراکتر)"
            if name == "done":
                self.summary = str(args.get("summary") or "").strip()[:1500]
                return "تمام."
        except GitHubError as exc:
            return f"خطای گیت‌هاب: {exc}"
        return f"ابزار ناشناخته: {name}"
