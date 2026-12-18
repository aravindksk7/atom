from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from etl_framework.config.models import EnvironmentConfig
from etl_framework.exceptions import GCPCredentialError
from etl_framework.gcp.config import GcpConfig, gcp_config_from_env
from etl_framework.gcp.credentials import build_credentials, validate_gcp_endpoint_url
from etl_framework.gcp.storage import GcsClient
from etl_framework.repository.repository import ConfigRepository


class GcpRuntime:
    """Resolve saved GCP configs into EnvironmentConfig, GcpConfig, GcsClient, and BigQuery clients."""

    def __init__(self, config_repo: ConfigRepository) -> None:
        self._config_repo = config_repo

    def config_id(self, ref: int | str) -> int:
        if isinstance(ref, int) and not isinstance(ref, bool):
            return ref
        text = str(ref).strip()
        try:
            return int(text)
        except ValueError:
            cfg = self._config_repo.get_by_name(text)
            if cfg is None:
                raise HTTPException(status_code=404, detail="Config not found")
            return int(cfg.id)

    def env(self, ref: int | str) -> EnvironmentConfig:
        cid = self.config_id(ref)
        cfg = self._config_repo.get(cid)
        if cfg is None:
            raise HTTPException(status_code=404, detail="Config not found")
        return EnvironmentConfig(name=cfg.env_name, **cfg.config_json)

    def config(self, ref: int | str) -> GcpConfig:
        return gcp_config_from_env(self.env(ref))

    def storage_client(self, ref: int | str) -> GcsClient:
        cfg = self.config(ref)
        validate_gcp_endpoint_url(cfg.storage_endpoint_url, cfg.auth)
        creds = build_credentials(cfg, endpoint_url=cfg.storage_endpoint_url)
        return GcsClient(creds, project=cfg.project, endpoint_url=cfg.storage_endpoint_url)

    def bigquery_client(self, ref: int | str) -> Any:
        from google.cloud import bigquery

        cfg = self.config(ref)
        validate_gcp_endpoint_url(cfg.bigquery_endpoint_url, cfg.auth)
        creds = build_credentials(cfg, endpoint_url=cfg.bigquery_endpoint_url)
        project = cfg.project or getattr(creds, "project_id", None) or None
        kwargs: dict[str, Any] = {
            "project": project,
            "credentials": creds,
        }
        if cfg.location:
            kwargs["location"] = cfg.location
        if cfg.bigquery_endpoint_url:
            kwargs["client_options"] = {"api_endpoint": cfg.bigquery_endpoint_url}
        if project:
            return bigquery.Client(**kwargs)
        from google.auth.exceptions import GoogleAuthError

        try:
            return bigquery.Client(**kwargs)  # falls back to the environment's project
        except (GoogleAuthError, OSError):
            raise GCPCredentialError(
                "No Google Cloud project found. Set Project (gcp_project) in the config's Google Cloud section."
            ) from None
