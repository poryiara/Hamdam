"""Entry point: `python -m app.main`."""
from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import time
from datetime import datetime

from . import health
from .ai.router import RouterLLM
from .ai.llm import LLM
from .ai.memory import MemoryService
from .config import ROOT, Settings
from .db import Database
from .telegram.client import Hamdam
from .utils import tzinfo

log = logging.getLogger("hamdam")


async def _lifecycle_notice(
    app: Hamdam, head: str, key: str, min_gap: float = 600.0
) -> None:
    """Tell the owner in Saved Messages, but never spam a restart loop."""
    try:
        last = float(await app.db.get_setting(key) or 0.0)
        if last and time.time() - last < min_gap:
            return
    except Exception:  # noqa: BLE001 - a broken setting must not block the notice
        pass
    try:
        stamp = datetime.now(tzinfo(app.cfg.timezone)).strftime("%H:%M")
        await asyncio.wait_for(
            app.send_owner(f"{head} — ساعت {stamp} به وقت تهران."),
            timeout=20,
        )
        await app.db.set_setting(key, str(time.time()))
    except Exception as exc:  # noqa: BLE001
        log.debug("lifecycle notice failed: %s", exc)


def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
    )
    logging.getLogger("telethon").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


async def _health_ticker(app: Hamdam) -> None:
    while True:
        try:
            health.update(
                status="running",
                answered=app.STATS.get("answered", 0),
                model=app.llm._resolved or app.llm.model,  # noqa: SLF001 - display only
            )
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(30)


async def run() -> int:
    cfg = Settings.load()
    setup_logging(cfg.log_level)

    problems = cfg.validate()
    if problems:
        log.error("configuration is incomplete:")
        for problem in problems:
            log.error("  - %s", problem)
        log.error("copy .env.example to .env and fill it in, then run again")
        return 2

    db = Database(cfg.db_file)
    await db.open()

    stored_model = await db.get_setting("model")
    if stored_model:
        cfg.model = stored_model
    for attr in ("voice_replies", "search", "stream_replies", "smart_route"):
        stored = await db.get_setting(attr)
        if stored:
            setattr(cfg, attr, stored == "1")
    stored_mode = await db.get_setting("dm_mode")
    if stored_mode:
        cfg.dm_mode = stored_mode

    secondary_cfg = cfg.secondary()
    primary = LLM(cfg)
    secondary = LLM(secondary_cfg) if secondary_cfg else None
    llm = RouterLLM(cfg, primary, secondary)
    forced = await db.get_setting("forced_provider")
    if forced:
        llm.set_forced(str(forced))
    memory = MemoryService(db, llm, cfg)
    if secondary is not None:
        log.info(
            "second provider ready: %s (%s) — deep route + failover",
            secondary_cfg.model,
            secondary_cfg.base_url,
        )
    app = Hamdam(cfg, db, llm, memory)

    port = cfg.health_port
    host = "0.0.0.0" if os.getenv("PORT") else "127.0.0.1"
    server = health.start(port, host)
    health.update(status="connecting")

    try:
        await asyncio.wait_for(app.start(), timeout=90)
    except Exception as exc:  # noqa: BLE001
        log.error("could not start: %s", exc)
        await db.close()
        await llm.close()
        if server:
            server.shutdown()
        return 1

    try:
        model = await asyncio.wait_for(llm.resolve_model(), timeout=30)
        health.update(status="running", model=model)
        log.info("model: %s", model)
        if cfg.gh_repo:
            log.info("github: %s (dev=%s)", cfg.gh_repo, cfg.dev_enabled)
    except Exception as exc:  # noqa: BLE001
        log.warning("model resolution failed (%s); set MODEL in .env", exc)

    app._background.append(asyncio.create_task(_health_ticker(app)))

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except (NotImplementedError, RuntimeError):
            pass

    log.info("hamdam is live — %s", ROOT)
    await _lifecycle_notice(app, "🟢 همدم روشن شد", "notice:started")
    run_task = asyncio.create_task(app.run())
    stop_task = asyncio.create_task(stop_event.wait())
    try:
        done, _ = await asyncio.wait({run_task, stop_task}, return_when=asyncio.FIRST_COMPLETED)
        if stop_task in done and not run_task.done():
            log.info("shutdown requested")
            health.update(status="stopping")
            await _lifecycle_notice(
                app, "🔴 همدم خاموش می‌شود", "notice:stopped", min_gap=60.0
            )
            await app.shutdown()
            try:
                await asyncio.wait_for(app.client.disconnect(), timeout=15)
            except Exception:  # noqa: BLE001
                pass
            try:
                await asyncio.wait_for(run_task, timeout=15)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                run_task.cancel()
    finally:
        stop_task.cancel()
        await app.stop()
        await llm.close()
        await db.close()
        if server:
            server.shutdown()
        log.info("bye")
    return 0


def main() -> None:
    try:
        raise SystemExit(asyncio.run(run()))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
