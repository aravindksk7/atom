"""Cross-field rules for file server profiles. Pure: takes the merged profile
(the stored row overlaid with the request body) as a dict and returns a list
of messages, because an update may send only some fields."""
from __future__ import annotations

import os
import re
from typing import Any
from urllib.parse import urlsplit

_HTTP_TOKEN_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
# Headers the HTTP client must own; letting a profile set them would corrupt
# the request framing or the session cookie.
_FORBIDDEN_HEADERS = frozenset({"cookie", "host", "content-length", "transfer-encoding"})
_API_KEY_SCOPE_ERROR = "api_key and api_key_header are only valid for a crushftp profile using https"


def insecure_http_allowed() -> bool:
    """Plain http:// CrushFTP URLs are refused unless this is set -- it exists
    for a local Docker container, never for a real server."""
    return os.environ.get("CRUSHFTP_ALLOW_INSECURE_HTTP") == "1"


def _gcs_profile_errors(data: dict[str, Any]) -> list[str]:
    from etl_framework.exceptions import GCPCredentialError
    from etl_framework.gcp.credentials import validate_gcp_endpoint_url

    errors: list[str] = []
    auth_method = data.get("auth_method") or "gcp_adc"
    if auth_method not in ("gcp_adc", "gcp_json", "anonymous"):
        errors.append("gcs profile auth_method must be 'gcp_adc', 'gcp_json', or 'anonymous'")
    endpoint_url = (data.get("endpoint_url") or "").strip()
    if endpoint_url:
        parts = urlsplit(endpoint_url)
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
        ):
            errors.append("gcs endpoint_url must be an http:// or https:// URL without embedded credentials")
        elif auth_method in ("gcp_adc", "gcp_json", "anonymous"):
            try:
                validate_gcp_endpoint_url(endpoint_url, auth_method)
            except GCPCredentialError as exc:
                errors.append(f"gcs endpoint_url rejected: {exc}")
    if auth_method == "anonymous":
        if not endpoint_url:
            errors.append("gcs anonymous auth requires endpoint_url")
        if (data.get("gcp_impersonate_service_account") or "").strip():
            errors.append("gcs anonymous auth cannot be combined with service account impersonation")
    elif auth_method == "gcp_json":
        if not (data.get("gcp_credentials_json") or "").strip():
            errors.append("gcs gcp_json auth requires gcp_credentials_json")
    return errors


def file_server_profile_errors(data: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    kind = data.get("kind")
    if kind != "crushftp":
        if data.get("api_key") or data.get("api_key_header"):
            errors.append(_API_KEY_SCOPE_ERROR)
        if kind == "gcs":
            errors.extend(_gcs_profile_errors(data))
        return errors

    protocol = data.get("protocol")
    auth_method = data.get("auth_method")
    if protocol not in ("https", "sftp"):
        return ["crushftp profile requires protocol 'https' or 'sftp'"]

    if protocol == "sftp":
        if not data.get("host"):
            errors.append("crushftp sftp profile requires host")
        if auth_method not in ("password", "private_key"):
            errors.append("crushftp sftp profile auth_method must be 'password' or 'private_key'")
        if data.get("api_key") or data.get("api_key_header"):
            errors.append(_API_KEY_SCOPE_ERROR)
        return errors

    url = data.get("endpoint_url") or ""
    parts = urlsplit(url)
    if not url:
        errors.append("crushftp https profile requires endpoint_url")
    elif (
        not parts.hostname
        or parts.scheme not in ("https", "http")
        or (parts.scheme == "http" and not insecure_http_allowed())
    ):
        errors.append("crushftp endpoint_url must start with https://")
    if auth_method == "password":
        if not data.get("username"):
            errors.append("crushftp password auth requires username")
        if not data.get("password"):
            errors.append("crushftp password auth requires password")
    elif auth_method == "api_key":
        header = data.get("api_key_header") or ""
        if not _HTTP_TOKEN_RE.match(header) or header.lower() in _FORBIDDEN_HEADERS:
            errors.append("crushftp api_key_header must be a valid HTTP header name")
        if not data.get("api_key"):
            errors.append("crushftp api_key auth requires api_key")
    else:
        errors.append("crushftp https profile auth_method must be 'password' or 'api_key'")
    return errors
