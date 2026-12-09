"""CSV reading options for report files: header-row handling and read-as-text."""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass

import pandas as pd
from pandas.errors import EmptyDataError

# A line counts as the header when at least this share of its cells is non-blank.
# Assumption A7 (see the plan index): report banners are mostly blank cells.
HEADER_FILL_RATIO = 0.5
HEADER_SCAN_LINES = 20


@dataclass(frozen=True)
class ReadOptions:
    header_row: int | str | None = None
    as_text: bool = False


def decode_text(raw: bytes) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def _split_lines(text: str) -> list[str]:
    return [line.rstrip("\r") for line in text.split("\n")]


def detect_header_row(lines: list[str]) -> int:
    for index, line in enumerate(lines[:HEADER_SCAN_LINES]):
        if not line.strip():
            continue
        try:
            cells = next(csv.reader([line]))
        except csv.Error:
            cells = [line]
        if not cells:
            continue
        filled = sum(1 for cell in cells if cell.strip())
        if filled / len(cells) >= HEADER_FILL_RATIO:
            return index
    return 0


def resolve_header_row(text: str, header_row: int | str | None) -> int:
    if header_row is None:
        return 0
    if header_row == "auto":
        return detect_header_row(_split_lines(text))
    return int(header_row)


def read_csv_with_options(raw: bytes, options: ReadOptions) -> pd.DataFrame:
    text = decode_text(raw)
    skip = resolve_header_row(text, options.header_row)
    kwargs: dict = {}
    if skip:
        kwargs["skiprows"] = skip
    if options.as_text:
        kwargs.update(dtype=str, keep_default_na=False, na_values=[])
    try:
        return pd.read_csv(io.StringIO(text), **kwargs)
    except EmptyDataError:
        return pd.DataFrame()
