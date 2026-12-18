from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from etl_framework.exceptions import GCPCredentialError
from etl_framework.gcp.config import GcpConfig

if TYPE_CHECKING:
    import google.auth.credentials

CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"

_SERVICE_ACCOUNT_TOKEN_URI = "https://oauth2.googleapis.com/token"
_STS_HOST = "sts.googleapis.com"
_IAM_IMPERSONATION_HOST = "iamcredentials.googleapis.com"
_AWS_STS_HOST_RE = re.compile(r"^sts\.(?:\{region\}|[a-z0-9]+(?:-[a-z0-9]+)*)\.amazonaws\.com$")
_IMDS_HOSTS = frozenset({"169.254.169.254", "[fd00:ec2::254]"})
_IMDS_URL_KEYS = ("url", "region_url", "imdsv2_session_token_url")
_GOOGLEAPIS_HOST_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*\.googleapis\.com$"
)
_GCP_OAUTH_AUTH_MODES = frozenset({"adc", "credentials_json", "gcp_adc", "gcp_json"})


def validate_gcp_endpoint_url(endpoint_url: str, auth: str) -> str:
    """Validate a custom GCP endpoint URL against the configured auth mode."""
    url = (endpoint_url or "").strip()
    if not url:
        return ""
    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError:
        raise GCPCredentialError(f"Invalid endpoint URL port in {url!r}") from None

    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        if auth == "anonymous":
            raise GCPCredentialError(
                "Endpoint URL must be an http:// or https:// URL without embedded credentials"
            ) from None
        raise GCPCredentialError(
            "Custom endpoint URLs with Google credentials must use HTTPS on a *.googleapis.com host; use anonymous auth for emulators"
        ) from None

    if auth == "anonymous":
        return url

    if auth in _GCP_OAUTH_AUTH_MODES:
        host = parsed.hostname.lower()
        if (
            parsed.scheme != "https"
            or port not in (None, 443)
            or not _GOOGLEAPIS_HOST_RE.match(host)
        ):
            raise GCPCredentialError(
                "Custom endpoint URLs with Google credentials must use HTTPS on a *.googleapis.com host; use anonymous auth for emulators"
            ) from None
        return url

    raise GCPCredentialError(f"Unsupported GCP auth mode: {auth!r}") from None


def _parse_checked_url(url: Any, *, field_name: str, allowed_schemes: tuple[str, ...]) -> str:
    if not isinstance(url, str) or not url.strip():
        raise GCPCredentialError(f"Invalid or empty {field_name} in credential JSON") from None
    parsed = urlparse(url)
    if (
        parsed.scheme not in allowed_schemes
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port is not None
    ):
        raise GCPCredentialError(f"Disallowed URL format for {field_name}") from None
    return parsed.netloc


def _validate_universe_domain(info: dict[str, Any]) -> None:
    universe_domain = info.get("universe_domain")
    if universe_domain is not None and universe_domain != "googleapis.com":
        raise GCPCredentialError("Unsupported universe_domain in credential JSON") from None


def _build_service_account_credentials(info: dict[str, Any]) -> google.auth.credentials.Credentials:
    from google.oauth2 import service_account

    if info.get("token_uri") != _SERVICE_ACCOUNT_TOKEN_URI:
        raise GCPCredentialError("Unsupported service account token_uri") from None
    _validate_universe_domain(info)

    try:
        return service_account.Credentials.from_service_account_info(
            info,
            scopes=[CLOUD_PLATFORM_SCOPE],
        )
    except (ValueError, TypeError) as exc:
        raise GCPCredentialError(
            f"Invalid service account credentials JSON ({type(exc).__name__})"
        ) from None


def _validate_aws_federation_info(info: dict[str, Any]) -> None:
    _validate_universe_domain(info)

    token_url_host = _parse_checked_url(
        info.get("token_url"),
        field_name="token_url",
        allowed_schemes=("https",),
    )
    if token_url_host != _STS_HOST:
        raise GCPCredentialError("Disallowed token_url host in federation JSON") from None

    impersonation_url = info.get("service_account_impersonation_url")
    if impersonation_url is not None:
        imp_host = _parse_checked_url(
            impersonation_url,
            field_name="service_account_impersonation_url",
            allowed_schemes=("https",),
        )
        if imp_host != _IAM_IMPERSONATION_HOST:
            raise GCPCredentialError(
                "Disallowed service_account_impersonation_url host in federation JSON"
            ) from None

    token_info_url = info.get("token_info_url")
    if token_info_url is not None:
        info_host = _parse_checked_url(
            token_info_url,
            field_name="token_info_url",
            allowed_schemes=("https",),
        )
        if info_host != _STS_HOST:
            raise GCPCredentialError("Disallowed token_info_url host in federation JSON") from None

    source = info.get("credential_source")
    if not isinstance(source, dict):
        raise GCPCredentialError("Federation credential_source must be a JSON object") from None

    if "executable" in source or "file" in source:
        raise GCPCredentialError(
            "Federation credential_source must not define executable or file sources"
        ) from None

    if source.get("environment_id") != "aws1":
        raise GCPCredentialError(
            "Federation credential_source.environment_id must be 'aws1'"
        ) from None

    verification_host = _parse_checked_url(
        source.get("regional_cred_verification_url"),
        field_name="credential_source.regional_cred_verification_url",
        allowed_schemes=("https",),
    )
    if not _AWS_STS_HOST_RE.match(verification_host):
        raise GCPCredentialError(
            "Disallowed credential_source.regional_cred_verification_url host"
        ) from None

    for key in _IMDS_URL_KEYS:
        if key in source and source[key] is not None:
            imds_host = _parse_checked_url(
                source[key],
                field_name=f"credential_source.{key}",
                allowed_schemes=("http", "https"),
            )
            if imds_host not in _IMDS_HOSTS:
                raise GCPCredentialError(f"Disallowed credential_source.{key} host") from None


def _build_aws_federation_credentials(info: dict[str, Any]) -> google.auth.credentials.Credentials:
    import google.auth.aws
    from google.auth.exceptions import GoogleAuthError

    _validate_aws_federation_info(info)
    try:
        return google.auth.aws.Credentials.from_info(
            info,
            scopes=[CLOUD_PLATFORM_SCOPE],
        )
    except (GoogleAuthError, ValueError, TypeError) as exc:
        raise GCPCredentialError(
            f"Invalid AWS federation credentials JSON ({type(exc).__name__})"
        ) from None


def _build_from_credentials_json(raw_json: str) -> google.auth.credentials.Credentials:
    if not raw_json or not raw_json.strip():
        raise GCPCredentialError("credentials_json must not be empty when auth='credentials_json'") from None

    try:
        info = json.loads(raw_json)
    except (json.JSONDecodeError, TypeError) as exc:
        raise GCPCredentialError(f"Invalid credentials JSON ({type(exc).__name__})") from None

    if not isinstance(info, dict):
        raise GCPCredentialError("Credentials JSON must be a JSON object") from None

    cred_type = info.get("type")
    if cred_type == "service_account":
        return _build_service_account_credentials(info)
    if cred_type == "external_account":
        return _build_aws_federation_credentials(info)

    raise GCPCredentialError(
        "Unsupported credential type; expected 'service_account' or 'external_account'"
    ) from None


def build_credentials(
    cfg: GcpConfig,
    *,
    endpoint_url: str = "",
) -> google.auth.credentials.Credentials:
    """Build Google Cloud credentials from GcpConfig with strict credential validation."""
    if cfg.auth == "anonymous":
        if not endpoint_url or not endpoint_url.strip():
            raise GCPCredentialError(
                "Anonymous credentials require an explicit endpoint_url override"
            ) from None
        validate_gcp_endpoint_url(endpoint_url, "anonymous")
        if cfg.impersonate_service_account:
            raise GCPCredentialError(
                "Anonymous credentials cannot be combined with service account impersonation"
            ) from None
        from google.auth.credentials import AnonymousCredentials

        return AnonymousCredentials()

    for candidate_url in (endpoint_url, cfg.storage_endpoint_url, cfg.bigquery_endpoint_url):
        if candidate_url and candidate_url.strip():
            validate_gcp_endpoint_url(candidate_url, cfg.auth)

    if cfg.auth == "adc":
        import google.auth
        from google.auth.exceptions import GoogleAuthError

        try:
            creds, _ = google.auth.default(scopes=[CLOUD_PLATFORM_SCOPE])
        except GoogleAuthError as exc:
            raise GCPCredentialError(
                f"Could not load Application Default Credentials ({type(exc).__name__})"
            ) from None
    elif cfg.auth == "credentials_json":
        creds = _build_from_credentials_json(cfg.credentials_json)
    else:
        raise GCPCredentialError(f"Unsupported GCP auth mode: {cfg.auth!r}") from None

    if cfg.impersonate_service_account:
        from google.auth import impersonated_credentials
        from google.auth.exceptions import GoogleAuthError

        try:
            creds = impersonated_credentials.Credentials(
                source_credentials=creds,
                target_principal=cfg.impersonate_service_account,
                target_scopes=[CLOUD_PLATFORM_SCOPE],
                lifetime=3600,
            )
        except (GoogleAuthError, ValueError, TypeError) as exc:
            raise GCPCredentialError(
                f"Could not configure service account impersonation ({type(exc).__name__})"
            ) from None

    return creds
