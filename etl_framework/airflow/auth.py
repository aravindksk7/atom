from __future__ import annotations

import re
from typing import Any, Literal, Protocol, runtime_checkable
from urllib.parse import urlparse

import requests

COMPOSER_HOST_SUFFIXES = (
    ".composer.googleusercontent.com",
    ".composer.cloud.google.com",
)
_COMPOSER_ENV_RE = re.compile(
    r"^projects/([^/\s]+)/locations/([^/\s]+)/environments/([^/\s]+)$"
)


@runtime_checkable
class AirflowAuth(Protocol):
    """Authentication provider for AirflowRestClient."""

    def headers(self) -> dict[str, str]: ...
    def refresh(self) -> bool: ...


def is_composer_url(url: str) -> bool:
    """Return True if url is an https URL on a valid Cloud Composer host."""
    if not isinstance(url, str) or not url.strip():
        return False
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() != "https":
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    return any(
        host.endswith(suffix) and len(host) > len(suffix)
        for suffix in COMPOSER_HOST_SUFFIXES
    )


def validate_composer_environment(name: str) -> str:
    """Validate Cloud Composer resource name (projects/*/locations/*/environments/*)."""
    cleaned = (name or "").strip()
    match = _COMPOSER_ENV_RE.match(cleaned)
    if not match or any(part in (".", "..") for part in match.groups()):
        raise ValueError(
            "composer_environment must match projects/*/locations/*/environments/*"
        )
    return cleaned


class JwtAuth:
    """Airflow 3 JWT authentication via POST /auth/token."""

    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        session: requests.Session | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.username = username
        self._password = password
        self._session = session or requests.Session()
        self.timeout = timeout
        self._token: str | None = None

    def _login(self) -> str:
        url = f"{self.base_url}/auth/token"
        try:
            resp = self._session.post(
                url,
                json={"username": self.username, "password": self._password},
                timeout=self.timeout,
            )
        except Exception as exc:
            if self._password and self._password in str(exc):
                raise RuntimeError(
                    f"Airflow JWT authentication failed ({type(exc).__name__})"
                ) from None
            raise

        status = (
            resp.status_code
            if isinstance(getattr(resp, "status_code", None), int)
            else None
        )
        if status not in (200, 201):
            raise RuntimeError(
                f"Airflow JWT authentication failed with status {status}"
            )
        data = resp.json()
        token = data.get("access_token") if isinstance(data, dict) else None
        if not token:
            raise RuntimeError("Airflow JWT response missing access_token")
        self._token = str(token)
        return self._token

    def headers(self) -> dict[str, str]:
        if self._token is None:
            self._login()
        return {"Authorization": f"Bearer {self._token}"}

    def refresh(self) -> bool:
        self._token = None
        self._login()
        return True

    def __repr__(self) -> str:
        return f"JwtAuth(base_url={self.base_url!r}, username={self.username!r})"


class MwaaAuth:
    """AWS MWAA token-to-session/bearer exchange authentication."""

    def __init__(
        self,
        mwaa_client: Any,
        environment_name: str,
        session: requests.Session | None = None,
        api_version: Literal["v1", "v2", "auto"] = "auto",
        timeout: float = 30.0,
    ) -> None:
        self._mwaa_client = mwaa_client
        self.environment_name = environment_name
        self._session = session or requests.Session()
        self._requested_api_version = api_version
        self.timeout = timeout
        self.base_url: str = ""
        self.api_version: Literal["v1", "v2"] = "v2" if api_version == "v2" else "v1"
        self._resolved = False
        self._bearer_token: str | None = None
        self._session_cookie: str | None = None
        self.refresh()

    def _exchange_for_version(self, target_version: Literal["v1", "v2"]) -> bool:
        token_data = self._mwaa_client.create_web_login_token(Name=self.environment_name)
        host = str(token_data["WebServerHostname"]).strip()
        web_token = str(token_data["WebToken"])
        self.base_url = f"https://{host}"

        if target_version == "v2":
            path = "/pluginsv2/aws_mwaa/login"
            cookie_name = "_token"
        else:
            path = "/aws_mwaa/login"
            cookie_name = "session"

        resp = self._session.post(
            f"{self.base_url}{path}",
            data={"token": web_token},
            allow_redirects=False,
            timeout=self.timeout,
        )
        status = (
            resp.status_code
            if isinstance(getattr(resp, "status_code", None), int)
            else None
        )
        if (
            target_version == "v2"
            and status == 404
            and not self._resolved
            and self._requested_api_version == "auto"
        ):
            return False

        if status is not None and status >= 400:
            raise RuntimeError(
                f"MWAA login failed at {path} with status {status}"
            )

        cookies = getattr(resp, "cookies", None)
        cookie_val = cookies.get(cookie_name) if cookies is not None else None
        if not cookie_val:
            raise RuntimeError(
                f"MWAA login at {path} did not return {cookie_name!r} cookie"
            )

        if target_version == "v2":
            self._bearer_token = str(cookie_val)
            self._session_cookie = None
            self.api_version = "v2"
        else:
            self._session_cookie = str(cookie_val)
            self._bearer_token = None
            self.api_version = "v1"
        self._resolved = True
        return True

    def refresh(self) -> bool:
        if self._resolved:
            self._exchange_for_version(self.api_version)
            return True
        if self._requested_api_version == "v1":
            self._exchange_for_version("v1")
            return True
        if self._requested_api_version == "v2":
            self._exchange_for_version("v2")
            return True
        if not self._exchange_for_version("v2"):
            self._exchange_for_version("v1")
        return True

    def headers(self) -> dict[str, str]:
        if self._bearer_token:
            return {"Authorization": f"Bearer {self._bearer_token}"}
        if self._session_cookie:
            return {"Cookie": f"session={self._session_cookie}"}
        return {}

    def __repr__(self) -> str:
        return (
            f"MwaaAuth(environment_name={self.environment_name!r}, "
            f"api_version={self.api_version!r})"
        )
