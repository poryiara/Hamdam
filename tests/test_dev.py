from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

from app.ai import github as ghmod
from app.ai.devagent import SYSTEM, DevSession
from app.ai.github import GitHub, GitHubError, decrypt_openssl, github_from_settings


class FakeGH:
    def __init__(self) -> None:
        self.tree_list = ["app/main.py", "tests/test_core.py", ".env", "data/hamdam.db"]
        self.contents = {
            "app/main.py": "print('hi')\n",
            "tests/test_core.py": "# tests\n",
        }
        self.read: list[str] = []

    async def tree(self, ref: str = "main") -> list[str]:
        return self.tree_list

    async def read_file(self, path: str, ref: str = "main") -> str:
        self.read.append(path)
        return self.contents.get(path, "")


class Result:
    text = "انجام شد"


class FakeProvider:
    def __init__(self, steps) -> None:
        self.steps = steps

    async def chat(self, messages, **kwargs):
        executor = kwargs["tool_executor"]
        assert any("دستور پوریا" in str(m.get("content", "")) for m in messages)
        for name, args in self.steps:
            await executor(name, args)
        return Result()


def run_dev(steps, instruction="یک تابع تست اضافه کن"):
    gh = FakeGH()
    session = DevSession(gh, FakeProvider(steps), instruction)
    return gh, asyncio.run(session.run())


def test_devagent_stages_whole_file():
    gh, result = run_dev([
        ("read_file", {"path": "app/main.py"}),
        ("write_file", {"path": "app/main.py", "content": "print('new')\n"}),
        ("done", {"summary": "یک خط عوض شد"}),
    ])
    assert gh.read == ["app/main.py"]
    assert result.files == {"app/main.py": "print('new')\n"}
    assert result.summary == "یک خط عوض شد"


def test_devagent_blocks_secrets_and_data():
    _, result = run_dev([
        ("write_file", {"path": ".env", "content": "X=1"}),
        ("write_file", {"path": "data/hamdam.db", "content": "x"}),
        ("write_file", {"path": "app/../secrets.py", "content": "x"}),
        ("write_file", {"path": "app/ok.py", "content": "x=1\n"}),
    ])
    assert set(result.files) == {"app/ok.py"}


def test_devagent_refuses_empty_content():
    _, result = run_dev([
        ("write_file", {"path": "app/main.py", "content": "   "}),
        ("write_file", {"path": "app/main.py", "content": "ok\n"}),
    ])
    assert result.files == {"app/main.py": "ok\n"}


def test_devagent_caps_file_count():
    steps = [
        ("write_file", {"path": f"app/f{i}.py", "content": "x=1\n"}) for i in range(8)
    ]
    _, result = run_dev(steps)
    assert len(result.files) == 5


def test_devagent_without_files_is_an_error():
    from app.ai.devagent import DevError

    try:
        run_dev([("done", {"summary": "هیچ"})])
    except DevError:
        pass
    else:  # pragma: no cover
        raise AssertionError("expected DevError")


def test_system_prompt_forbids_env_and_commands():
    assert ".env" in SYSTEM
    assert "write_file" in SYSTEM


def test_github_from_settings_needs_both_fields():
    assert github_from_settings(SimpleNamespace(gh_token="", gh_repo="a/b")) is None
    assert github_from_settings(SimpleNamespace(gh_token="t", gh_repo="")) is None
    gh = github_from_settings(SimpleNamespace(gh_token="t", gh_repo="a/b"))
    assert isinstance(gh, GitHub)


def _encrypt_like_openssl(data: bytes, password: str) -> bytes:
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        keyfile = os.path.join(tmp, "key")
        with open(keyfile, "w") as fh:
            fh.write(password)
        os.chmod(keyfile, 0o600)
        proc = subprocess.run(
            ["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-salt",
             "-pass", f"file:{keyfile}"],
            input=data, capture_output=True, check=True,
        )
        return proc.stdout


def test_decrypt_openssl_round_trip():
    text = "سلام\nhamdam is live\n"
    blob = _encrypt_like_openssl(text.encode(), "secret")
    assert decrypt_openssl(blob, "secret") == text


def test_decrypt_openssl_rejects_plain_text():
    try:
        decrypt_openssl(b"just text", "secret")
    except GitHubError as exc:
        assert "salted" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected GitHubError")


def test_github_client_sets_auth_header():
    gh = GitHub("tok", "poryiara/hamdam")
    assert gh._client.headers["authorization"] == "Bearer tok"
    assert ghmod.API == "https://api.github.com"
    asyncio.run(gh.close())
