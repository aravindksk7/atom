from __future__ import annotations

import csv
import io

import pyarrow.orc as orc
import pyarrow.parquet as pq

from etl_framework.aws_s3.models import RowCountResult
from etl_framework.exceptions import ObjectTooLargeError, UnsupportedFormatError

_FOOTER_FORMATS = {"parquet", "orc"}
_STREAM_FORMATS = {"csv", "json"}


def _count_csv_rows(stream: io.BufferedIOBase) -> int:
    with io.TextIOWrapper(stream, encoding="utf-8", newline="") as text:
        reader = csv.reader(text)
        header = next(reader, None)
        if header is None:
            return 0
        return sum(1 for row in reader if row)


def _count_json_lines(stream: io.BufferedIOBase) -> int:
    with io.TextIOWrapper(stream, encoding="utf-8", newline="") as text:
        return sum(1 for line in text if line.strip())


def count_rows(
    client,
    bucket: str,
    key: str,
    fmt: str,
    max_scan_bytes: int = 1073741824,
) -> RowCountResult:
    """Count rows in a GCS object using footer reads (Parquet/ORC) or streaming scan (CSV/JSON)."""
    if fmt in _FOOTER_FORMATS:
        with client.open_read(bucket, key) as f:
            n = pq.ParquetFile(f).metadata.num_rows if fmt == "parquet" else orc.ORCFile(f).nrows
        return RowCountResult(bucket=bucket, key=key, fmt=fmt, row_count=n, engine="pyarrow_footer")

    if fmt in _STREAM_FORMATS:
        head = client.head_object(bucket, key)
        size_bytes = int(head["ContentLength"])
        if size_bytes > max_scan_bytes:
            raise ObjectTooLargeError(
                size_bytes=size_bytes,
                limit_bytes=max_scan_bytes,
                bucket=bucket,
                key=key,
            )
        with client.open_read(bucket, key) as stream:
            n = _count_csv_rows(stream) if fmt == "csv" else _count_json_lines(stream)
        return RowCountResult(bucket=bucket, key=key, fmt=fmt, row_count=n, engine="stream_scan")

    raise UnsupportedFormatError(fmt)
