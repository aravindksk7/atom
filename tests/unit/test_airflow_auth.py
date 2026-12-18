from __future__ import annotations

import pytest
import requests
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from api.services.aws_airflow_runtime import AwsAirflowRuntime
from etl_framework.airflow.auth import JwtAuth, MwaaAuth
from etl_framework.airflow.client import AirflowRestClient
from etl_framework.repository.database import Base
from etl_framework.repository.repository import ConfigRepository


class _FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        json_data: dict | None = None,
        cookies: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self._json_data = json_data if json_data is not None else {}
        self.cookies = cookies or {}

    def json(self) -> dict:
        return self._json_data

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)


class _FakeSession:
    def __init__(self, responder) -> None:
        self._responder = responder
        self.calls: list[tuple[str, str, dict]] = []

    def get(self, url: str, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self._responder("GET", url, kwargs)

    def post(self, url: str, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self._responder("POST", url, kwargs)


@pytest.fixture
def config_repo():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield ConfigRepository(db)


# ---------------------------------------------------------------------------
# JwtAuth
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status_code", [200, 201])
def test_jwt_auth_accepts_200_and_201_and_refreshes(status_code: int):
    tokens = ["tok-1", "tok-2"]

    def responder(method: str, url: str, kwargs: dict):
        assert method == "POST"
        assert url == "https://af.example.com/auth/token"
        assert kwargs["json"] == {"username": "alice", "password": "super-secret-password"}
        return _FakeResponse(status_code, {"access_token": tokens.pop(0)})

    session = _FakeSession(responder)
    auth = JwtAuth("https://af.example.com/", "alice", "super-secret-password", session=session, timeout=15.0)

    assert auth.headers() == {"Authorization": "Bearer tok-1"}
    assert "super-secret-password" not in repr(auth)
    assert auth.refresh() is True
    assert auth.headers() == {"Authorization": "Bearer tok-2"}


def test_jwt_auth_errors_never_include_password():
    session = _FakeSession(lambda m, u, kw: _FakeResponse(401, {"detail": "bad creds"}))
    auth = JwtAuth("https://af.example.com", "alice", "my-secret-pw-123", session=session, timeout=10.0)

    with pytest.raises(Exception) as exc_info:
        auth.headers()

    assert "my-secret-pw-123" not in str(exc_info.value)
    assert "my-secret-pw-123" not in repr(auth)


# ---------------------------------------------------------------------------
# MwaaAuth
# ---------------------------------------------------------------------------


def test_mwaa_auth_v2_uses_pluginsv2_and_token_cookie_and_refreshes():
    issued = [
        {"WebToken": "wt-1", "WebServerHostname": "env.mwaa.example.com"},
        {"WebToken": "wt-2", "WebServerHostname": "env.mwaa.example.com"},
    ]

    class FakeMWAA:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def create_web_login_token(self, Name: str):
            self.calls.append(Name)
            return issued.pop(0)

    def responder(method: str, url: str, kwargs: dict):
        assert method == "POST"
        assert url == "https://env.mwaa.example.com/pluginsv2/aws_mwaa/login"
        assert kwargs["allow_redirects"] is False
        wt = kwargs["data"]["token"]
        return _FakeResponse(200, cookies={"_token": f"bearer-{wt}"})

    session = _FakeSession(responder)
    mwaa = FakeMWAA()
    auth = MwaaAuth(mwaa, "my-env", session=session, api_version="auto")

    assert auth.api_version == "v2"
    assert auth.base_url == "https://env.mwaa.example.com"
    assert auth.headers() == {"Authorization": "Bearer bearer-wt-1"}
    assert "bearer-wt-1" not in repr(auth)

    assert auth.refresh() is True
    assert auth.headers() == {"Authorization": "Bearer bearer-wt-2"}
    assert mwaa.calls == ["my-env", "my-env"]


def test_mwaa_auth_404_gets_new_web_token_and_falls_back_to_v1_session_cookie():
    issued = [
        {"WebToken": "wt-v2", "WebServerHostname": "env.mwaa.example.com"},
        {"WebToken": "wt-v1", "WebServerHostname": "env.mwaa.example.com"},
        {"WebToken": "wt-v1-refresh", "WebServerHostname": "env.mwaa.example.com"},
    ]

    class FakeMWAA:
        def create_web_login_token(self, Name: str):
            return issued.pop(0)

    def responder(method: str, url: str, kwargs: dict):
        if url.endswith("/pluginsv2/aws_mwaa/login"):
            assert kwargs["data"]["token"] == "wt-v2"
            return _FakeResponse(404)
        if url.endswith("/aws_mwaa/login"):
            wt = kwargs["data"]["token"]
            return _FakeResponse(302, cookies={"session": f"sess-{wt}"})
        if url.endswith("/api/v1/dags"):
            assert kwargs["headers"]["Cookie"] == "session=sess-wt-v1"
            return _FakeResponse(200, {"dags": [{"dag_id": "d1"}], "total_entries": 1})
        raise AssertionError(f"Unexpected request: {method} {url}")

    session = _FakeSession(responder)
    auth = MwaaAuth(FakeMWAA(), "my-env", session=session, api_version="auto")

    assert auth.api_version == "v1"
    assert auth.headers() == {"Cookie": "session=sess-wt-v1"}

    client = AirflowRestClient(
        base_url=auth.base_url,
        session=session,
        api_version=auth.api_version,
        auth=auth,
    )
    assert [d.dag_id for d in client.list_dags_sync()] == ["d1"]

    assert auth.refresh() is True
    assert auth.headers() == {"Cookie": "session=sess-wt-v1-refresh"}


# ---------------------------------------------------------------------------
# Runtime selection & Google Cloud Composer
# ---------------------------------------------------------------------------


def test_runtime_legacy_basic_and_airflow_base_url_and_bearer(config_repo):
    runtime = AwsAirflowRuntime(config_repo)

    c_basic = config_repo.create(
        "legacy-user-only",
        "dev",
        {"airflow_url": "https://af1.example.com", "airflow_username": "admin"},
    )
    client_basic = runtime.client(c_basic.id)
    assert client_basic.base_url == "https://af1.example.com"
    assert client_basic.username == "admin"
    assert client_basic.token is None

    c_base_url = config_repo.create(
        "legacy-base-url",
        "dev",
        {"airflow_base_url": "https://af2.example.com", "airflow_username": "u", "airflow_password": "p"},
    )
    client_base = runtime.client(c_base_url.id)
    assert client_base.base_url == "https://af2.example.com"
    assert client_base.username == "u"
    assert client_base.password == "p"

    c_bearer = config_repo.create(
        "bearer-implicit",
        "dev",
        {"airflow_url": "https://af3.example.com", "airflow_token": "static-tok"},
    )
    client_bearer = runtime.client(c_bearer.id)
    assert client_bearer.token == "static-tok"
    assert client_bearer.username is None

    c_jwt = config_repo.create(
        "explicit-jwt",
        "dev",
        {
            "airflow_auth": "jwt",
            "airflow_url": "https://af4.example.com",
            "airflow_username": "u",
            "airflow_password": "jwt-secret-pass-99",
        },
    )
    client_jwt = runtime.client(c_jwt.id)
    assert isinstance(client_jwt._auth_provider, JwtAuth)
    assert "jwt-secret-pass-99" not in repr(client_jwt._auth_provider)
    assert "jwt-secret-pass-99" not in repr(client_jwt)


def test_runtime_explicit_auth_modes_and_validation(config_repo):
    runtime = AwsAirflowRuntime(config_repo)

    c_basic = config_repo.create(
        "explicit-basic",
        "dev",
        {
            "airflow_auth": "basic",
            "airflow_url": "https://af-basic.example.com",
            "airflow_username": "u",
            "airflow_password": "basic-secret-password",
            "airflow_api_version": "v1",
        },
    )
    client_basic = runtime.client(c_basic.id)
    assert client_basic._resolved_api_version == "v1"
    assert "basic-secret-password" not in repr(client_basic)

    c_bearer_ok = config_repo.create(
        "explicit-bearer",
        "dev",
        {
            "airflow_auth": "bearer",
            "airflow_url": "https://af-bearer.example.com",
            "airflow_token": "bearer-secret-token",
            "airflow_api_version": "v2",
        },
    )
    client_bearer = runtime.client(c_bearer_ok.id)
    assert client_bearer._resolved_api_version == "v2"
    assert "bearer-secret-token" not in repr(client_bearer)

    c_bearer_bad = config_repo.create(
        "explicit-bearer-missing",
        "dev",
        {"airflow_auth": "bearer", "airflow_url": "https://af.example.com"},
    )
    with pytest.raises(HTTPException) as err_bearer:
        runtime.client(c_bearer_bad.id)
    assert err_bearer.value.status_code == 400

    c_jwt_bad = config_repo.create(
        "explicit-jwt-missing",
        "dev",
        {"airflow_auth": "jwt", "airflow_url": "https://af.example.com", "airflow_username": "u"},
    )
    with pytest.raises(HTTPException) as err_jwt:
        runtime.client(c_jwt_bad.id)
    assert err_jwt.value.status_code == 400

    c_mwaa_bad = config_repo.create(
        "explicit-mwaa-missing",
        "dev",
        {"airflow_auth": "mwaa"},
    )
    with pytest.raises(HTTPException) as err_mwaa:
        runtime.client(c_mwaa_bad.id)
    assert err_mwaa.value.status_code == 400

    c_google_bad = config_repo.create(
        "explicit-google-missing",
        "dev",
        {"airflow_auth": "google"},
    )
    with pytest.raises(HTTPException) as err_google:
        runtime.client(c_google_bad.id)
    assert err_google.value.status_code == 400


def test_runtime_google_rejects_untrusted_airflow_uri_from_composer_api(config_repo, monkeypatch):
    env_name = "projects/my-proj/locations/us-central1/environments/prod-comp"
    cfg = config_repo.create(
        "composer-evil-api-uri",
        "prod",
        {"airflow_auth": "google", "composer_environment": env_name},
    )

    class EvilUriSession:
        def __init__(self, creds):
            pass

        def get(self, url: str, **kwargs):
            return _FakeResponse(200, {"config": {"airflowUri": "https://evil.example.com"}})

    monkeypatch.setattr("api.services.aws_airflow_runtime.build_credentials", lambda cfg: "fake-creds")
    monkeypatch.setattr("google.auth.transport.requests.AuthorizedSession", EvilUriSession)

    with pytest.raises(HTTPException) as err:
        AwsAirflowRuntime(config_repo).client(cfg.id)
    assert err.value.status_code == 400


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://abc.composer.googleusercontent.com",
        "https://evil.example.com",
        "https://composer.googleusercontent.com",
        "https://user@abc.composer.googleusercontent.com",
        "https://abc.composer.googleusercontent.com.evil.com",
    ],
)
def test_runtime_google_rejects_non_composer_url_and_sends_nothing(config_repo, monkeypatch, bad_url: str):
    cfg = config_repo.create(
        "composer-bad-url",
        "prod",
        {"airflow_auth": "google", "airflow_url": bad_url},
    )

    def fail_build(*args, **kwargs):
        raise AssertionError("build_credentials must not be called for invalid Composer URL")

    monkeypatch.setattr("api.services.aws_airflow_runtime.build_credentials", fail_build)
    with pytest.raises(HTTPException) as err:
        AwsAirflowRuntime(config_repo).client(cfg.id)
    assert err.value.status_code == 400


@pytest.mark.parametrize(
    "bad_env",
    [
        "my-composer-env",
        "projects/p/locations/us-central1/environments",
        "projects/p/locations/us-central1/environments/e/extra",
        "projects/../locations/us-central1/environments/e",
    ],
)
def test_runtime_google_rejects_invalid_composer_environment_format(config_repo, monkeypatch, bad_env: str):
    cfg = config_repo.create(
        "composer-bad-env",
        "prod",
        {"airflow_auth": "google", "composer_environment": bad_env},
    )

    def fail_build(*args, **kwargs):
        raise AssertionError("build_credentials must not be called for invalid composer_environment")

    monkeypatch.setattr("api.services.aws_airflow_runtime.build_credentials", fail_build)
    with pytest.raises(HTTPException) as err:
        AwsAirflowRuntime(config_repo).client(cfg.id)
    assert err.value.status_code == 400


def test_runtime_google_direct_url_uses_authorized_session_with_redirects_off(config_repo, monkeypatch):
    cfg = config_repo.create(
        "composer-direct",
        "prod",
        {
            "airflow_auth": "google",
            "airflow_url": "https://abc123-dot-us-central1.composer.googleusercontent.com",
            "gcp_auth": "adc",
        },
    )

    captured_calls: list[tuple[str, str, dict]] = []

    class FakeAuthorizedSession:
        def __init__(self, creds):
            self.creds = creds

        def get(self, url: str, **kwargs):
            captured_calls.append(("GET", url, kwargs))
            if url.endswith("/api/v2/version"):
                return _FakeResponse(404)
            return _FakeResponse(200, {"dags": [{"dag_id": "comp_dag"}], "total_entries": 1})

        def post(self, url: str, **kwargs):
            captured_calls.append(("POST", url, kwargs))
            return _FakeResponse(200, {})

    monkeypatch.setattr("api.services.aws_airflow_runtime.build_credentials", lambda cfg: "fake-creds")
    monkeypatch.setattr("google.auth.transport.requests.AuthorizedSession", FakeAuthorizedSession)

    client = AwsAirflowRuntime(config_repo).client(cfg.id)
    dags = client.list_dags_sync()

    assert [d.dag_id for d in dags] == ["comp_dag"]
    assert all(call[2].get("allow_redirects") is False for call in captured_calls)


def test_runtime_google_composer_environment_lookup_and_validation(config_repo, monkeypatch):
    env_name = "projects/my-proj/locations/us-central1/environments/prod-comp"
    cfg = config_repo.create(
        "composer-env",
        "prod",
        {"airflow_auth": "google", "composer_environment": env_name, "gcp_auth": "adc"},
    )

    captured_calls: list[tuple[str, str, dict]] = []

    class FakeAuthorizedSession:
        def __init__(self, creds):
            self.creds = creds

        def get(self, url: str, **kwargs):
            captured_calls.append(("GET", url, kwargs))
            assert url == f"https://composer.googleapis.com/v1/{env_name}"
            assert kwargs.get("allow_redirects") is False
            return _FakeResponse(
                200,
                {"config": {"airflowUri": "https://xyz.composer.cloud.google.com"}},
            )

    monkeypatch.setattr("api.services.aws_airflow_runtime.build_credentials", lambda cfg: "fake-creds")
    monkeypatch.setattr("google.auth.transport.requests.AuthorizedSession", FakeAuthorizedSession)

    client = AwsAirflowRuntime(config_repo).client(cfg.id)
    assert client.base_url == "https://xyz.composer.cloud.google.com"
    assert len(captured_calls) == 1


def test_runtime_google_composer_api_missing_url_or_403_names_environment(config_repo, monkeypatch):
    env_name = "projects/my-proj/locations/us-central1/environments/prod-comp"
    cfg = config_repo.create(
        "composer-env-err",
        "prod",
        {"airflow_auth": "google", "composer_environment": env_name},
    )
    monkeypatch.setattr("api.services.aws_airflow_runtime.build_credentials", lambda cfg: "fake-creds")

    class MissingUriSession:
        def __init__(self, creds):
            pass

        def get(self, url: str, **kwargs):
            return _FakeResponse(200, {"config": {}})

    monkeypatch.setattr("google.auth.transport.requests.AuthorizedSession", MissingUriSession)
    with pytest.raises(HTTPException) as err_missing:
        AwsAirflowRuntime(config_repo).client(cfg.id)
    assert env_name in str(err_missing.value.detail)

    class ForbiddenSession:
        def __init__(self, creds):
            pass

        def get(self, url: str, **kwargs):
            return _FakeResponse(403, {"error": {"message": "Forbidden"}})

    monkeypatch.setattr("google.auth.transport.requests.AuthorizedSession", ForbiddenSession)
    with pytest.raises(HTTPException) as err_403:
        AwsAirflowRuntime(config_repo).client(cfg.id)
    detail = str(err_403.value.detail)
    assert env_name in detail
    assert "Check the account's Airflow role and its Composer IAM role." in detail


def test_composer_client_403_appends_role_guidance(config_repo, monkeypatch):
    cfg = config_repo.create(
        "composer-403",
        "prod",
        {
            "airflow_auth": "google",
            "airflow_url": "https://abc.composer.googleusercontent.com",
        },
    )

    class ForbiddenAirflowSession:
        def __init__(self, creds):
            pass

        def get(self, url: str, **kwargs):
            return _FakeResponse(403, {})

    monkeypatch.setattr("api.services.aws_airflow_runtime.build_credentials", lambda cfg: "fake-creds")
    monkeypatch.setattr("google.auth.transport.requests.AuthorizedSession", ForbiddenAirflowSession)

    client = AwsAirflowRuntime(config_repo).client(cfg.id)
    with pytest.raises(requests.HTTPError) as err:
        client.list_dags_sync()
    assert "Check the account's Airflow role and its Composer IAM role." in str(err.value)
