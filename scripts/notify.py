#!/usr/bin/env python3
"""Send a message to the owner's Saved Messages using the stored session.

Usage: python scripts/notify.py "متن پیام"
Used by the outside coder to tell Porya what happened.
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _env() -> dict[str, str]:
    values: dict[str, str] = {}
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip().strip('"').strip("'")
    values.update({k: v for k, v in os.environ.items() if v})
    return values


async def main() -> None:
    text = " ".join(sys.argv[1:]).strip()
    if not text:
        raise SystemExit('usage: notify.py "message"')
    env = _env()
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    client = TelegramClient(
        StringSession(env["SESSION_STRING"]),
        int(env["API_ID"]),
        env["API_HASH"],
    )
    await client.connect()
    if not await client.is_user_authorized():
        raise SystemExit("session is not authorized")
    await client.send_message("me", text[:4000])
    await client.disconnect()
    print("sent")


if __name__ == "__main__":
    asyncio.run(main())
