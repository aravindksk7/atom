"""The frontend's script URLs carry no version, so the browser must revalidate them
on every load -- otherwise an upgrade stays invisible until the cache expires."""
from __future__ import annotations

from fastapi.testclient import TestClient

from api.main import app


def test_frontend_files_must_be_revalidated_on_every_load():
    client = TestClient(app)
    for path in ("/", "/features/history.js"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.headers.get("cache-control") == "no-cache", path
