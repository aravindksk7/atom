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


# Same candidates, same order, as api/services/file_source.py's _find_csv_header,
# which the profile-less reader falls back to.
DELIMITERS = (",", "\t", ";", "|")


def _cells(line: str, delimiter: str) -> list[str]:
    try:
        return next(csv.reader([line], delimiter=delimiter))
    except (csv.Error, StopIteration):
        return [line]


def _widest_cells(line: str) -> list[str]:
    return max((_cells(line, d) for d in DELIMITERS), key=len)


def sniff_delimiter(lines: list[str]) -> str:
    """The first candidate that splits the header into 2+ fields and the next
    non-blank line into as many; ',' when none does."""
    content = [line for line in lines if line.strip()]
    if not content:
        return ","
    header = content[0]
    following = content[1] if len(content) > 1 else None
    for delimiter in DELIMITERS:
        width = len(_cells(header, delimiter))
        if width < 2:
            continue
        if following is None or len(_cells(following, delimiter)) == width:
            return delimiter
    return ","


def detect_header_row(lines: list[str]) -> int:
    for index, line in enumerate(lines[:HEADER_SCAN_LINES]):
        if not line.strip():
            continue
        cells = _widest_cells(line)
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
    kwargs: dict = {"sep": sniff_delimiter(_split_lines(text)[skip:])}
    if skip:
        kwargs["skiprows"] = skip
    if options.as_text:
        kwargs.update(dtype=str, keep_default_na=False, na_values=[])
    try:
        return pd.read_csv(io.StringIO(text), **kwargs)
    except EmptyDataError:
        return pd.DataFrame()
