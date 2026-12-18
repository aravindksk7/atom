from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator, ConfigDict

# Credential fields across EnvironmentConfig, ConnectionEntry, and
# ApiEndpointEntry. Shared by api/routes/configs.py (response masking) and
# ConfigRepository (encryption at rest) so both stay in sync with one list.
SECRET_FIELDS = frozenset({
    "db_password", "automic_password", "bo_password", "ds_password",
    "api_key", "bearer_token", "basic_password", "sap_bo_logon_token",
    "secret_access_key", "session_token",
    "aws_secret_access_key", "aws_session_token",
    "airflow_password", "airflow_token", "gcp_credentials_json",
})

DbType = Literal["mssql", "netezza", "oracle", "postgresql", "aurora_postgresql"]
POSTGRES_DB_TYPES = frozenset({"postgresql", "aurora_postgresql"})

# libpq sslmode values accepted for postgresql / aurora_postgresql connections.
# "" means "unset": the dialect default applies.
SSLMODES = frozenset({"", "disable", "prefer", "require", "verify-ca", "verify-full"})


def _validate_sslmode(value: str) -> str:
    if value not in SSLMODES:
        raise ValueError(f"must be one of {sorted(SSLMODES)}, got {value!r}")
    return value


def _null_secrets_as_empty(data: Any) -> Any:
    """A bundle export leaves secrets out as null; read that as "not set"."""
    if not isinstance(data, dict):
        return data
    return {k: "" if v is None and k in SECRET_FIELDS else v for k, v in data.items()}


class EnvironmentConfig(BaseModel):
    # Validation errors reach API responses and logs: never quote the settings.
    model_config = ConfigDict(str_strip_whitespace=True, hide_input_in_errors=True)

    name: str = ""
    db_type: DbType = "mssql"
    db_host: str
    db_port: int = 1433
    db_name: str = ""
    db_user: str = ""
    db_password: str
    db_driver: str = "ODBC Driver 17 for SQL Server"
    db_pool_size: int = 5
    db_pool_overflow: int = 10
    db_pool_timeout: int = 30
    db_pool_recycle: int = 3600
    db_connect_timeout: int = 15
    # libpq sslmode for postgresql / aurora_postgresql; ignored by other types.
    db_sslmode: str = ""
    automic_url: str = ""
    automic_user: str = ""
    automic_password: str = ""
    automic_timeout: int = 30
    automic_max_retries: int = 3
    bo_url: str = ""
    bo_user: str = ""
    bo_password: str = ""
    bo_auth_type: str = "secEnterprise"
    bo_timeout: int = 60
    bo_proxy_url: str = ""
    bo_verify_ssl: bool = True
    # Hours the SAP BO/CMS server's local clock is ahead of UTC. The CMS
    # stores/compares SI_STARTTIME in UTC, so the run-date filter converts a
    # requested local day to UTC using this offset. Default 0 = server on UTC;
    # set per deployment (the known on-prem server runs UTC+1).
    bo_server_utc_offset_hours: float = 0.0
    ds_url: str = ""
    ds_user: str = ""
    ds_password: str = ""
    ds_repository: str = ""
    ds_auth_type: str = "secEnterprise"
    ds_cms_system: str = ""
    ds_timeout: int = 60
    ds_proxy_url: str = ""
    ds_verify_ssl: bool = True
    aws_region: str = ""
    aws_access_key_id: str = ""
    aws_secret_access_key: str = ""
    aws_session_token: str = ""
    aws_endpoint_url: str = ""
    aws_verify_ssl: bool = True
    airflow_auth: Literal["", "basic", "bearer", "jwt", "google", "mwaa"] = ""
    airflow_url: str = ""
    airflow_username: str = ""
    airflow_password: str = ""
    airflow_token: str = ""
    airflow_api_version: Literal["", "v1", "v2"] = ""
    mwaa_environment: str = ""
    composer_environment: str = ""
    gcp_auth: Literal["adc", "credentials_json", "anonymous"] = "adc"
    gcp_project: str = ""
    gcp_location: str = ""
    gcp_credentials_json: str = ""
    gcp_impersonate_service_account: str = ""
    gcp_storage_endpoint_url: str = ""
    gcp_bigquery_endpoint_url: str = ""
    gcp_max_bytes_billed: int = 10737418240

    @model_validator(mode="before")
    @classmethod
    def set_db_type_defaults(cls, data: Any) -> Any:
        data = _null_secrets_as_empty(data)
        if isinstance(data, dict):
            if data.get("db_type") == "netezza":
                if "db_port" not in data or data.get("db_port") == 1433:
                    data["db_port"] = 5480
                if "db_driver" not in data or "SQL Server" in str(data.get("db_driver")):
                    data["db_driver"] = "nzpy"
            elif data.get("db_type") == "oracle":
                if "db_port" not in data or data.get("db_port") == 1433:
                    data["db_port"] = 1521
                if "db_driver" not in data or "SQL Server" in str(data.get("db_driver")):
                    data["db_driver"] = "oracledb"
            elif data.get("db_type") in POSTGRES_DB_TYPES:
                if "db_port" not in data or data.get("db_port") == 1433:
                    data["db_port"] = 5432
                if "db_driver" not in data or "SQL Server" in str(data.get("db_driver")):
                    data["db_driver"] = "psycopg"
                if not data.get("db_sslmode"):
                    data["db_sslmode"] = (
                        "require" if data["db_type"] == "aurora_postgresql" else "prefer"
                    )
        return data

    @field_validator("db_sslmode")
    @classmethod
    def validate_db_sslmode(cls, v: str) -> str:
        return _validate_sslmode(v)

    @field_validator("db_port")
    @classmethod
    def validate_db_port(cls, v: int) -> int:
        if not (1 <= v <= 65535):
            raise ValueError(f"must be 1-65535, got {v}")
        return v

    @field_validator("db_pool_size")
    @classmethod
    def validate_pool_size(cls, v: int) -> int:
        if v < 1:
            raise ValueError(f"must be >= 1, got {v}")
        return v

    @field_validator("db_pool_overflow")
    @classmethod
    def validate_pool_overflow(cls, v: int) -> int:
        if v < 0:
            raise ValueError(f"must be >= 0, got {v}")
        return v

    @field_validator("automic_max_retries")
    @classmethod
    def validate_max_retries(cls, v: int) -> int:
        if v < 0:
            raise ValueError(f"must be >= 0, got {v}")
        return v

    @field_validator("bo_timeout")
    @classmethod
    def validate_bo_timeout(cls, v: int) -> int:
        if v <= 0:
            raise ValueError(f"must be > 0, got {v}")
        return v

    @field_validator("ds_timeout")
    @classmethod
    def validate_ds_timeout(cls, v: int) -> int:
        if v <= 0:
            raise ValueError(f"must be > 0, got {v}")
        return v

    @field_validator("bo_server_utc_offset_hours")
    @classmethod
    def validate_bo_server_utc_offset_hours(cls, v: float) -> float:
        if not (-14 <= v <= 14):
            raise ValueError(f"must be between -14 and 14, got {v}")
        return v

    @field_validator("bo_auth_type")
    @classmethod
    def validate_bo_auth_type(cls, v: str) -> str:
        valid = {"secEnterprise", "secWinAD", "secLDAP", "secSAPR3"}
        if v not in valid:
            raise ValueError(f"must be one of {sorted(valid)}, got {v!r}")
        return v

    @field_validator("ds_auth_type")
    @classmethod
    def validate_ds_auth_type(cls, v: str) -> str:
        valid = {"secEnterprise", "secWinAD", "secLDAP", "secSAPR3"}
        if v not in valid:
            raise ValueError(f"must be one of {sorted(valid)}, got {v!r}")
        return v

    @field_validator("automic_timeout", "db_connect_timeout", "db_pool_timeout")
    @classmethod
    def validate_positive_timeout(cls, v: int) -> int:
        if v <= 0:
            raise ValueError(f"must be > 0, got {v}")
        return v

    @field_validator("db_pool_recycle")
    @classmethod
    def validate_pool_recycle(cls, v: int) -> int:
        if v < 0:
            raise ValueError(f"must be >= 0, got {v}")
        return v

    @field_validator("gcp_max_bytes_billed")
    @classmethod
    def validate_gcp_max_bytes_billed(cls, v: int) -> int:
        if v <= 0:
            raise ValueError(f"must be > 0, got {v}")
        return v


class ConnectionEntry(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    db_type: DbType | None = None
    db_host: str | None = None
    db_port: int | None = None
    db_name: str | None = None
    db_user: str | None = None
    db_password: str | None = None
    db_driver: str | None = None
    db_pool_size: int | None = None
    db_pool_overflow: int | None = None
    db_pool_timeout: int | None = None
    db_pool_recycle: int | None = None
    db_connect_timeout: int | None = None
    db_sslmode: str | None = None

    @field_validator("db_sslmode")
    @classmethod
    def validate_db_sslmode(cls, v: str | None) -> str | None:
        if v is None:
            return v
        return _validate_sslmode(v)


def resolve_connection(
    config_json: dict,
    name: str | None,
    env_name: str = "",
) -> EnvironmentConfig:
    """Return an EnvironmentConfig for a named connection, merging with top-level defaults."""
    base = {k: v for k, v in config_json.items() if k != "connections"}
    connections = config_json.get("connections") or {}
    if name is not None and name in connections:
        entry = connections[name]
        override = {k: v for k, v in entry.items() if v is not None}
        base.update(override)
        resolved_name = f"{env_name}/{name}" if env_name else name
    else:
        resolved_name = env_name
    return EnvironmentConfig(name=resolved_name, **base)


class ApiEndpointEntry(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, hide_input_in_errors=True)

    @model_validator(mode="before")
    @classmethod
    def accept_null_secrets(cls, data: Any) -> Any:
        return _null_secrets_as_empty(data)

    name: str = ""
    base_url: str = ""
    path: str = ""
    method: Literal["GET", "POST"] = "GET"

    auth_type: Literal[
        "none",
        "api_key",
        "bearer",
        "basic",
        "sap_bo_logontoken",
        "sap_bo_basic",
    ] = "none"
    api_key_header: str = "X-API-Key"
    api_key: str = ""
    bearer_token: str = ""
    basic_username: str = ""
    basic_password: str = ""
    sap_bo_logon_token: str = ""
    sap_bo_auth_type: Literal["secEnterprise", "secWinAD", "secLDAP", "secSAPR3"] = "secEnterprise"
    sap_bo_logon_url: str = ""

    headers: dict[str, str] = Field(default_factory=dict)
    query_params: dict[str, str] = Field(default_factory=dict)
    body: dict[str, Any] | None = None

    timeout: int = 30
    verify_ssl: bool = True

    response_format: Literal["json", "csv", "xlsx", "xls"] = "json"
    json_root_path: str = ""

    pagination_type: Literal["none", "cursor", "page"] = "none"
    pagination_cursor_path: str = ""
    pagination_cursor_param: str = "cursor"
    pagination_page_param: str = "page"
    pagination_size_param: str = "limit"
    pagination_page_size: int = 100
    pagination_max_pages: int = Field(default=50, ge=1, le=1000)

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, v: str) -> str:
        from urllib.parse import urlparse
        if v and not urlparse(v).scheme:
            raise ValueError("base_url must include http:// or https://")
        return v

    @field_validator("sap_bo_logon_url")
    @classmethod
    def validate_sap_bo_logon_url(cls, v: str) -> str:
        from urllib.parse import urlparse
        if v and not urlparse(v).scheme:
            raise ValueError("sap_bo_logon_url must include http:// or https://")
        return v

    @field_validator("timeout")
    @classmethod
    def validate_timeout(cls, v: int) -> int:
        if v <= 0:
            raise ValueError(f"must be > 0, got {v}")
        return v


def resolve_api_endpoint(config_json: dict, name: str) -> ApiEndpointEntry:
    """Return the named API endpoint entry from a config's JSON blob."""
    endpoints = config_json.get("api_endpoints") or {}
    if name not in endpoints:
        raise ValueError(f"api_endpoints entry '{name}' not found in config")
    entry = dict(endpoints[name])
    if not entry.get("base_url"):
        base_host = config_json.get("api_base_host") or ""
        path = entry.get("path") or ""
        if not base_host or not path:
            raise ValueError(
                f"api_endpoints entry '{name}' must define base_url, "
                "or path plus a top-level api_base_host"
            )
        entry["base_url"] = base_host.rstrip("/") + "/" + path.lstrip("/")
    return ApiEndpointEntry(name=name, **entry)
