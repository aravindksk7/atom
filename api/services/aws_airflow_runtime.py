from __future__ import annotations

from typing import Any, Literal

import requests
from fastapi import HTTPException

from etl_framework.airflow.auth import (
    JwtAuth,
    MwaaAuth,
    is_composer_url,
    validate_composer_environment,
)
from etl_framework.airflow.client import AirflowRestClient
from etl_framework.aws.config import AWSConfig
from etl_framework.aws.session import AWSSession
from etl_framework.config.models import EnvironmentConfig
from etl_framework.gcp.config import gcp_config_from_env
from etl_framework.gcp.credentials import build_credentials
from etl_framework.repository.repository import ConfigRepository

_COMPOSER_403_GUIDANCE = "Check the account's Airflow role and its Composer IAM role."


class AwsAirflowRuntime:
    def __init__(self, config_repo: ConfigRepository) -> None:
        self._config_repo = config_repo

    def config_id(self, config_ref: int | str) -> int:
        try:
            return int(config_ref)
        except (TypeError, ValueError):
            cfg = self._config_repo.get_by_name(str(config_ref))
            if cfg is None:
                raise HTTPException(status_code=404, detail="Config not found")
            return int(cfg.id)

    def env(self, config_ref: int | str) -> EnvironmentConfig:
        cfg = self._config_repo.get(self.config_id(config_ref))
        if cfg is None:
            raise HTTPException(status_code=404, detail="Config not found")
        return EnvironmentConfig(name=cfg.env_name, **cfg.config_json)

    def client(self, config_ref: int | str, override: Any | None = None) -> AirflowRestClient:
        if override is not None:
            return override
        cfg = self._config_repo.get(self.config_id(config_ref))
        if cfg is None:
            raise HTTPException(status_code=404, detail="Config not found")
        data = cfg.config_json or {}
        auth_mode = str(data.get("airflow_auth") or "").strip()
        raw_version = str(data.get("airflow_api_version") or "").strip()
        api_version: Literal["v1", "v2", "auto"]
        if raw_version == "":
            api_version = "auto"
        elif raw_version in ("v1", "v2"):
            api_version = raw_version  # type: ignore[assignment]
        else:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported airflow_api_version: {raw_version!r}",
            )

        mwaa_environment = str(data.get("mwaa_environment") or "").strip()
        if auth_mode == "":
            if mwaa_environment:
                return self._mwaa_client(data, mwaa_environment, api_version=api_version)
            return self._standalone_client(data, api_version=api_version)
        if auth_mode == "mwaa":
            if not mwaa_environment:
                raise HTTPException(
                    status_code=400,
                    detail="mwaa_environment is required for mwaa Airflow auth",
                )
            return self._mwaa_client(data, mwaa_environment, api_version=api_version)
        if auth_mode == "google":
            return self._google_client(data, env_name=cfg.env_name, api_version=api_version)
        if auth_mode == "jwt":
            return self._jwt_client(data, api_version=api_version)
        if auth_mode == "bearer":
            return self._bearer_client(data, api_version=api_version)
        if auth_mode == "basic":
            return self._basic_client(data, api_version=api_version)
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported airflow_auth: {auth_mode!r}",
        )

    @staticmethod
    def _require_base_url(data: dict[str, Any]) -> str:
        base_url = data.get("airflow_url") or data.get("airflow_base_url")
        if not base_url:
            raise HTTPException(
                status_code=400,
                detail="airflow_url is required for standalone Airflow config",
            )
        return str(base_url)

    def _standalone_client(
        self,
        data: dict[str, Any],
        *,
        api_version: Literal["v1", "v2", "auto"] = "auto",
    ) -> AirflowRestClient:
        base_url = self._require_base_url(data)
        username = str(data["airflow_username"]) if data.get("airflow_username") else None
        password = str(data["airflow_password"]) if data.get("airflow_password") else None
        token = str(data["airflow_token"]) if data.get("airflow_token") else None
        if token and not username and not password:
            return AirflowRestClient(
                base_url=base_url,
                token=token,
                api_version=api_version,
            )
        return AirflowRestClient(
            base_url=base_url,
            username=username,
            password=password,
            api_version=api_version,
        )

    def _basic_client(
        self,
        data: dict[str, Any],
        *,
        api_version: Literal["v1", "v2", "auto"] = "auto",
    ) -> AirflowRestClient:
        base_url = self._require_base_url(data)
        return AirflowRestClient(
            base_url=base_url,
            username=str(data["airflow_username"]) if data.get("airflow_username") else None,
            password=str(data["airflow_password"]) if data.get("airflow_password") else None,
            api_version=api_version,
        )

    def _bearer_client(
        self,
        data: dict[str, Any],
        *,
        api_version: Literal["v1", "v2", "auto"] = "auto",
    ) -> AirflowRestClient:
        base_url = self._require_base_url(data)
        token = str(data["airflow_token"]) if data.get("airflow_token") else None
        if not token:
            raise HTTPException(
                status_code=400,
                detail="airflow_token is required for bearer Airflow auth",
            )
        return AirflowRestClient(
            base_url=base_url,
            token=token,
            api_version=api_version,
        )

    def _jwt_client(
        self,
        data: dict[str, Any],
        *,
        api_version: Literal["v1", "v2", "auto"] = "auto",
    ) -> AirflowRestClient:
        base_url = self._require_base_url(data)
        username = str(data["airflow_username"]) if data.get("airflow_username") else ""
        password = str(data["airflow_password"]) if data.get("airflow_password") else ""
        if not username or not password:
            raise HTTPException(
                status_code=400,
                detail="airflow_username and airflow_password are required for jwt Airflow auth",
            )
        session = requests.Session()
        auth = JwtAuth(base_url, username, password, session=session)
        return AirflowRestClient(
            base_url=base_url,
            session=session,
            api_version=api_version,
            auth=auth,
        )

    def _mwaa_client(
        self,
        data: dict[str, Any],
        mwaa_environment: str,
        *,
        api_version: Literal["v1", "v2", "auto"] = "auto",
    ) -> AirflowRestClient:
        aws_cfg = AWSConfig(
            region=data.get("aws_region") or "",
            access_key_id=data.get("aws_access_key_id") or "",
            secret_access_key=data.get("aws_secret_access_key") or "",
            session_token=data.get("aws_session_token") or "",
            endpoint_url=data.get("aws_endpoint_url") or "",
            verify_ssl=bool(data.get("aws_verify_ssl", True)),
        )
        mwaa = AWSSession(aws_cfg).client("mwaa")
        session = requests.Session()
        auth = MwaaAuth(mwaa, mwaa_environment, session=session, api_version=api_version)
        return AirflowRestClient(
            base_url=auth.base_url,
            session=session,
            api_version=auth.api_version,
            auth=auth,
        )

    def _google_client(
        self,
        data: dict[str, Any],
        *,
        env_name: str = "",
        api_version: Literal["v1", "v2", "auto"] = "auto",
    ) -> AirflowRestClient:
        airflow_url = str(data.get("airflow_url") or data.get("airflow_base_url") or "").strip()
        composer_env = str(data.get("composer_environment") or "").strip()

        if airflow_url:
            if not is_composer_url(airflow_url):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "airflow_url for google auth must use https on a host ending "
                        ".composer.googleusercontent.com or .composer.cloud.google.com"
                    ),
                )
        elif composer_env:
            try:
                composer_env = validate_composer_environment(composer_env)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        else:
            raise HTTPException(
                status_code=400,
                detail="airflow_url or composer_environment is required for google Airflow auth",
            )

        env_cfg = EnvironmentConfig(
            name=env_name,
            **{"db_host": "", "db_password": "", **data},
        )
        gcp_cfg = gcp_config_from_env(env_cfg)
        creds = build_credentials(gcp_cfg)

        from google.auth.transport.requests import AuthorizedSession

        auth_session = AuthorizedSession(creds)

        if not airflow_url:
            api_url = f"https://composer.googleapis.com/v1/{composer_env}"
            resp = auth_session.get(api_url, timeout=30.0, allow_redirects=False)
            status = resp.status_code if isinstance(getattr(resp, "status_code", None), int) else None
            if status == 403:
                raise HTTPException(
                    status_code=403,
                    detail=(
                        f"Permission denied accessing Composer environment {composer_env!r}. "
                        f"{_COMPOSER_403_GUIDANCE}"
                    ),
                )
            if status is None or status >= 400 or (300 <= status < 400):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Failed to look up Composer environment {composer_env!r} "
                        f"(status {status})"
                    ),
                )
            payload = resp.json() if hasattr(resp, "json") else {}
            airflow_url = str(((payload or {}).get("config") or {}).get("airflowUri") or "").strip()
            if not airflow_url:
                raise HTTPException(
                    status_code=400,
                    detail=f"Composer environment {composer_env!r} has no config.airflowUri",
                )
            if not is_composer_url(airflow_url):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Composer environment {composer_env!r} returned untrusted "
                        "airflowUri host"
                    ),
                )

        return AirflowRestClient(
            base_url=airflow_url,
            session=auth_session,
            api_version=api_version,
            allow_redirects=False,
            is_composer=True,
        )
