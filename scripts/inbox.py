#!/usr/bin/env python3
"""Read the encrypted inbox that hamdam fills with change requests.

Usage:
  python scripts/inbox.py list
  python scripts/inbox.py next     # oldest unread request (JSON on stdout)
  python scripts/inbox.py done inbox/20261210-221500.b64
"""
from __future__ import annotations

import base64
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
REPO = os.getenv("GH_REPO") or "poryiara/hamdam"
BRANCH = "inbox"
SEEN = pathlib.Path("/root/.hamdam_inbox_seen.json")


def _token() -> str:
    token = os.getenv("GH_TOKEN")
    if token:
        return token.strip()
    path = pathlib.Path("/root/.hamdam_gh_token")
    if path.exists():
        return path.read_text().strip()
    raise SystemExit("GH_TOKEN not found")


def _key() -> str:
    key = os.getenv("DB_KEY")
    if key:
        return key
    path = pathlib.Path("/root/.hamdam_db_key")
    if path.exists():
        return path.read_text().strip()
    raise SystemExit("DB_KEY not found")


def api(method: str, path: str, data: dict | None = None) -> tuple[int, dict]:
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(
        "https://api.github.com" + path,
        method=method,
        data=body,
        headers={
            "Authorization": f"Bearer {_token()}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "hamdam-inbox",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def _seen() -> set[str]:
    try:
        return set(json.loads(SEEN.read_text()))
    except (OSError, ValueError):
        return set()


def _mark(name: str) -> None:
    names = _seen() | {name}
    SEEN.write_text(json.dumps(sorted(names)[-300:]))


def listing() -> list[str]:
    code, data = api("GET", f"/repos/{REPO}/contents/inbox?ref={BRANCH}")
    if code == 404:
        return []
    if code >= 400:
        raise SystemExit(f"GitHub {code}: {data}")
    return sorted(
        item["name"] for item in data if item.get("type") == "file" and item["name"].endswith(".b64")
    )


def download(name: str) -> bytes:
    """GitHub wraps the file in base64; the file itself is base64 of the cipher."""
    code, data = api("GET", f"/repos/{REPO}/contents/inbox/{name}?ref={BRANCH}")
    if code >= 400:
        raise SystemExit(f"GitHub {code}: {data}")
    encoded = base64.b64decode(data.get("content") or "")
    return base64.b64decode(encoded)


def decrypt(blob: bytes) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        src = pathlib.Path(tmp) / "in.enc"
        keyfile = pathlib.Path(tmp) / "key"
        out = pathlib.Path(tmp) / "out.json"
        src.write_bytes(blob)
        keyfile.write_text(_key())
        os.chmod(keyfile, 0o600)
        proc = subprocess.run(
            ["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2",
             "-in", str(src), "-out", str(out), "-pass", f"file:{keyfile}"],
            capture_output=True,
        )
        if proc.returncode != 0:
            raise SystemExit("decrypt failed: " + proc.stderr.decode("utf-8", "ignore")[:200])
        return json.loads(out.read_text())


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    names = listing()
    if cmd == "list":
        unread = [n for n in names if n not in _seen()]
        print(json.dumps({"total": len(names), "unread": unread}, ensure_ascii=False))
        return
    if cmd == "next":
        unread = [n for n in names if n not in _seen()]
        if not unread:
            print("{}")
            return
        payload = decrypt(download(unread[0]))
        payload["file"] = unread[0]
        print(json.dumps(payload, ensure_ascii=False))
        return
    if cmd == "done":
        if len(sys.argv) < 3:
            raise SystemExit("usage: inbox.py done inbox/<name>.b64")
        name = sys.argv[2].split("/")[-1]
        encoded = urllib.request.quote(f"inbox/{name}", safe="")
        sha = api("GET", f"/repos/{REPO}/contents/{encoded}?ref={BRANCH}")[1].get("sha")
        if sha:
            api("DELETE", f"/repos/{REPO}/contents/{encoded}",
                {"message": f"inbox: handled {name}", "sha": sha, "branch": BRANCH})
        _mark(name)
        print("done")
        return
    raise SystemExit(f"unknown command: {cmd}")


if __name__ == "__main__":
    main()
