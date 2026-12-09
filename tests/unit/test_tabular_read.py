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


def test_remote_session_read_file_uses_options_for_local_csv(tmp_path, monkeypatch):
    from api.services import file_source
    from api.services.multi_file_remote import RemoteFileSourceSession
    from etl_framework.reconciliation.file_mapping import DiscoveredFile, FileSourceSpec

    monkeypatch.setattr(file_source, "_UPLOAD_BASE", tmp_path.resolve())
    monkeypatch.setattr(file_source, "_UPLOAD_BASES", (tmp_path.resolve(),))
    path = tmp_path / "r_20260101.csv"
    path.write_bytes(BANNER)
    spec = FileSourceSpec(kind="local", root=str(tmp_path), pattern="r_{date:%Y%m%d}.csv")
    file = DiscoveredFile(path=str(path), file_name=path.name, tokens={"date": "20260101"})

    with RemoteFileSourceSession(None) as session:
        plain = session.read_file(file, spec)
        tidy = session.read_file(file, spec, ReadOptions(header_row="auto", as_text=True))
    assert "Book" not in list(plain.columns)
    assert list(tidy.columns)[0] == "Book" and tidy["PV01"].tolist() == ["2.50"]


def test_semicolon_pipe_and_tab_delimited_csv_keep_their_columns():
    """A profile routes every .csv through read_csv_with_options; it must sniff
    the delimiter like the profile-less reader (_read_csv_bytes) does."""
    for sep in (";", "|", "\t"):
        raw = f"id{sep}name{sep}amount\n1{sep}a{sep}2.5\n2{sep}b{sep}3.0\n".encode()
        df = read_csv_with_options(raw, ReadOptions(as_text=True))
        assert list(df.columns) == ["id", "name", "amount"], sep
        assert df["amount"].tolist() == ["2.5", "3.0"]


def test_delimiter_is_sniffed_from_the_header_after_a_banner():
    raw = b"Daily report;;\nid;name;amount\n1;a;2.5\n"
    df = read_csv_with_options(raw, ReadOptions(header_row=1))
    assert list(df.columns) == ["id", "name", "amount"]


def test_comma_with_semicolons_in_values_stays_comma():
    raw = b"id,note\n1,a;b;c\n2,d\n"
    df = read_csv_with_options(raw, ReadOptions(as_text=True))
    assert list(df.columns) == ["id", "note"] and df["note"].tolist() == ["a;b;c", "d"]
