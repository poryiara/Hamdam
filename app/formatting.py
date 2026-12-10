"""Markdown -> Telegram-safe HTML conversion.

Models answer in markdown. Telegram renders a small HTML subset, so we escape
everything first, turn code into <pre>, and map the usual inline markers.
Anything unexpected stays literal text instead of breaking the message.
"""
from __future__ import annotations

import html
import re

_PLACEHOLDER = "\x00{}\x00"
_FENCE = re.compile(r"```([A-Za-z0-9_+#.\-]*)[ \t]*\n?(.*?)```", re.S)
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", re.M)
_LINK = re.compile(r"\[([^\]\n]{1,300})\]\((https?://[^\s)]+)\)")
_BOLD_STAR = re.compile(r"\*\*(?!\s)(.+?)(?<!\s)\*\*", re.S)
_BOLD_UNDER = re.compile(r"(?<!\w)__(?!\s)(.+?)(?<!\s)__(?!\w)", re.S)
_ITALIC_STAR = re.compile(r"(?<![\*\w])\*(?![\s\*])([^*\n]+?)(?<![\s\*])\*(?![\*\w])")
_ITALIC_UNDER = re.compile(r"(?<![\w_])_(?![\s_])([^_\n]+?)(?<![\s_])_(?![\w_])")
_STRIKE = re.compile(r"~~(?!\s)(.+?)(?<!\s)~~", re.S)
_HR = re.compile(r"^\s*([-*_])\1{2,}\s*$", re.M)


def _stash(text: str, stash: list[str]) -> str:
    stash.append(text)
    return _PLACEHOLDER.format(len(stash) - 1)


def md_to_html(text: str) -> str:
    """Convert a markdown-ish model answer into Telegram HTML."""
    if not text:
        return ""
    stash: list[str] = []

    def fence(match: re.Match[str]) -> str:
        lang = match.group(1).strip()
        body = match.group(2)
        if body.endswith("\n"):
            body = body[:-1]
        escaped = html.escape(body, quote=False)
        klass = f' class="language-{html.escape(lang, quote=True)}"' if lang else ""
        return _stash(f"<pre><code{klass}>{escaped}</code></pre>", stash)

    work = _FENCE.sub(fence, text)

    def inline_code(match: re.Match[str]) -> str:
        return _stash(f"<code>{html.escape(match.group(1), quote=False)}</code>", stash)

    work = re.sub(r"`([^`\n]+)`", inline_code, work)

    work = html.escape(work, quote=False)

    def link(match: re.Match[str]) -> str:
        label = match.group(1)
        url = match.group(2).replace('"', "%22")
        return _stash(f'<a href="{url}">{label}</a>', stash)

    work = _LINK.sub(link, work)
    work = _BOLD_STAR.sub(r"<b>\1</b>", work)
    work = _BOLD_UNDER.sub(r"<b>\1</b>", work)
    work = _ITALIC_STAR.sub(r"<i>\1</i>", work)
    work = _ITALIC_UNDER.sub(r"<i>\1</i>", work)
    work = _STRIKE.sub(r"<s>\1</s>", work)
    work = _HEADING.sub(r"<b>\1</b>", work)
    work = _HR.sub("──────", work)

    for index, value in enumerate(stash):
        work = work.replace(_PLACEHOLDER.format(index), value)
    return work.strip()


def strip_html(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text or "")
