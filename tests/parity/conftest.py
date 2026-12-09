from __future__ import annotations

import pytest

from api.services import file_source, upload_store


@pytest.fixture(autouse=True)
def _allow_tmp_folders(tmp_path, monkeypatch):
    monkeypatch.setattr(file_source, "_UPLOAD_BASE", tmp_path.resolve())
    monkeypatch.setattr(file_source, "_UPLOAD_BASES", (tmp_path.resolve(),))
    monkeypatch.setattr(upload_store, "UPLOAD_ROOT", (tmp_path / "uploads").resolve())
