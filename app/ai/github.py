"""Minimal GitHub client: read files, stage a dev branch, watch CI, merge.

Used by the owner-only `/dev` flow. The bot never writes to main directly:
changes land on `dev/<id>`, CI must pass, and the owner approves the merge
with a button.
"""
from __future__ import annotations

import base64
import json
import logging
import pathlib
import time
from typing import Any

import httpx

log = logging.getLogger(__name__)

API = "https://api.github.com"


class GitHubError(RuntimeError):
    pass


def decrypt_openssl(data: bytes, password: str) -> str:
    """Decrypt `openssl enc -aes-256-cbc -pbkdf2 -salt` output.

    Uses the openssl binary so no extra crypto dependency is needed; the
    password goes through a 0600 temp file, never through argv.
    """
    import os
    import subprocess
    import tempfile

    if not data.startswith(b"Salted__") or len(data) < 32:
        raise GitHubError("not an openssl salted payload")
    with tempfile.TemporaryDirectory() as tmp:
        src = pathlib.Path(tmp) / "in.enc"
        keyfile = pathlib.Path(tmp) / "key"
        out = pathlib.Path(tmp) / "out.txt"
        src.write_bytes(data)
        keyfile.write_text(password)
        os.chmod(keyfile, 0o600)
        proc = subprocess.run(
            [
                "openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2",
                "-in", str(src), "-out", str(out), "-pass", f"file:{keyfile}",
            ],
            capture_output=True,
        )
        if proc.returncode != 0:
            raise GitHubError("openssl failed: " + proc.stderr.decode("utf-8", "ignore")[:200])
        return out.read_text("utf-8", "ignore")


def encrypt_openssl(data: bytes, password: str) -> bytes:
    """Encrypt with `openssl enc -aes-256-cbc -pbkdf2 -salt` (same as state)."""
    import os
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        src = pathlib.Path(tmp) / "in.bin"
        keyfile = pathlib.Path(tmp) / "key"
        out = pathlib.Path(tmp) / "out.enc"
        src.write_bytes(data)
        keyfile.write_text(password)
        os.chmod(keyfile, 0o600)
        proc = subprocess.run(
            [
                "openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-salt",
                "-in", str(src), "-out", str(out), "-pass", f"file:{keyfile}",
            ],
            capture_output=True,
        )
        if proc.returncode != 0:
            raise GitHubError("openssl failed: " + proc.stderr.decode("utf-8", "ignore")[:200])
        return out.read_bytes()


class GitHub:
    def __init__(self, token: str, repo: str, *, timeout: float = 30.0) -> None:
        self.token = token
        self.repo = repo
        self._client = httpx.AsyncClient(
            timeout=timeout,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "User-Agent": "hamdam",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )

    async def close(self) -> None:
        await self._client.aclose()

    # ------------------------------------------------------------------ plumbing
    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, Any] | None = None,
        raw: bool = False,
    ) -> Any:
        resp = await self._client.request(method, API + path, json=json, params=params)
        if raw and resp.status_code < 400:
            return resp
        if resp.status_code >= 400:
            body = resp.text[:400]
            raise GitHubError(f"{method} {path} -> {resp.status_code}: {body}")
        return resp.json() if resp.content else {}

    # ------------------------------------------------------------------- reading
    async def default_branch(self) -> str:
        data = await self._request("GET", f"/repos/{self.repo}")
        return str(data.get("default_branch") or "main")

    async def tree(self, ref: str = "main") -> list[str]:
        data = await self._request(
            "GET", f"/repos/{self.repo}/git/trees/{ref}", params={"recursive": "1"}
        )
        return [
            str(item["path"])
            for item in data.get("tree", [])
            if item.get("type") == "blob"
        ]

    async def read_file(self, path: str, ref: str = "main") -> str:
        data = await self._request(
            "GET", f"/repos/{self.repo}/contents/{path}", params={"ref": ref}
        )
        if isinstance(data, list):
            raise GitHubError(f"{path} is a directory")
        content = data.get("content") or ""
        return base64.b64decode(content).decode("utf-8", "ignore")

    async def decrypt_log(self, password: str, lines: int = 40) -> str:
        data = await self._request(
            "GET", f"/repos/{self.repo}/contents/logs/latest.log.enc", params={"ref": "logs"}
        )
        url = data.get("download_url")
        if not url:
            raise GitHubError("no download url for the log")
        resp = await self._client.get(url)
        resp.raise_for_status()
        text = decrypt_openssl(resp.content, password)
        return "\n".join(text.splitlines()[-lines:])

    # ------------------------------------------------------------------- writing
    async def branch_sha(self, branch: str) -> str:
        data = await self._request("GET", f"/repos/{self.repo}/git/ref/heads/{branch}")
        return str(data["object"]["sha"])

    async def ensure_branch(self, branch: str, base: str = "main") -> None:
        try:
            await self.branch_sha(branch)
            return
        except GitHubError:
            pass
        sha = await self.branch_sha(base)
        await self._request(
            "POST", f"/repos/{self.repo}/git/refs", json={"ref": f"refs/heads/{branch}", "sha": sha}
        )

    async def put_file(self, path: str, content: str, branch: str, message: str) -> None:
        payload = {
            "message": message,
            "content": base64.b64encode(content.encode()).decode(),
            "branch": branch,
        }
        try:
            current = await self._request(
                "GET", f"/repos/{self.repo}/contents/{path}", params={"ref": branch}
            )
            if isinstance(current, dict) and current.get("sha"):
                payload["sha"] = current["sha"]
        except GitHubError:
            pass
        await self._request("PUT", f"/repos/{self.repo}/contents/{path}", json=payload)

    async def send_inbox(self, instruction: str, note: str, password: str) -> str:
        """Put an encrypted change request where the senior coder picks it up."""
        if not password:
            raise GitHubError("DB_KEY is needed to encrypt the inbox")
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        path = f"inbox/{stamp}.b64"
        payload = json.dumps(
            {
                "from": "hamdam",
                "created": stamp,
                "instruction": instruction[:4000],
                "note": (note or "")[:800],
            },
            ensure_ascii=False,
        ).encode()
        blob = base64.b64encode(encrypt_openssl(payload, password)).decode()
        await self.ensure_branch("inbox", await self.default_branch())
        await self.put_file(path, blob + "\n", "inbox", f"inbox: {instruction[:50]}")
        return path

    async def delete_branch(self, branch: str) -> None:
        if not branch.startswith("dev/"):
            raise GitHubError("refusing to delete a non-dev branch")
        await self._request("DELETE", f"/repos/{self.repo}/git/refs/heads/{branch}")

    # --------------------------------------------------------------------- ci
    async def runs(self, branch: str | None = None, limit: int = 5) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"per_page": limit}
        if branch:
            params["branch"] = branch
        data = await self._request("GET", f"/repos/{self.repo}/actions/runs", params=params)
        return list(data.get("workflow_runs") or [])

    async def latest_run(self, branch: str) -> dict[str, Any] | None:
        runs = await self.runs(branch=branch, limit=3)
        return runs[0] if runs else None

    async def run(self, run_id: int) -> dict[str, Any]:
        return await self._request("GET", f"/repos/{self.repo}/actions/runs/{run_id}")

    async def cancel_live(self) -> int:
        cancelled = 0
        for run in await self.runs(limit=10):
            if run.get("name") != "live" or run.get("status") != "in_progress":
                continue
            try:
                await self._request(
                    "POST", f"/repos/{self.repo}/actions/runs/{run['id']}/cancel"
                )
                cancelled += 1
            except GitHubError as exc:
                log.warning("could not cancel %s: %s", run["id"], exc)
        return cancelled

    async def last_good_sha(
        self, branch: str = "main", exclude: str | None = None
    ) -> str | None:
        """The commit of the last live run that ended successfully."""
        try:
            tag = await self._request(
                "GET", f"/repos/{self.repo}/git/ref/tags/good"
            )
            sha = (tag.get("object") or {}).get("sha") if isinstance(tag, dict) else None
            if sha and str(sha) != exclude:
                return str(sha)
        except GitHubError as exc:
            log.debug("no good tag yet: %s", exc)
        try:
            data = await self._request(
                "GET",
                f"/repos/{self.repo}/actions/workflows/live.yml/runs",
                params={"status": "success", "branch": branch, "per_page": 10},
            )
            for run in data.get("workflow_runs") or []:
                sha = run.get("head_sha")
                if sha and str(sha) != exclude:
                    return str(sha)
        except GitHubError as exc:
            log.warning("last_good_sha via runs failed: %s", exc)
        try:
            commits = await self._request(
                "GET", f"/repos/{self.repo}/commits", params={"sha": branch, "per_page": 2}
            )
            if isinstance(commits, list):
                for item in commits[1:]:
                    sha = str(item.get("sha") or "")
                    if sha and sha != exclude:
                        return sha
        except GitHubError as exc:
            log.warning("last_good_sha via commits failed: %s", exc)
        return None

    async def reset_main(self, sha: str) -> None:
        """Force main back to a previous commit (undo an approved change)."""
        await self._request(
            "PATCH",
            f"/repos/{self.repo}/git/refs/heads/main",
            json={"sha": sha, "force": True},
        )

    async def wait_for_branch_run(
        self, branch: str, timeout: float = 240.0, poll: float = 8.0
    ) -> dict[str, Any] | None:
        """Wait for the CI run of `branch` to finish; None if it never appeared."""
        import asyncio
        import time as _time

        deadline = _time.time() + timeout
        run: dict[str, Any] | None = None
        while _time.time() < deadline:
            run = await self.latest_run(branch)
            if run and run.get("status") == "completed":
                return run
            await asyncio.sleep(poll)
        return run

    async def dispatch_live(self) -> None:
        await self._request(
            "POST",
            f"/repos/{self.repo}/actions/workflows/live.yml/dispatches",
            json={"ref": "main"},
        )

    async def merge(self, branch: str) -> str:
        data = await self._request(
            "POST",
            f"/repos/{self.repo}/merges",
            json={
                "base": "main",
                "head": branch,
                "commit_message": f"merge {branch} (approved in Telegram)",
            },
        )
        if not data.get("sha"):
            # already up to date is fine
            return ""
        return str(data["sha"])


def github_from_settings(cfg: Any) -> GitHub | None:
    token = getattr(cfg, "gh_token", "") or ""
    repo = getattr(cfg, "gh_repo", "") or ""
    if not token or not repo:
        return None
    return GitHub(token, repo)
