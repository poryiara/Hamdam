#!/usr/bin/env python3
"""One-time Telegram login -> prints SESSION_STRING and stores it in .env.

Run from the project root:
    python scripts/login.py
"""
from __future__ import annotations

import asyncio
import getpass
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402
from telethon import TelegramClient  # noqa: E402
from telethon.errors import SessionPasswordNeededError  # noqa: E402
from telethon.sessions import StringSession  # noqa: E402

BANNER = """
────────────────────────────────────────────
  ورود به تلگرام برای ساخت SESSION_STRING
  کد را از خود اپ تلگرام بخوان (نه پیامک).
────────────────────────────────────────────
"""


def ask(label: str, current: str = "") -> str:
    if current:
        return current
    value = input(f"{label}: ").strip()
    if not value:
        print("این مقدار لازم است.")
        raise SystemExit(1)
    return value


def save_env(session: str) -> Path | None:
    env_path = ROOT / ".env"
    if not env_path.exists():
        example = ROOT / ".env.example"
        if example.exists():
            env_path.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
        else:
            env_path.write_text("", encoding="utf-8")
    text = env_path.read_text(encoding="utf-8")
    line = f"SESSION_STRING={session}"
    if re.search(r"^SESSION_STRING=.*$", text, flags=re.M):
        text = re.sub(r"^SESSION_STRING=.*$", line, text, flags=re.M)
    else:
        text = text.rstrip("\n") + "\n" + line + "\n"
    env_path.write_text(text, encoding="utf-8")
    return env_path


async def main() -> int:
    load_dotenv(ROOT / ".env")
    print(BANNER)
    api_id_raw = ask("API_ID (از my.telegram.org)", os.getenv("API_ID", ""))
    api_hash = ask("API_HASH", os.getenv("API_HASH", ""))
    phone = ask("شماره موبایل با کد کشور (+98...)", os.getenv("PHONE", ""))
    try:
        api_id = int(api_id_raw)
    except ValueError:
        print("API_ID باید عدد باشد.")
        return 1

    client = TelegramClient(
        StringSession(),
        api_id,
        api_hash,
        device_model="Desktop",
        system_version="Windows 10",
        app_version="4.16.8",
        lang_code="en",
        system_lang_code="en",
    )
    await client.connect()
    if not await client.is_user_authorized():
        sent = await client.send_code_request(phone)
        code = input("کد ورود (۵ رقمی): ").strip().replace(" ", "").replace("-", "")
        try:
            await client.sign_in(phone=phone, code=code, phone_code_hash=sent.phone_code_hash)
        except SessionPasswordNeededError:
            password = getpass.getpass("رمز دو مرحله‌ای (خالی اگر نداری): ")
            await client.sign_in(password=password)

    me = await client.get_me()
    session = StringSession.save(client.session)
    print("\n✅ وارد شدی:", me.first_name or "", f"@{me.username}" if me.username else "")
    print("USER_ID:", me.id)
    print("\nSESSION_STRING:\n")
    print(session)
    print()

    (ROOT / "data").mkdir(exist_ok=True)
    (ROOT / "data" / "session.txt").write_text(session + "\n", encoding="utf-8")
    written = save_env(session)
    if written:
        print(f"در {written} ذخیره شد. حالا: python -m app.main")
    else:
        print("این رشته را در .env بگذار: SESSION_STRING=...")
    await client.disconnect()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        print("\nلغو شد.")
