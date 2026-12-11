"""Send one message from the bot account to the owner's Saved Messages.

Used by the notice workflow right after a deploy, while the live bot is
stopped, so the same Telegram session is never open in two places.
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from telethon import TelegramClient  # noqa: E402
from telethon.sessions import StringSession  # noqa: E402

from app.config import Settings  # noqa: E402


async def main() -> int:
    cfg = Settings.load()
    text = (os.environ.get("NOTICE_TEXT") or "").strip()
    if not cfg.session_string or not cfg.api_id:
        print("SESSION_STRING or API_ID missing")
        return 1
    if not text:
        print("NOTICE_TEXT is empty")
        return 1
    client = TelegramClient(StringSession(cfg.session_string), cfg.api_id, cfg.api_hash)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            print("session is not authorized")
            return 1
        for chunk in [text[i : i + 3900] for i in range(0, len(text), 3900)]:
            await client.send_message("me", chunk)
        print("notice sent")
        return 0
    finally:
        await client.disconnect()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
