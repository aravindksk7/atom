"""Minimal Automic Automation REST + JSON-API mock for the GitLab live harness.

Serves just what Atom's clients call:

  Automic (etl_framework/automic/client.py, Basic auth):
    GET /api/v1/executions/{run_id}                      -> {"status": ...}
    GET /api/v1/jobs/{name}/executions?limit=1&sort=...  -> {"data": [{"status": ...}]}
    GET /api/v1/jobs?filter=...                          -> {"data": [...]}

  api_reconciliation (any JSON list endpoint):
    GET /data/orders-source.json, /data/orders-target.json

Job names / run ids ending in "_FAIL" report ENDED_NOT_OK, everything else
ENDED_OK, so a test picks its verdict by name.
"""
from __future__ import annotations

import base64
import json
import os
import re
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

USER = os.getenv("AUTOMIC_MOCK_USER", "automic")
PASSWORD = os.getenv("AUTOMIC_MOCK_PASSWORD", "automic")
JOBS = ["JOBS.NIGHTLY_LOAD", "JOBS.NIGHTLY_LOAD_FAIL"]

ORDERS = [
    {"order_id": 1, "customer": "A100", "amount": 25.5},
    {"order_id": 2, "customer": "B200", "amount": 50.0},
    {"order_id": 3, "customer": "C300", "amount": 75.0},
]
DATA = {"/data/orders-source.json": ORDERS, "/data/orders-target.json": ORDERS}


def _status_for(name: str) -> str:
    return "ENDED_NOT_OK" if name.upper().endswith("_FAIL") else "ENDED_OK"


class Handler(BaseHTTPRequestHandler):
    def _json(self, status: int, payload) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        expected = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
        return self.headers.get("Authorization") == expected

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        path = urlparse(self.path).path
        if path == "/health":
            return self._json(HTTPStatus.OK, {"ok": True})
        if path in DATA:
            return self._json(HTTPStatus.OK, DATA[path])
        if not path.startswith("/api/v1/"):
            return self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
        if not self._authorized():
            return self._json(HTTPStatus.UNAUTHORIZED, {"error": "bad credentials"})
        m = re.fullmatch(r"/api/v1/executions/([^/]+)", path)
        if m:
            run_id = m.group(1)
            return self._json(HTTPStatus.OK, {"run_id": run_id, "status": _status_for(run_id)})
        m = re.fullmatch(r"/api/v1/jobs/([^/]+)/executions", path)
        if m:
            name = m.group(1)
            if name not in JOBS:
                return self._json(HTTPStatus.OK, {"data": []})
            return self._json(HTTPStatus.OK, {"data": [
                {"run_id": f"{name}-1", "name": name, "status": _status_for(name)}]})
        if path == "/api/v1/jobs":
            return self._json(HTTPStatus.OK, {"data": [{"name": n, "type": "JOBS"} for n in JOBS]})
        return self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def log_message(self, *_args) -> None:
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8090), Handler).serve_forever()
