from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs, urlparse

from fastapi import HTTPException

from etl_framework.aws.config import aws_config_from_env
from etl_framework.aws.session import AWSSession
from etl_framework.config.models import EnvironmentConfig
from etl_framework.repository.repository import ConfigRepository


def _athena_rest_to_json11(request: Any, **kwargs: Any) -> None:
    """Translate botocore >=1.44 rest-json Athena requests to JSON 1.1 for local emulators like floci."""
    parsed = urlparse(request.url)
    path = parsed.path.rstrip("/")
    parts = [p for p in path.split("/") if p]
    if path == "/query-executions" and request.method == "POST":
        target = "AmazonAthena.StartQueryExecution"
    elif len(parts) == 2 and parts[0] == "query-executions" and request.method == "GET":
        target = "AmazonAthena.GetQueryExecution"
        request.method = "POST"
        request.body = json.dumps({"QueryExecutionId": parts[1]}).encode("utf-8")
    elif len(parts) == 3 and parts[0] == "query-executions" and parts[2] == "results" and request.method == "GET":
        target = "AmazonAthena.GetQueryResults"
        qs = parse_qs(parsed.query)
        payload: dict[str, Any] = {"QueryExecutionId": parts[1]}
        if "MaxResults" in qs:
            payload["MaxResults"] = int(qs["MaxResults"][0])
        if "NextToken" in qs:
            payload["NextToken"] = qs["NextToken"][0]
        request.method = "POST"
        request.body = json.dumps(payload).encode("utf-8")
    else:
        return
    request.url = f"{parsed.scheme}://{parsed.netloc}/"
    request.headers["X-Amz-Target"] = target
    request.headers["Content-Type"] = "application/x-amz-json-1.1"
    if isinstance(request.body, (bytes, bytearray)):
        request.headers["Content-Length"] = str(len(request.body))


def _is_custom_emulator_endpoint(endpoint_url: str) -> bool:
    if not endpoint_url:
        return False
    host = (urlparse(endpoint_url).hostname or "").lower()
    return bool(host) and not host.endswith((".amazonaws.com", ".amazonaws.com.cn"))


class AwsAthenaRuntime:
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

    def client(self, config_ref: int | str, override: Any | None = None) -> Any:
        if override is not None:
            return override
        aws_cfg = aws_config_from_env(self.env(config_ref))
        client = AWSSession(aws_cfg).client("athena")
        if _is_custom_emulator_endpoint(aws_cfg.endpoint_url):
            client.meta.events.register("before-send.athena.*", _athena_rest_to_json11)
        return client
