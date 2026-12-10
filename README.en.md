# Hamdam — a personal AI for Telegram

A self-hosted AI that connects to your own Telegram account, chats with you in **Saved Messages**, answers your **DMs**, remembers what it learns, and runs 24/7 on a small server.

Built with Telethon and any OpenAI-compatible model provider (OpenRouter, OpenAI, Groq, local vLLM…).

## Highlights

- Saved Messages chat with streaming replies and human-like typing
- Permanent memory in SQLite: facts, rolling summaries, per-person notes
- Learns your writing style (`/style`) and can reply in your voice (`ghost` mode)
- DM modes: `auto`, `suggest` (approve with buttons), `ghost`, `off`
- Voice notes → text (Whisper via Groq/OpenAI), images → description, text files → context
- Web search, page reading, reminders, backups, usage stats
- Mention-only group replies, rate limits, per-chat cooldowns, loop guard

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python scripts/login.py          # creates SESSION_STRING
cp .env.example .env && nano .env
python -m app.main
```

Then open Telegram → Saved Messages → say hi. `/help` lists every command.

## Deploy

`Dockerfile`, `docker-compose.yml`, `fly.toml`, `render.yaml`, `railway.json`, `Procfile` and a systemd unit in `deploy/` are included. Full Persian guide with trade-offs: [README.md](README.md).

Free PaaS tiers usually have ephemeral disks — for real long-term memory use Fly.io with a volume or a cheap VPS.

## Security

`SESSION_STRING` is a full account credential. Never commit `.env` or `data/`. If leaked, terminate the session in Telegram → Devices.

## License

MIT.
