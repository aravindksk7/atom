from __future__ import annotations

import io
from unittest.mock import MagicMock

import pytest

from etl_framework.aws_s3.models import RowCountEngine
from etl_framework.exceptions import ObjectTooLargeError, UnsupportedFormatError
from etl_framework.gcp.row_count import count_rows
from tests.helpers.s3_fixtures import SAMPLE_ROWS, write_orc, write_parquet


def test_row_count_engine_includes_stream_scan():
    assert "stream_scan" in RowCountEngine.__args__


def _mock_client(data: bytes, *, content_length: int | None = None):
    client = MagicMock()
    client.head_object.return_value = {"ContentLength": len(data) if content_length is None else content_length}
    client.open_read.side_effect = lambda bucket, key, **kw: io.BytesIO(data)
    return client


def test_count_rows_csv_with_quoted_linebreak_and_header():
    payload = b'id,note\n1,"line one\nline two"\n2,plain\n'
    client = _mock_client(payload)

    res = count_rows(client, "b", "notes.csv", "csv")

    assert res.row_count == 2
    assert res.engine == "stream_scan"
    assert res.bucket == "b"
    assert res.key == "notes.csv"
    assert res.fmt == "csv"


def test_count_rows_json_lines_ignores_blank_lines():
    payload = b'{"id": 1}\n\n   \n{"id": 2}\n\n'
    client = _mock_client(payload)

    res = count_rows(client, "b", "events.jsonl", "json")

    assert res.row_count == 2
    assert res.engine == "stream_scan"


def test_count_rows_empty_csv_returns_zero():
    client = _mock_client(b"")
    res = count_rows(client, "b", "empty.csv", "csv")
    assert res.row_count == 0
    assert res.engine == "stream_scan"


def test_count_rows_csv_one_byte_over_limit_raises_before_download():
    client = _mock_client(b"ignored", content_length=11)

    with pytest.raises(ObjectTooLargeError) as exc:
        count_rows(client, "b", "big.csv", "csv", max_scan_bytes=10)

    assert exc.value.size_bytes == 11
    assert exc.value.limit_bytes == 10
    client.open_read.assert_not_called()
    client.get_object.assert_not_called()


def test_count_rows_parquet_and_orc_read_footer_only_with_no_size_limit(tmp_path):
    pq_bytes = write_parquet(tmp_path / "d.parquet").read_bytes()
    pq_client = _mock_client(pq_bytes)
    pq_res = count_rows(pq_client, "b", "d.parquet", "parquet", max_scan_bytes=1)
    assert pq_res.row_count == len(SAMPLE_ROWS)
    assert pq_res.engine == "pyarrow_footer"
    pq_client.head_object.assert_not_called()
    pq_client.get_object.assert_not_called()

    orc_bytes = write_orc(tmp_path / "d.orc").read_bytes()
    orc_client = _mock_client(orc_bytes)
    orc_res = count_rows(orc_client, "b", "d.orc", "orc", max_scan_bytes=1)
    assert orc_res.row_count == len(SAMPLE_ROWS)
    assert orc_res.engine == "pyarrow_footer"
    orc_client.head_object.assert_not_called()
    orc_client.get_object.assert_not_called()


def test_count_rows_rejects_unsupported_format():
    client = _mock_client(b"data")
    with pytest.raises(UnsupportedFormatError):
        count_rows(client, "b", "d.avro", "avro")
