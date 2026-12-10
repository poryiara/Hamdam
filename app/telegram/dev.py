"""Owner-only self-development commands: /dev, /logs, /restart, /rollback.

Safety model: the model can only read files and stage whole-file replacements.
Changes go to a `dev/<id>` branch, CI must pass, and nothing reaches `main`
until the owner taps the approve button in Telegram.
"""
from __future__ import annotations

import logging
import time
from typing import Any

from telethon import Button

from ..ai.devagent import DevError, DevSession
from ..ai.github import GitHubError, github_from_settings

log = logging.getLogger(__name__)

DEV_USAGE = """**توسعه‌ی خودکار**
`/dev <دستور>` — تغییر را می‌سازد، تست می‌گیرد، دکمه‌ی تأیید می‌فرستد
`/dev on|off` — روشن/خاموش کردن
`/logs [تعداد]` — خواندن لاگ رمزشده‌ی اجرای گیت‌هاب
`/restart` — بستن اجرای فعلی و شروع اجرای تازه
`/rollback` — بازگرداندن آخرین تغییر تأییدشده
"""


async def _enabled(app: Any) -> bool:
    stored = await app.db.get_setting("dev_enabled")
    if stored is None or stored == "":
        return bool(getattr(app.cfg, "dev_enabled", True))
    return str(stored).lower() in {"1", "true", "on", "yes"}


async def cmd_dev(app: Any, event: Any, args: str) -> None:
    args = (args or "").strip()
    if args.lower() in {"on", "off"}:
        await app.db.set_setting("dev_enabled", "true" if args.lower() == "on" else "false")
        await app.reply(event, f"توسعه‌ی خودکار {'روشن' if args.lower() == 'on' else 'خاموش'} شد.")
        return
    if not args or args.lower() in {"help", "راهنما"}:
        state = "روشن" if await _enabled(app) else "خاموش"
        repo = getattr(app.cfg, "gh_repo", "") or "—"
        await app.reply(event, f"وضعیت: **{state}** — ریپو: `{repo}`\n\n{DEV_USAGE}")
        return
    if not await _enabled(app):
        await app.reply(event, "توسعه‌ی خودکار خاموش است. `/dev on` را بزن.")
        return
    gh = github_from_settings(app.cfg)
    if gh is None:
        await app.reply(event, "`GH_TOKEN` یا `GH_REPO` در تنظیمات نیست.")
        return

    notice = await app.reply(event, "⏳ در حال خواندن کد و نوشتن تغییر…")
    try:
        result = await DevSession(gh, app.llm, args).run()
        branch = f"dev/{int(time.time())}"
        await gh.ensure_branch(branch, await gh.default_branch())
        for path, content in result.files.items():
            await gh.put_file(path, content, branch, f"dev: {args[:60]}")
        files = "\n".join(f"• `{p}`" for p in result.files)
        await app.reply(
            event,
            f"**تغییر آماده شد** روی `{branch}`\n\n{files}\n\n{result.summary[:1200]}\n\n"
            "⏳ منتظر نتیجه‌ی تست‌ها…",
        )
        run = await gh.wait_for_branch_run(branch, timeout=240)
        if run is None:
            await app.reply(
                event,
                "اجرای تست‌ها برای این شاخه پیدا نشد (تنظیم `ci.yml` را ببین).",
            )
            return
        passed = run.get("conclusion") == "success"
        verdict = "✅ تست‌ها سبز شد" if passed else f"❌ تست‌ها: {run.get('conclusion')}"
        text = f"{verdict}\n\n{files}\n\n{result.summary[:1200]}"
        if passed:
            buttons = [[
                Button.inline("تأیید و اجرا ✅", f"d:a:{branch}".encode()),
                Button.inline("رد ❌", f"d:r:{branch}".encode()),
            ]]
            await app.send_owner(text + "\n\nاگر تأیید کنی، روی main ادغام و ربات ری‌استارت می‌شود.", buttons=buttons)
        else:
            await app.send_owner(
                text + f"\n\nلاگ تست: https://github.com/{app.cfg.gh_repo}/actions/runs/{run.get('id')}",
                buttons=[[Button.inline("حذف شاخه ❌", f"d:r:{branch}".encode())]],
            )
    except DevError as exc:
        await app.reply(event, f"⚠️ {str(exc)[:800]}")
    except GitHubError as exc:
        await app.reply(event, f"⚠️ خطای گیت‌هاب: {str(exc)[:500]}")
    except Exception as exc:  # noqa: BLE001
        log.exception("dev failed: %s", exc)
        await app.reply(event, f"⚠️ خطا: {str(exc)[:500]}")
    finally:
        await gh.close()


async def cmd_logs(app: Any, event: Any, args: str) -> None:
    gh = github_from_settings(app.cfg)
    if gh is None:
        await app.reply(event, "`GH_TOKEN` یا `GH_REPO` در تنظیمات نیست.")
        return
    lines = 40
    if args.strip().isdigit():
        lines = max(5, min(120, int(args.strip())))
    try:
        if not app.cfg.db_key:
            await app.reply(event, "`DB_KEY` در تنظیمات نیست؛ نمی‌توانم لاگ را باز کنم.")
            return
        text = await gh.decrypt_log(app.cfg.db_key, lines=lines)
        await app.reply(event, f"**{lines} خط آخر لاگ:**\n```\n{text[-3500:]}\n```")
    except GitHubError as exc:
        await app.reply(event, f"لاگ در دسترس نیست: {str(exc)[:300]}")
    finally:
        await gh.close()


async def cmd_restart(app: Any, event: Any, args: str) -> None:
    gh = github_from_settings(app.cfg)
    if gh is None:
        await app.reply(event, "`GH_TOKEN` یا `GH_REPO` در تنظیمات نیست.")
        return
    try:
        await gh.dispatch_live()
        await app.reply(event, "اجرای تازه در صف قرار گرفت؛ نسخه‌ی فعلی بسته می‌شود.")
        cancelled = await gh.cancel_live()
        log.info("restart: queued new run, cancelled %s", cancelled)
    except GitHubError as exc:
        await app.reply(event, f"⚠️ {str(exc)[:300]}")
    finally:
        await gh.close()


async def cmd_rollback(app: Any, event: Any, args: str) -> None:
    gh = github_from_settings(app.cfg)
    if gh is None:
        await app.reply(event, "`GH_TOKEN` یا `GH_REPO` در تنظیمات نیست.")
        return
    sha = await app.db.get_setting("dev_pre_merge_sha")
    if not sha:
        await app.reply(event, "نقطه‌ی بازگشتی ثبت نشده است.")
        return
    try:
        await gh.reset_main(str(sha))
        await gh.dispatch_live()
        await app.db.set_setting("dev_pre_merge_sha", "")
        await app.reply(event, f"به کامیت `{str(sha)[:10]}` برگشتم؛ اجرای تازه در صف است.")
        await gh.cancel_live()
    except GitHubError as exc:
        await app.reply(event, f"⚠️ {str(exc)[:300]}")
    finally:
        await gh.close()


async def on_dev_callback(app: Any, event: Any, data: str) -> bool:
    """Handle `d:a:<branch>` / `d:r:<branch>`. Returns True when consumed."""
    if not data.startswith("d:"):
        return False
    action, _, branch = data[2:].partition(":")
    if not branch.startswith("dev/"):
        await event.answer("شاخه نامعتبر")
        return True
    gh = github_from_settings(app.cfg)
    if gh is None:
        await event.answer("GitHub تنظیم نشده")
        return True
    try:
        if action == "r":
            await gh.delete_branch(branch)
            await event.answer("رد شد")
            await event.edit("❌ رد شد و شاخه پاک شد.")
            return True
        if action != "a":
            await event.answer()
            return True
        previous = await gh.branch_sha("main")
        sha = await gh.merge(branch)
        if not sha:
            await event.answer("چیزی برای ادغام نبود")
            return True
        await app.db.set_setting("dev_pre_merge_sha", previous)
        await gh.delete_branch(branch)
        await event.answer("ادغام شد")
        await event.edit("✅ ادغام شد. ربات ری‌استارت می‌شود…")
        await gh.dispatch_live()
        await app.send_owner(
            f"✅ تغییر روی main رفت (`{sha[:10]}`) و اجرای تازه در صف است.\n"
            "اگر خراب شد: `/rollback`"
        )
        await gh.cancel_live()
    except GitHubError as exc:
        await event.answer("خطا")
        await app.send_owner(f"⚠️ ادغام ناموفق: {str(exc)[:400]}")
    finally:
        await gh.close()
    return True
