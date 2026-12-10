"""Tiny HTTP health endpoint so hosting platforms keep the process alive."""
from __future__ import annotations

import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger(__name__)

STARTED_AT = time.time()
STATE: dict[str, object] = {"status": "starting", "answered": 0, "model": ""}


class _Handler(BaseHTTPRequestHandler):
    server_version = "Hamdam/1.0"

    def do_GET(self) -> None:  # noqa: N802 - stdlib naming
        if self.path.split("?")[0] not in {"/", "/healthz", "/health", "/ping"}:
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"not found")
            return
        payload = {
            "status": STATE.get("status", "ok"),
            "uptime_seconds": int(time.time() - STARTED_AT),
            "answered": STATE.get("answered", 0),
            "model": STATE.get("model", ""),
        }
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args) -> None:  # silence access logs
        return


def start(port: int, host: str = "0.0.0.0") -> ThreadingHTTPServer | None:
    if port <= 0:
        return None
    try:
        server = ThreadingHTTPServer((host, port), _Handler)
    except OSError as exc:
        log.warning("health server could not bind %s:%s (%s)", host, port, exc)
        return None
    thread = threading.Thread(target=server.serve_forever, name="health", daemon=True)
    thread.start()
    log.info("health endpoint on http://%s:%s/healthz", host, port)
    return server


def update(**kwargs: object) -> None:
    STATE.update(kwargs)
