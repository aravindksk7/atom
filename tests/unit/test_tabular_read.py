from __future__ import annotations

import pandas as pd

from etl_framework.reconciliation.tabular_read import (
    ReadOptions, decode_text, detect_header_row, read_csv_with_options, resolve_header_row,
)

BANNER = b",,,, > Data\r\nBook,Commodity,Product Description,Trade Id,PV01\r\nA,B,C,1,2.50\r\n"


def test_default_keeps_first_line_as_header():
    df = read_csv_with_options(BANNER, ReadOptions())
    assert "Book" not in list(df.columns)  # documents today's behaviour: the banner becomes the header


def test_auto_skips_a_mostly_blank_banner_line():
    df = read_csv_with_options(BANNER, ReadOptions(header_row="auto"))
    assert list(df.columns) == ["Book", "Commodity", "Product Description", "Trade Id", "PV01"]
    assert len(df) == 1


def test_explicit_skip_count():
    df = read_csv_with_options(BANNER, ReadOptions(header_row=1))
    assert list(df.columns)[0] == "Book"


def test_auto_on_a_normal_file_changes_nothing():
    raw = b"id,value\n1,a\n2,b\n"
    assert read_csv_with_options(raw, ReadOptions(header_row="auto")).equals(read_csv_with_options(raw, ReadOptions()))


def test_auto_skips_leading_blank_lines():
    df = read_csv_with_options(b"\n\nid,v\n1,2\n", ReadOptions(header_row="auto"))
    assert list(df.columns) == ["id", "v"] and len(df) == 1


def test_detect_header_row_examples():
    assert detect_header_row([",,,, > Data", "a,b,c,d,e"]) == 1
    assert detect_header_row(["a,b,c", "1,2,3"]) == 0
    assert detect_header_row(["", "a,,c"]) == 1          # 2 of 3 filled is enough
    assert detect_header_row([",,,"]) == 0                # nothing detectable: fall back to the first line
    assert detect_header_row(["title"]) == 0              # single column: cannot be told from a header


def test_as_text_keeps_leading_zeros_na_and_empty_cells():
    df = read_csv_with_options(b"id,v\n001,NA\n002,\n", ReadOptions(as_text=True))
    assert df["id"].tolist() == ["001", "002"]
    assert df["v"].tolist() == ["NA", ""]
    assert all(isinstance(value, str) for value in df["v"])  # dtype name differs across pandas versions


def test_without_as_text_types_are_inferred_as_before():
    df = read_csv_with_options(b"id,v\n001,1.5\n", ReadOptions())
    assert df["id"].tolist() == [1]


def test_header_only_file_gives_empty_frame_with_columns():
    df = read_csv_with_options(b"a,b,c\n", ReadOptions(header_row="auto", as_text=True))
    assert list(df.columns) == ["a", "b", "c"] and len(df) == 0


def test_completely_empty_file_gives_empty_frame():
    assert read_csv_with_options(b"", ReadOptions(as_text=True)).empty


def test_latin1_fallback():
    df = read_csv_with_options("name\ncaf\xe9\n".encode("latin-1"), ReadOptions(as_text=True))
    assert df["name"].tolist() == ["caf\xe9"]


def test_utf8_bom_is_removed():
    assert decode_text(b"\xef\xbb\xbfa,b\n") == "a,b\n"


def test_resolve_header_row_values():
    assert resolve_header_row("x\n", None) == 0
    assert resolve_header_row("x\n", 3) == 3
    assert resolve_header_row(",,,, > Data\na,b,c,d,e\n", "auto") == 1
