from __future__ import annotations

from typing import Any

from api.services.gcp_runtime import GcpRuntime
from etl_framework.db.sql_utils import reject_mutating_sql
from etl_framework.gcp.bigquery import BigQueryResult, BigQueryRunner, validate_maximum_bytes_billed
from etl_framework.repository.repository import ConfigRepository


class BigQueryService:
    """Service for executing read-only BigQuery queries using a saved GCP config."""

    def __init__(self, config_repo: ConfigRepository) -> None:
        self._runtime = GcpRuntime(config_repo)
        self._client_override: Any | None = None

    def run_query(
        self,
        config_ref: int | str,
        query: str,
        *,
        max_rows: int | None = 100,
        maximum_bytes_billed: int | None = None,
        timeout_seconds: float = 300,
        dry_run: bool = False,
    ) -> BigQueryResult:
        reject_mutating_sql(query, dialect="bigquery")
        if maximum_bytes_billed is not None:
            billed_limit = validate_maximum_bytes_billed(maximum_bytes_billed)
        else:
            billed_limit = None

        cfg = self._runtime.config(config_ref)
        if billed_limit is None:
            billed_limit = validate_maximum_bytes_billed(cfg.max_bytes_billed)

        client = (
            self._client_override
            if self._client_override is not None
            else self._runtime.bigquery_client(config_ref)
        )
        return BigQueryRunner(client).run(
            query,
            location=cfg.location,
            maximum_bytes_billed=billed_limit,
            max_rows=max_rows,
            timeout_seconds=timeout_seconds,
            dry_run=dry_run,
        )
