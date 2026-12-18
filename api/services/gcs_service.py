from __future__ import annotations

from api.schemas import (
    FormatValidationOut,
    ObjectMetadataOut,
    PartitionEntryOut,
    PartitionSchemeOut,
    RowCountOut,
)
from api.services.gcp_runtime import GcpRuntime
from etl_framework.aws_s3.formats import validate_format
from etl_framework.aws_s3.metadata import read_object_metadata
from etl_framework.aws_s3.partitions import discover_partitions
from etl_framework.gcp.row_count import count_rows
from etl_framework.gcp.storage import GcsClient
from etl_framework.repository.repository import ConfigRepository


class GcsService:
    """Resolve GCP creds from a saved config and run Cloud Storage checks."""

    def __init__(self, config_repo: ConfigRepository) -> None:
        self._runtime = GcpRuntime(config_repo)
        # Set in tests to bypass real GCS client construction.
        self._gcs_client_override: GcsClient | None = None

    def _client(self, config_id: int) -> GcsClient:
        if self._gcs_client_override is not None:
            return self._gcs_client_override
        return self._runtime.storage_client(config_id)

    def metadata(self, config_id: int, bucket: str, key: str) -> ObjectMetadataOut:
        m = read_object_metadata(self._client(config_id), bucket, key)
        return ObjectMetadataOut(**m.model_dump())

    def row_count(self, config_id: int, bucket: str, key: str, fmt: str) -> RowCountOut:
        r = count_rows(self._client(config_id), bucket, key, fmt)
        return RowCountOut(**r.model_dump())

    def partitions(self, config_id: int, bucket: str, prefix: str) -> PartitionSchemeOut:
        s = discover_partitions(self._client(config_id), bucket, prefix)
        return PartitionSchemeOut(
            columns=s.columns,
            entries=[PartitionEntryOut(**e.model_dump()) for e in s.entries],
        )

    def validate_format(
        self,
        config_id: int,
        bucket: str,
        key: str,
        fmt: str,
        expected_schema: dict[str, str] | None = None,
    ) -> FormatValidationOut:
        r = validate_format(
            self._client(config_id),
            bucket,
            key,
            fmt,
            expected_schema,
            uri_scheme="gs",
        )
        return FormatValidationOut(**r.model_dump())
