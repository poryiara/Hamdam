"""SQLite storage: conversations, memories, profiles, summaries, reminders."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Iterable, Sequence

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id    INTEGER NOT NULL,
    msg_id     INTEGER,
    role       TEXT NOT NULL,           -- user | assistant | owner | system
    text       TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_chat ON messages(chat_id, id);

CREATE TABLE IF NOT EXISTS memories (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id    INTEGER,                 -- NULL = global fact about the owner
    text       TEXT NOT NULL,
    tags       TEXT NOT NULL DEFAULT '',
    weight     REAL NOT NULL DEFAULT 1.0,
    created_at REAL NOT NULL,
    UNIQUE(chat_id, text)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_memories_unique
    ON memories(COALESCE(chat_id, 0), text);

CREATE TABLE IF NOT EXISTS profiles (
    chat_id    INTEGER PRIMARY KEY,
    title      TEXT NOT NULL DEFAULT '',
    username   TEXT NOT NULL DEFAULT '',
    mode       TEXT NOT NULL DEFAULT '',   -- '' | auto | suggest | off
    notes      TEXT NOT NULL DEFAULT '',
    last_seen  REAL NOT NULL DEFAULT 0,
    msg_count  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS summaries (
    chat_id    INTEGER PRIMARY KEY,
    summary    TEXT NOT NULL DEFAULT '',
    upto_id    INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reminders (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id    INTEGER NOT NULL,
    text       TEXT NOT NULL,
    due_at     REAL NOT NULL,
    sent       INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(sent, due_at);

CREATE TABLE IF NOT EXISTS usage (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id           INTEGER,
    model             TEXT,
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    created_at        REAL NOT NULL
);
"""


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._db: aiosqlite.Connection | None = None

    # ------------------------------------------------------------------ setup
    async def open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = await aiosqlite.connect(self.path)
        self._db.row_factory = aiosqlite.Row
        await self._db.execute("PRAGMA journal_mode=WAL")
        await self._db.execute("PRAGMA synchronous=NORMAL")
        await self._db.executescript(SCHEMA)
        await self._db.commit()

    async def close(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    @property
    def db(self) -> aiosqlite.Connection:
        if self._db is None:
            raise RuntimeError("database is not open")
        return self._db

    # --------------------------------------------------------------- messages
    async def add_message(self, chat_id: int, role: str, text: str, msg_id: int | None = None) -> int:
        text = (text or "").strip()
        if not text:
            return 0
        cur = await self.db.execute(
            "INSERT INTO messages(chat_id, msg_id, role, text, created_at) VALUES(?,?,?,?,?)",
            (chat_id, msg_id, role, text[:8000], time.time()),
        )
        await self.db.commit()
        return int(cur.lastrowid or 0)

    async def recent_messages(self, chat_id: int, limit: int = 26) -> list[dict[str, Any]]:
        cur = await self.db.execute(
            "SELECT id, role, text, msg_id, created_at FROM messages "
            "WHERE chat_id=? AND role IN ('user','assistant','owner') "
            "ORDER BY id DESC LIMIT ?",
            (chat_id, max(1, limit)),
        )
        rows = await cur.fetchall()
        return [dict(r) for r in reversed(rows)]

    async def messages_after(self, chat_id: int, after_id: int, limit: int = 60) -> list[dict[str, Any]]:
        cur = await self.db.execute(
            "SELECT id, role, text, msg_id, created_at FROM messages "
            "WHERE chat_id=? AND id>? AND role IN ('user','assistant','owner') "
            "ORDER BY id ASC LIMIT ?",
            (chat_id, after_id, limit),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def count_messages(self, chat_id: int) -> int:
        cur = await self.db.execute("SELECT COUNT(*) AS c FROM messages WHERE chat_id=?", (chat_id,))
        row = await cur.fetchone()
        return int(row["c"]) if row else 0

    async def clear_messages(self, chat_id: int) -> int:
        cur = await self.db.execute("DELETE FROM messages WHERE chat_id=?", (chat_id,))
        await self.db.commit()
        return cur.rowcount or 0

    async def last_owner_message_at(self, chat_id: int) -> float:
        cur = await self.db.execute(
            "SELECT MAX(created_at) AS t FROM messages WHERE chat_id=? AND role='owner'",
            (chat_id,),
        )
        row = await cur.fetchone()
        return float(row["t"]) if row and row["t"] else 0.0

    async def assistant_replies_last_hour(self, chat_id: int) -> int:
        cur = await self.db.execute(
            "SELECT COUNT(*) AS c FROM messages WHERE chat_id=? AND role='assistant' AND created_at>?",
            (chat_id, time.time() - 3600),
        )
        row = await cur.fetchone()
        return int(row["c"]) if row else 0

    async def owner_voice_samples(self, limit: int = 150) -> list[str]:
        cur = await self.db.execute(
            "SELECT text FROM messages WHERE role='owner' AND length(text)>25 "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        return [r["text"] for r in await cur.fetchall()]

    async def message_by_id(self, message_id: int) -> dict[str, Any] | None:
        cur = await self.db.execute("SELECT * FROM messages WHERE id=?", (message_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def set_message_role(self, message_id: int, role: str) -> None:
        await self.db.execute("UPDATE messages SET role=? WHERE id=?", (role, message_id))
        await self.db.commit()

    async def delete_message(self, message_id: int) -> bool:
        cur = await self.db.execute("DELETE FROM messages WHERE id=?", (message_id,))
        await self.db.commit()
        return bool(cur.rowcount)

    async def checkpoint(self) -> None:
        """Flush the WAL so the .db file is a complete backup."""
        try:
            await self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            await self.db.commit()
        except Exception:  # noqa: BLE001 - checkpoint is best effort
            pass

    # --------------------------------------------------------------- memories
    async def add_memory(self, text: str, chat_id: int | None = None, tags: str = "") -> bool:
        text = " ".join((text or "").split())
        if len(text) < 3:
            return False
        cur = await self.db.execute(
            "INSERT OR IGNORE INTO memories(chat_id, text, tags, created_at) VALUES(?,?,?,?)",
            (chat_id, text[:1200], tags[:200], time.time()),
        )
        await self.db.commit()
        return bool(cur.rowcount)

    async def memories(
        self, chat_id: int | None, limit: int = 60, local_only: bool = False
    ) -> list[dict[str, Any]]:
        if chat_id is not None and local_only:
            cur = await self.db.execute(
                "SELECT id, chat_id, text, tags, weight, created_at FROM memories "
                "WHERE chat_id=? ORDER BY weight DESC, id DESC LIMIT ?",
                (chat_id, limit),
            )
            return [dict(r) for r in await cur.fetchall()]
        if chat_id is None:
            cur = await self.db.execute(
                "SELECT id, chat_id, text, tags, weight, created_at FROM memories "
                "WHERE chat_id IS NULL ORDER BY weight DESC, id DESC LIMIT ?",
                (limit,),
            )
        else:
            cur = await self.db.execute(
                "SELECT id, chat_id, text, tags, weight, created_at FROM memories "
                "WHERE chat_id IS NULL OR chat_id=? ORDER BY chat_id IS NULL DESC, weight DESC, id DESC LIMIT ?",
                (chat_id, limit),
            )
        return [dict(r) for r in await cur.fetchall()]

    async def delete_memory(self, memory_id: int) -> bool:
        cur = await self.db.execute("DELETE FROM memories WHERE id=?", (memory_id,))
        await self.db.commit()
        return bool(cur.rowcount)

    async def clear_memories(self, chat_id: int | None = None) -> int:
        if chat_id is None:
            cur = await self.db.execute("DELETE FROM memories")
        else:
            cur = await self.db.execute("DELETE FROM memories WHERE chat_id=?", (chat_id,))
        await self.db.commit()
        return cur.rowcount or 0

    async def search_memories(self, query: str, chat_id: int | None = None, limit: int = 8) -> list[str]:
        words = [w for w in query.split() if len(w) > 2][:6]
        if not words:
            return []
        like = " OR ".join("text LIKE ?" for _ in words)
        params: list[Any] = [f"%{w}%" for w in words]
        sql = f"SELECT text FROM memories WHERE ({like})"
        if chat_id is not None:
            sql += " AND (chat_id IS NULL OR chat_id=?)"
            params.append(chat_id)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        cur = await self.db.execute(sql, params)
        return [r["text"] for r in await cur.fetchall()]

    # --------------------------------------------------------------- profiles
    async def upsert_profile(self, chat_id: int, *, title: str = "", username: str = "") -> None:
        await self.db.execute(
            "INSERT INTO profiles(chat_id, title, username, last_seen, msg_count) VALUES(?,?,?,?,1) "
            "ON CONFLICT(chat_id) DO UPDATE SET "
            "title=CASE WHEN excluded.title<>'' THEN excluded.title ELSE profiles.title END, "
            "username=CASE WHEN excluded.username<>'' THEN excluded.username ELSE profiles.username END, "
            "last_seen=excluded.last_seen, msg_count=profiles.msg_count+1",
            (chat_id, title, username, time.time()),
        )
        await self.db.commit()

    async def profile(self, chat_id: int) -> dict[str, Any]:
        cur = await self.db.execute("SELECT * FROM profiles WHERE chat_id=?", (chat_id,))
        row = await cur.fetchone()
        return dict(row) if row else {}

    async def set_profile_mode(self, chat_id: int, mode: str) -> None:
        await self.db.execute(
            "INSERT INTO profiles(chat_id, mode) VALUES(?,?) "
            "ON CONFLICT(chat_id) DO UPDATE SET mode=excluded.mode",
            (chat_id, mode),
        )
        await self.db.commit()

    async def find_profiles(self, query: str, limit: int = 8) -> list[dict[str, Any]]:
        q = f"%{(query or '').strip()}%"
        cur = await self.db.execute(
            "SELECT * FROM profiles WHERE title LIKE ? OR username LIKE ? "
            "ORDER BY last_seen DESC LIMIT ?",
            (q, q, limit),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def recent_owner_chats(self, since: float, limit: int = 8) -> list[dict[str, Any]]:
        """Chats where the owner himself typed something since `since`."""
        cur = await self.db.execute(
            "SELECT m.chat_id AS chat_id, MAX(m.created_at) AS t, "
            "p.title AS title, p.username AS username "
            "FROM messages m LEFT JOIN profiles p ON p.chat_id = m.chat_id "
            "WHERE m.role='owner' AND m.created_at >= ? "
            "GROUP BY m.chat_id ORDER BY t DESC LIMIT ?",
            (since, limit),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def activity_since(self, since: float, limit: int = 12) -> list[dict[str, Any]]:
        """Per-chat message counts since a timestamp, newest activity first."""
        cur = await self.db.execute(
            "SELECT m.chat_id AS chat_id, "
            "SUM(CASE WHEN m.role='user' THEN 1 ELSE 0 END) AS incoming, "
            "SUM(CASE WHEN m.role='assistant' THEN 1 ELSE 0 END) AS replies, "
            "SUM(CASE WHEN m.role='owner' THEN 1 ELSE 0 END) AS owner_msgs, "
            "MAX(m.created_at) AS last_at, p.title AS title, p.username AS username, "
            "(SELECT x.role FROM messages x WHERE x.chat_id = m.chat_id "
            " ORDER BY x.id DESC LIMIT 1) AS last_role "
            "FROM messages m LEFT JOIN profiles p ON p.chat_id = m.chat_id "
            "WHERE m.created_at >= ? GROUP BY m.chat_id ORDER BY last_at DESC LIMIT ?",
            (since, limit),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def last_sent_chats(
        self, limit: int = 5, exclude: int | None = None
    ) -> list[dict[str, Any]]:
        """Chats something was actually sent to, by the owner or by the bot.

        The bot replies on the owner's behalf, so "who did I message last"
        must count those too; otherwise the busiest chat wins the answer.
        """
        cur = await self.db.execute(
            "SELECT m.chat_id AS chat_id, MAX(m.created_at) AS t, "
            "p.title AS title, p.username AS username, "
            "(SELECT x.role FROM messages x WHERE x.chat_id = m.chat_id "
            " AND x.role IN ('owner','assistant') ORDER BY x.id DESC LIMIT 1) AS who "
            "FROM messages m LEFT JOIN profiles p ON p.chat_id = m.chat_id "
            "WHERE m.role IN ('owner','assistant') AND (? IS NULL OR m.chat_id <> ?) "
            "GROUP BY m.chat_id ORDER BY t DESC LIMIT ?",
            (exclude, exclude, limit),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def profiles_by_mode(self, mode: str, limit: int = 20) -> list[dict[str, Any]]:
        cur = await self.db.execute(
            "SELECT * FROM profiles WHERE mode=? ORDER BY last_seen DESC LIMIT ?",
            (mode, limit),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def set_profile_notes(self, chat_id: int, notes: str) -> None:
        await self.db.execute(
            "INSERT INTO profiles(chat_id, notes) VALUES(?,?) "
            "ON CONFLICT(chat_id) DO UPDATE SET notes=excluded.notes",
            (chat_id, notes[:3000]),
        )
        await self.db.commit()

    # -------------------------------------------------------------- summaries
    async def summary(self, chat_id: int) -> dict[str, Any]:
        cur = await self.db.execute("SELECT * FROM summaries WHERE chat_id=?", (chat_id,))
        row = await cur.fetchone()
        return dict(row) if row else {"chat_id": chat_id, "summary": "", "upto_id": 0, "updated_at": 0}

    async def set_summary(self, chat_id: int, summary: str, upto_id: int) -> None:
        await self.db.execute(
            "INSERT INTO summaries(chat_id, summary, upto_id, updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(chat_id) DO UPDATE SET summary=excluded.summary, "
            "upto_id=excluded.upto_id, updated_at=excluded.updated_at",
            (chat_id, summary[:6000], upto_id, time.time()),
        )
        await self.db.commit()

    # --------------------------------------------------------------- settings
    async def get_setting(self, key: str, default: str = "") -> str:
        cur = await self.db.execute("SELECT value FROM settings WHERE key=?", (key,))
        row = await cur.fetchone()
        return str(row["value"]) if row else default

    async def set_setting(self, key: str, value: str) -> None:
        await self.db.execute(
            "INSERT INTO settings(key, value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )
        await self.db.commit()

    # -------------------------------------------------------------- reminders
    async def add_reminder(self, chat_id: int, text: str, due_at: float) -> int:
        cur = await self.db.execute(
            "INSERT INTO reminders(chat_id, text, due_at, created_at) VALUES(?,?,?,?)",
            (chat_id, text[:1000], due_at, time.time()),
        )
        await self.db.commit()
        return int(cur.lastrowid or 0)

    async def due_reminders(self, now: float | None = None) -> list[dict[str, Any]]:
        cur = await self.db.execute(
            "SELECT * FROM reminders WHERE sent=0 AND due_at<=? ORDER BY due_at ASC LIMIT 20",
            (now if now is not None else time.time(),),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def mark_reminder_sent(self, reminder_id: int) -> None:
        await self.db.execute("UPDATE reminders SET sent=1 WHERE id=?", (reminder_id,))
        await self.db.commit()

    async def pending_reminders(self, chat_id: int | None = None) -> list[dict[str, Any]]:
        if chat_id is None:
            cur = await self.db.execute("SELECT * FROM reminders WHERE sent=0 ORDER BY due_at ASC LIMIT 30")
        else:
            cur = await self.db.execute(
                "SELECT * FROM reminders WHERE sent=0 AND chat_id=? ORDER BY due_at ASC LIMIT 30",
                (chat_id,),
            )
        return [dict(r) for r in await cur.fetchall()]

    async def delete_reminder(self, reminder_id: int, chat_id: int | None = None) -> bool:
        if chat_id is None:
            cur = await self.db.execute("DELETE FROM reminders WHERE id=?", (reminder_id,))
        else:
            cur = await self.db.execute(
                "DELETE FROM reminders WHERE id=? AND chat_id=?", (reminder_id, chat_id)
            )
        await self.db.commit()
        return bool(cur.rowcount)

    # ------------------------------------------------------------------- usage
    async def log_usage(self, chat_id: int, model: str, prompt_tokens: int, completion_tokens: int) -> None:
        await self.db.execute(
            "INSERT INTO usage(chat_id, model, prompt_tokens, completion_tokens, created_at) VALUES(?,?,?,?,?)",
            (chat_id, model, prompt_tokens, completion_tokens, time.time()),
        )
        await self.db.commit()

    async def usage_stats(self) -> dict[str, int]:
        cur = await self.db.execute(
            "SELECT COUNT(*) AS calls, COALESCE(SUM(prompt_tokens),0) AS pt, "
            "COALESCE(SUM(completion_tokens),0) AS ct FROM usage"
        )
        row = await cur.fetchone()
        if not row:
            return {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
        return {
            "calls": int(row["calls"]),
            "prompt_tokens": int(row["pt"]),
            "completion_tokens": int(row["ct"]),
        }

    async def iter_all_chats(self) -> Sequence[dict[str, Any]]:
        cur = await self.db.execute(
            "SELECT chat_id, COUNT(*) AS c FROM messages GROUP BY chat_id ORDER BY c DESC LIMIT 50"
        )
        return [dict(r) for r in await cur.fetchall()]

    async def recent_profiles(self, limit: int = 12) -> list[dict[str, Any]]:
        """Contacts with their last activity and saved mode, newest first."""
        cur = await self.db.execute(
            "SELECT p.*, (SELECT MAX(m.created_at) FROM messages m WHERE m.chat_id=p.chat_id) "
            "AS last_msg, (SELECT MAX(o.created_at) FROM messages o "
            "WHERE o.chat_id=p.chat_id AND o.role='owner') AS owner_last "
            "FROM profiles p ORDER BY COALESCE(last_msg, p.last_seen) DESC LIMIT ?",
            (limit,),
        )
        return [dict(r) for r in await cur.fetchall()]


async def memory_ids(db: Database, chat_id: int | None = None) -> list[tuple[int, str]]:
    rows = await db.memories(chat_id)
    return [(int(r["id"]), str(r["text"])) for r in rows]


def _unused(_: Iterable[Any]) -> None:  # pragma: no cover - keeps linters quiet about imports
    return None
