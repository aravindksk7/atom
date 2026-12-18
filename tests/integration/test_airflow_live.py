"""Live integration tests for Airflow 2 (Basic auth, v1) and Airflow 3 (JWT auth, v2).

Gated by RUN_LIVE_GCP_TESTS=1. Expects both `airflow` (127.0.0.1:18085) and
`airflow3` (127.0.0.1:18086) from docker-compose.integration.yml to be running
with the seeded `etl_orders_daily` DAG.
"""
from __future__ import annotations

import os

import pytest
import requests
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from api.services.aws_airflow_service import AwsAirflowService
from etl_framework.repository.database import Base
from etl_framework.repository.repository import ConfigRepository

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_LIVE_GCP_TESTS") != "1",
    reason="live GCP/Airflow tests disabled (set RUN_LIVE_GCP_TESTS=1 to enable)",
)

AIRFLOW_TARGETS = [
    pytest.param(18085, "basic", id="airflow2-basic"),
    pytest.param(18086, "jwt", id="airflow3-jwt"),
]


@pytest.fixture
def config_repo():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield ConfigRepository(db)


def _create_airflow_config(
    repo: ConfigRepository,
    *,
    port: int,
    auth_mode: str,
    password: str,
    suffix: str,
):
    return repo.create(
        f"live-airflow-{auth_mode}-{port}-{suffix}",
        "e2e",
        {
            "airflow_url": f"http://127.0.0.1:{port}",
            "airflow_auth": auth_mode,
            "airflow_username": "admin",
            "airflow_password": password,
        },
    )


@pytest.mark.parametrize(("port", "auth_mode"), AIRFLOW_TARGETS)
def test_live_airflow_list_and_run_dag_to_success(
    config_repo: ConfigRepository,
    port: int,
    auth_mode: str,
) -> None:
    cfg = _create_airflow_config(
        config_repo,
        port=port,
        auth_mode=auth_mode,
        password="admin",
        suffix="ok",
    )
    service = AwsAirflowService(config_repo=config_repo)

    dags = service.list_dags(cfg.id)
    assert any(d["dag_id"] == "etl_orders_daily" for d in dags)

    result = service.run_dag_to_completion(
        cfg.id,
        "etl_orders_daily",
        poll_interval_seconds=1.0,
        max_attempts=60,
    )
    assert result["dag_id"] == "etl_orders_daily"
    assert result["state"] == "success"
    tasks_by_id = {t["task_id"]: t["state"] for t in result["task_instances"]}
    assert tasks_by_id.get("extract_orders") == "success"
    assert tasks_by_id.get("transform_orders") == "success"


@pytest.mark.parametrize(("port", "auth_mode"), AIRFLOW_TARGETS)
def test_live_airflow_wrong_password_redacts_secret(
    config_repo: ConfigRepository,
    port: int,
    auth_mode: str,
) -> None:
    wrong_password = "wrong-secret-airflow-pw-999"
    cfg = _create_airflow_config(
        config_repo,
        port=port,
        auth_mode=auth_mode,
        password=wrong_password,
        suffix="badpw",
    )
    service = AwsAirflowService(config_repo=config_repo)

    with pytest.raises((requests.HTTPError, RuntimeError)) as exc_info:
        service.list_dags(cfg.id)

    err_text = str(exc_info.value)
    assert "401" in err_text or "403" in err_text
    assert wrong_password not in err_text
