#!/usr/bin/env python3
"""List the models your API key can use (free ones first).

    python scripts/models.py            # free models
    python scripts/models.py --all      # everything
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.ai.llm import LLM  # noqa: E402
from app.config import Settings  # noqa: E402


async def main() -> int:
    cfg = Settings.load()
    if not cfg.api_key:
        print("API_KEY is missing in .env")
        return 1
    llm = LLM(cfg)
    models = await llm.list_models(refresh=True)
    if not models:
        print("could not fetch /models from", cfg.base_url)
        await llm.close()
        return 1

    # OpenRouter has free/paid tags; other providers list plain ids.
    show_all = "--all" in sys.argv or "openrouter.ai" not in cfg.base_url
    rows = []
    for model in models:
        model_id = str(model.get("id", ""))
        is_free = model_id.endswith(":free")
        if not show_all and not is_free:
            continue
        context = model.get("context_length") or model.get("top_provider", {}).get("context_length") or 0
        rows.append((is_free, model_id, int(context or 0)))
    rows.sort(key=lambda row: (not row[0], -row[2], row[1]))

    print(f"{len(rows)} models\n")
    for is_free, model_id, context in rows[:120]:
        tag = "free" if is_free else "paid"
        print(f"[{tag}] {model_id:<62} {context:>8} ctx")
    print("\nUse one with:  /model <id>  in Saved Messages, or MODEL=<id> in .env")
    await llm.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
