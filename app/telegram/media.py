"""Media enrichment: voice transcription, image understanding, text files, TTS."""
from __future__ import annotations

import asyncio
import base64
import logging
import mimetypes
import tempfile
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

TMP = Path(tempfile.gettempdir()) / "hamdam"
TMP.mkdir(parents=True, exist_ok=True)
TEXT_EXT = {".txt", ".md", ".json", ".csv", ".py", ".js", ".ts", ".yaml", ".yml", ".toml", ".ini", ".log", ".html", ".xml", ".sql"}


async def enrich(app: Any, event: Any) -> str:
    """Turn a media message into text the model can reason about."""
    message = event.message
    try:
        if message.voice or message.video_note:
            return await _voice(app, message)
        if message.photo and app.cfg.vision:
            return await _photo(app, message)
        if message.audio:
            caption = await _voice(app, message)
            return caption or f"[فایل صوتی: {getattr(message.file, 'name', 'audio')}]"
        if message.video:
            return f"[ویدیو: {getattr(message.file, 'duration', 0) or 0} ثانیه]"
        if message.document:
            return await _document(message)
        if message.sticker:
            emoji = getattr(message.sticker, "emoji", "") or ""
            return f"[استیکر {emoji}]".strip()
        if message.poll:
            question = getattr(message.poll, "question", "")
            return f"[نظرسنجی: {question}]"
        if message.contact:
            name = " ".join(
                filter(None, [message.contact.first_name, message.contact.last_name])
            )
            return f"[مخاطب: {name} — {message.contact.phone_number}]"
        if message.geo:
            return f"[موقعیت مکانی: {message.geo.lat}, {message.geo.long}]"
    except Exception as exc:  # noqa: BLE001
        log.warning("media enrich failed: %s", exc)
    return ""


async def _voice(app: Any, message: Any) -> str:
    suffix = ".mp4" if message.video_note else ".ogg"
    path = TMP / f"voice_{message.id}_{int(asyncio.get_event_loop().time())}{suffix}"
    try:
        downloaded = await message.download_media(file=str(path))
        if not downloaded:
            return "[پیام صوتی — دانلود ناموفق]"
        text = await app.llm.transcribe(Path(downloaded))
    finally:
        path.unlink(missing_ok=True)
    if not text:
        return "[پیام صوتی — تبدیل به متن فعال نیست یا خالی بود]"
    return f"[متن پیام صوتی]: {text}"


async def _photo(app: Any, message: Any) -> str:
    path = TMP / f"photo_{message.id}.jpg"
    try:
        downloaded = await message.download_media(file=str(path))
        if not downloaded:
            return "[تصویر — دانلود ناموفق]"
        raw = Path(downloaded).read_bytes()
        if len(raw) > 6_000_000:
            raw = raw[:6_000_000]
        b64 = base64.b64encode(raw).decode()
        prompt = (
            "این تصویر را دقیق توصیف کن: چه چیزی دیده می‌شود، متن‌های مهم داخل تصویر را "
            "عیناً بخوان، و اگر سؤال یا نکته مهمی هست بگو. فارسی و کوتاه."
        )
        result = await app.llm.vision(prompt, b64, "image/jpeg")
        description = (result.text or "").strip()
    except Exception as exc:  # noqa: BLE001
        log.warning("vision failed: %s", exc)
        description = ""
    finally:
        path.unlink(missing_ok=True)
    if not description:
        return "[تصویر — مدل بینایی در دسترس نبود]"
    return f"[توضیح تصویر]: {description}"


async def _document(message: Any) -> str:
    name = getattr(message.file, "name", "") or "file"
    suffix = Path(name).suffix.lower()
    mime = getattr(message.file, "mime_type", "") or mimetypes.guess_type(name)[0] or ""
    if suffix not in TEXT_EXT and "text/" not in mime and "json" not in mime:
        size = getattr(message.file, "size", 0) or 0
        return f"[فایل پیوست: {name} — {size} بایت]"
    path = TMP / (f"doc_{message.id}_{name}")[:120]
    try:
        downloaded = await message.download_media(file=str(path))
        if not downloaded:
            return f"[فایل: {name} — دانلود ناموفق]"
        data = Path(downloaded).read_text(encoding="utf-8", errors="ignore")
    finally:
        path.unlink(missing_ok=True)
    return f"[محتوای فایل {name}]:\n{data[:15000]}"


async def send_voice(app: Any, chat_id: int, text: str) -> None:
    try:
        import edge_tts  # type: ignore
    except ImportError:
        log.info("edge-tts not installed, skipping voice reply")
        return
    clean = text.strip()
    if not clean:
        return
    path = TMP / f"tts_{chat_id}_{int(asyncio.get_event_loop().time())}.mp3"
    try:
        communicator = edge_tts.Communicate(clean[:2500], app.cfg.tts_voice)
        await communicator.save(str(path))
        await app.client.send_file(
            await app.entity(chat_id), str(path), voice_note=False, caption=""
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("tts failed: %s", exc)
    finally:
        path.unlink(missing_ok=True)
