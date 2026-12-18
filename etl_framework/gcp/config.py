from __future__ import annotations

from typing import TYPE_CHECKING, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator

if TYPE_CHECKING:
    from etl_framework.config.models import EnvironmentConfig


def _validate_optional_endpoint_url(v: str, field_name: str) -> str:
    if v:
        parsed = urlparse(v)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError(
                f"{field_name} must be an http:// or https:// URL without embedded credentials"
            )
    return v


class GcpConfig(BaseModel):
    """Connection/credential config for Google Cloud service clients."""

    model_config = ConfigDict(str_strip_whitespace=True)

    auth: Literal["adc", "credentials_json", "anonymous"] = "adc"
    project: str = ""
    location: str = ""
    credentials_json: str = Field(default="", repr=False)
    impersonate_service_account: str = ""
    storage_endpoint_url: str = ""
    bigquery_endpoint_url: str = ""
    max_bytes_billed: int = 10737418240

    @field_validator("storage_endpoint_url")
    @classmethod
    def validate_storage_endpoint_url(cls, v: str) -> str:
        return _validate_optional_endpoint_url(v, "storage_endpoint_url")

    @field_validator("bigquery_endpoint_url")
    @classmethod
    def validate_bigquery_endpoint_url(cls, v: str) -> str:
        return _validate_optional_endpoint_url(v, "bigquery_endpoint_url")

    @field_validator("max_bytes_billed")
    @classmethod
    def validate_max_bytes_billed(cls, v: int) -> int:
        if v <= 0:
            raise ValueError(f"must be > 0, got {v}")
        return v


def gcp_config_from_env(env: "EnvironmentConfig") -> GcpConfig:
    """Build a GcpConfig from the gcp_* fields of a saved EnvironmentConfig."""
    return GcpConfig(
        auth=env.gcp_auth,
        project=env.gcp_project,
        location=env.gcp_location,
        credentials_json=env.gcp_credentials_json,
        impersonate_service_account=env.gcp_impersonate_service_account,
        storage_endpoint_url=env.gcp_storage_endpoint_url,
        bigquery_endpoint_url=env.gcp_bigquery_endpoint_url,
        max_bytes_billed=env.gcp_max_bytes_billed,
    )
