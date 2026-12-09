"""Column-name matching shared by profiles, matchers and key handling."""
from __future__ import annotations

from typing import Iterable


def column_key(column: object) -> str:
    """Lower-case alphanumerics only, so 'Trade ID', 'trade_id' and 'Trade-Id' compare equal.
    The reconciliation engine's exclude-column matching uses the same rule."""
    return "".join(ch for ch in str(column).lower() if ch.isalnum())


def find_column(columns: Iterable[object], name: str) -> object | None:
    wanted = column_key(name)
    for column in columns:
        if column_key(column) == wanted:
            return column
    return None
