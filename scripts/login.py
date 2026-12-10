#!/usr/bin/env python3
"""One-time Telegram login -> SESSION_STRING in .env.

Interactive:
    python scripts/login.py

Headless (useful from a phone / remote shell), two steps:
    python scripts/login.py --request --phone +98912...
    python scripts/login.py --code 12345
    python scripts/login.py --code 12345 --password "2fa-pass"
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import json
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

STATE = ROOT / "data" / "login_state.json"

BANNER = """
────────────────────────────────────────────
  ورود به تلگرام برای ساخت SESSION_STRING
  کد را از خود اپ تلگرام بخوان (نه پیامک).
────────────────────────────────────────────
"""


def make_client(api_id: int, api_hash: str, session: StringSession) -> TelegramClient:
    return TelegramClient(
        session,
        api_id,
        api_hash,
        device_model="Desktop",
        system_version="Windows 10",
        app_version="4.16.8",
        lang_code="en",
        system_lang_code="en",
    )


def save_env(session: str) -> Path:
    env_path = ROOT / ".env"
    if not env_path.exists():
        example = ROOT / ".env.example"
        env_path.write_text(
            example.read_text(encoding="utf-8") if example.exists() else "", encoding="utf-8"
        )
    text = env_path.read_text(encoding="utf-8")
    line = f"SESSION_STRING={session}"
    if re.search(r"^SESSION_STRING=.*$", text, flags=re.M):
        text = re.sub(r"^SESSION_STRING=.*$", line, text, flags=re.M)
    else:
        text = text.rstrip("\n") + "\n" + line + "\n"
    env_path.write_text(text, encoding="utf-8")
    return env_path


def finish(client: TelegramClient, me) -> None:
    session = StringSession.save(client.session)
    print("\n✅ وارد شدی:", me.first_name or "", f"@{me.username}" if me.username else "")
    print("USER_ID:", me.id)
    print("\nSESSION_STRING:\n")
    print(session)
    print()
    (ROOT / "data").mkdir(exist_ok=True)
    (ROOT / "data" / "session.txt").write_text(session + "\n", encoding="utf-8")
    written = save_env(session)
    STATE.unlink(missing_ok=True)
    print(f"در {written} ذخیره شد. حالا: python -m app.main")


def credentials() -> tuple[int, str]:
    api_id_raw = os.getenv("API_ID") or input("API_ID (از my.telegram.org): ").strip()
    api_hash = os.getenv("API_HASH") or input("API_HASH: ").strip()
    try:
        api_id = int(api_id_raw)
    except ValueError:
        print("API_ID باید عدد باشد.")
        raise SystemExit(1)
    if not api_hash:
        print("API_HASH لازم است.")
        raise SystemExit(1)
    return api_id, api_hash


async def interactive(api_id: int, api_hash: str) -> int:
    phone = os.getenv("PHONE") or input("شماره موبایل با کد کشور (+98...): ").strip()
    client = make_client(api_id, api_hash, StringSession())
    await client.connect()
    if not await client.is_user_authorized():
        sent = await client.send_code_request(phone)
        code = input("کد ورود (۵ رقمی): ").strip().replace(" ", "").replace("-", "")
        try:
            await client.sign_in(phone=phone, code=code, phone_code_hash=sent.phone_code_hash)
        except SessionPasswordNeededError:
            await client.sign_in(password=getpass.getpass("رمز دو مرحله‌ای: "))
    me = await client.get_me()
    finish(client, me)
    await client.disconnect()
    return 0


async def request_code(api_id: int, api_hash: str, phone: str) -> int:
    client = make_client(api_id, api_hash, StringSession())
    await client.connect()
    if await client.is_user_authorized():
        finish(client, await client.get_me())
        await client.disconnect()
        return 0
    sent = await client.send_code_request(phone)
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(
        json.dumps(
            {
                "session": StringSession.save(client.session),
                "phone": phone,
                "hash": sent.phone_code_hash,
            }
        ),
        encoding="utf-8",
    )
    await client.disconnect()
    print("کد به اپ تلگرام فرستاده شد. حالا:")
    print(f"  python scripts/login.py --code <CODE>   # و اگر دو مرحله‌ای داری: --password ...")
    return 0


async def submit_code(
    api_id: int, api_hash: str, code: str, password: str | None
) -> int:
    if not STATE.exists():
        print("اول این را بزن: python scripts/login.py --request --phone +98912...")
        return 1
    state = json.loads(STATE.read_text(encoding="utf-8"))
    session = StringSession(state["session"])
    client = make_client(api_id, api_hash, session)
    await client.connect()
    if not await client.is_user_authorized():
        try:
            await client.sign_in(
                phone=state["phone"], code=code, phone_code_hash=state["hash"]
            )
        except SessionPasswordNeededError:
            if not password:
                print("این اکانت رمز دو مرحله‌ای دارد. با --password بزن.")
                await client.disconnect()
                return 1
            await client.sign_in(password=password)
    finish(client, await client.get_me())
    await client.disconnect()
    return 0


def main() -> int:
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description="Telegram login for Hamdam")
    parser.add_argument("--request", action="store_true", help="send the login code")
    parser.add_argument("--phone", default="", help="phone number with country code")
    parser.add_argument("--code", default="", help="login code from Telegram")
    parser.add_argument("--password", default="", help="2FA password")
    args = parser.parse_args()
    print(BANNER)
    api_id, api_hash = credentials()
    if args.request:
        if not args.phone:
            print("--phone لازم است.")
            return 1
        return asyncio.run(request_code(api_id, api_hash, args.phone))
    if args.code:
        return asyncio.run(submit_code(api_id, api_hash, args.code, args.password or None))
    return asyncio.run(interactive(api_id, api_hash))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nلغو شد.")
