from __future__ import annotations

import asyncio
from types import SimpleNamespace

from app.telegram import dev


class FakeDB:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def get_setting(self, key: str) -> str | None:
        return self.values.get(key)

    async def set_setting(self, key: str, value: str) -> None:
        self.values[key] = value


class FakeEvent:
    chat_id = 100
    class message:
        id = 1


class FakeApp:
    def __init__(self) -> None:
        self.cfg = SimpleNamespace(db_key="k", gh_token="t", gh_repo="a/b")
        self.db = FakeDB()
        self.replies: list[str] = []

    async def reply(self, event, text, **kwargs):
        self.replies.append(text)
        return [object()]


def test_rollback_uses_stored_point(monkeypatch):
    calls: list[str] = []

    class GH:
        async def reset_main(self, sha):
            calls.append(f"reset:{sha}")

        async def dispatch_live(self):
            calls.append("dispatch")

        async def cancel_live(self):
            calls.append("cancel")

        async def close(self):
            pass

    monkeypatch.setattr(dev, "github_from_settings", lambda cfg: GH())
    app = FakeApp()
    app.db.values["dev_pre_merge_sha"] = "a" * 40
    asyncio.run(dev.cmd_rollback(app, FakeEvent(), ""))
    assert "reset:" + "a" * 40 in calls
    assert "آخرین تغییر تأییدشده" in app.replies[-1]


def test_rollback_falls_back_to_last_good(monkeypatch):
    calls: list[str] = []

    class GH:
        async def branch_sha(self, branch):
            return "b" * 40

        async def last_good_sha(self, branch="main", exclude=None):
            assert exclude == "b" * 40
            return "c" * 40

        async def reset_main(self, sha):
            calls.append(f"reset:{sha}")

        async def dispatch_live(self):
            calls.append("dispatch")

        async def cancel_live(self):
            calls.append("cancel")

        async def close(self):
            pass

    monkeypatch.setattr(dev, "github_from_settings", lambda cfg: GH())
    app = FakeApp()
    asyncio.run(dev.cmd_rollback(app, FakeEvent(), ""))
    assert "reset:" + "c" * 40 in calls
    assert "آخرین اجرای سالم" in app.replies[-1]


def test_rollback_without_any_point_is_honest(monkeypatch):
    class GH:
        async def branch_sha(self, branch):
            return "b" * 40

        async def last_good_sha(self, branch="main", exclude=None):
            return None

        async def close(self):
            pass

    monkeypatch.setattr(dev, "github_from_settings", lambda cfg: GH())
    app = FakeApp()
    asyncio.run(dev.cmd_rollback(app, FakeEvent(), ""))
    assert "پیدا نشد" in app.replies[-1]
