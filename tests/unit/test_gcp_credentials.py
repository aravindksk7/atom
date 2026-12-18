from __future__ import annotations

import copy
import json
import sys
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from etl_framework.config.models import EnvironmentConfig, SECRET_FIELDS
from etl_framework.exceptions import ETLFrameworkError, GCPCredentialError, GCPError
from etl_framework.gcp.config import GcpConfig, gcp_config_from_env
from etl_framework.gcp.credentials import CLOUD_PLATFORM_SCOPE, build_credentials


@pytest.fixture(scope="module")
def rsa_private_key_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")


@pytest.fixture()
def service_account_info(rsa_private_key_pem: str) -> dict[str, Any]:
    return {
        "type": "service_account",
        "project_id": "demo-project",
        "private_key_id": "key-id-1",
        "private_key": rsa_private_key_pem,
        "client_email": "atom-sa@demo-project.iam.gserviceaccount.com",
        "client_id": "1234567890",
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
    }


@pytest.fixture()
def aws_federation_info() -> dict[str, Any]:
    return {
        "type": "external_account",
        "audience": "//iam.googleapis.com/projects/123456/locations/global/workloadIdentityPools/aws-pool/providers/aws-prov",
        "subject_token_type": "urn:ietf:params:aws:token-type:aws4_request",
        "token_url": "https://sts.googleapis.com/v1/token",
        "service_account_impersonation_url": (
            "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/"
            "atom-sa@demo-project.iam.gserviceaccount.com:generateAccessToken"
        ),
        "credential_source": {
            "environment_id": "aws1",
            "regional_cred_verification_url": (
                "https://sts.{region}.amazonaws.com?Action=GetCallerIdentity&Version=2011-06-15"
            ),
            "region_url": "http://169.254.169.254/latest/meta-data/placement/availability-zone",
            "url": "http://169.254.169.254/latest/meta-data/iam/security-credentials",
            "imdsv2_session_token_url": "http://169.254.169.254/latest/api/token",
        },
    }


def _set_nested(data: dict[str, Any], path: str, value: Any) -> dict[str, Any]:
    copy_data = copy.deepcopy(data)
    parts = path.split(".")
    target = copy_data
    for part in parts[:-1]:
        target = target[part]
    target[parts[-1]] = value
    return copy_data


def test_exception_hierarchy():
    assert issubclass(GCPError, ETLFrameworkError)
    assert issubclass(GCPCredentialError, GCPError)


def test_gcp_config_from_env_and_secret_repr():
    secret = '{"type":"service_account","private_key":"SECRET_PRIVATE_KEY"}'
    env = EnvironmentConfig(
        name="gcp-prod",
        db_host="localhost",
        db_password="dbp",
        gcp_auth="credentials_json",
        gcp_project="my-proj",
        gcp_location="europe-west1",
        gcp_credentials_json=secret,
        gcp_impersonate_service_account="imp@my-proj.iam.gserviceaccount.com",
        gcp_storage_endpoint_url="http://localhost:14443",
        gcp_bigquery_endpoint_url="http://localhost:19050",
        gcp_max_bytes_billed=123456789,
    )
    cfg = gcp_config_from_env(env)
    assert isinstance(cfg, GcpConfig)
    assert cfg.auth == "credentials_json"
    assert cfg.project == "my-proj"
    assert cfg.location == "europe-west1"
    assert cfg.credentials_json == secret
    assert cfg.impersonate_service_account == "imp@my-proj.iam.gserviceaccount.com"
    assert cfg.storage_endpoint_url == "http://localhost:14443"
    assert cfg.bigquery_endpoint_url == "http://localhost:19050"
    assert cfg.max_bytes_billed == 123456789
    assert "SECRET_PRIVATE_KEY" not in repr(cfg)
    assert "gcp_credentials_json" in SECRET_FIELDS


def test_service_account_json_builds_scoped_credentials(service_account_info: dict[str, Any]):
    from google.oauth2 import service_account

    cfg = GcpConfig(auth="credentials_json", credentials_json=json.dumps(service_account_info))
    creds = build_credentials(cfg)
    assert isinstance(creds, service_account.Credentials)
    assert creds.scopes == [CLOUD_PLATFORM_SCOPE]
    assert creds.service_account_email == "atom-sa@demo-project.iam.gserviceaccount.com"


def test_aws_federation_json_builds_aws_credentials(aws_federation_info: dict[str, Any]):
    import google.auth.aws

    cfg = GcpConfig(auth="credentials_json", credentials_json=json.dumps(aws_federation_info))
    creds = build_credentials(cfg)
    assert isinstance(creds, google.auth.aws.Credentials)
    assert creds.scopes == [CLOUD_PLATFORM_SCOPE]


def test_aws_federation_allows_ipv6_imds_and_concrete_region(aws_federation_info: dict[str, Any]):
    import google.auth.aws

    info = copy.deepcopy(aws_federation_info)
    info["credential_source"]["regional_cred_verification_url"] = (
        "https://sts.us-east-1.amazonaws.com?Action=GetCallerIdentity&Version=2011-06-15"
    )
    info["credential_source"]["url"] = "http://[fd00:ec2::254]/latest/meta-data/iam/security-credentials"
    info["credential_source"]["region_url"] = "http://[fd00:ec2::254]/latest/meta-data/placement/availability-zone"
    info["credential_source"]["imdsv2_session_token_url"] = "http://[fd00:ec2::254]/latest/api/token"

    creds = build_credentials(GcpConfig(auth="credentials_json", credentials_json=json.dumps(info)))
    assert isinstance(creds, google.auth.aws.Credentials)


def test_adc_uses_google_auth_default(monkeypatch: pytest.MonkeyPatch):
    import google.auth
    from google.auth.credentials import AnonymousCredentials

    sentinel = AnonymousCredentials()
    seen: dict[str, Any] = {}

    def fake_default(*, scopes=None, **kwargs):
        seen["scopes"] = scopes
        return sentinel, "detected-project"

    monkeypatch.setattr(google.auth, "default", fake_default)
    creds = build_credentials(GcpConfig(auth="adc"))
    assert creds is sentinel
    assert seen["scopes"] == [CLOUD_PLATFORM_SCOPE]


def test_impersonation_wraps_source(monkeypatch: pytest.MonkeyPatch):
    import google.auth
    from google.auth import impersonated_credentials
    from google.auth.credentials import AnonymousCredentials

    source = AnonymousCredentials()
    monkeypatch.setattr(google.auth, "default", lambda **kwargs: (source, "proj"))

    captured: dict[str, Any] = {}

    class FakeImpersonated:
        def __init__(self, *, source_credentials, target_principal, target_scopes, lifetime=3600, **kwargs):
            captured["source_credentials"] = source_credentials
            captured["target_principal"] = target_principal
            captured["target_scopes"] = target_scopes
            captured["lifetime"] = lifetime

    monkeypatch.setattr(impersonated_credentials, "Credentials", FakeImpersonated)

    creds = build_credentials(
        GcpConfig(auth="adc", impersonate_service_account="target@proj.iam.gserviceaccount.com")
    )
    assert isinstance(creds, FakeImpersonated)
    assert captured["source_credentials"] is source
    assert captured["target_principal"] == "target@proj.iam.gserviceaccount.com"
    assert captured["target_scopes"] == [CLOUD_PLATFORM_SCOPE]
    assert captured["lifetime"] == 3600


def test_anonymous_requires_endpoint():
    with pytest.raises(GCPCredentialError, match="endpoint"):
        build_credentials(GcpConfig(auth="anonymous"))


def test_anonymous_with_endpoint_returns_anonymous_credentials():
    from google.auth.credentials import AnonymousCredentials

    creds = build_credentials(GcpConfig(auth="anonymous"), endpoint_url="http://localhost:14443")
    assert isinstance(creds, AnonymousCredentials)


@pytest.mark.parametrize(
    "change",
    [
        {"type": "authorized_user"},
        {"type": "external_account_authorized_user"},
        {"token_uri": "https://evil.example/token"},
        {"token_uri": "http://oauth2.googleapis.com/token"},
        {"universe_domain": "evil.example"},
    ],
)
def test_unsafe_service_account_json_is_rejected(
    service_account_info: dict[str, Any], change: dict[str, Any]
):
    bad = {**service_account_info, **change}
    with pytest.raises(GCPCredentialError):
        build_credentials(GcpConfig(auth="credentials_json", credentials_json=json.dumps(bad)))


@pytest.mark.parametrize(
    "path,value",
    [
        ("token_url", "https://evil.example/v1/token"),
        ("token_url", "http://sts.googleapis.com/v1/token"),
        ("service_account_impersonation_url", "https://evil.example/x"),
        ("credential_source.environment_id", "azure"),
        ("credential_source.executable", {"command": "calc"}),
        ("credential_source.file", "/etc/passwd"),
        ("credential_source.url", "http://10.0.0.5/creds"),
        ("credential_source.region_url", "http://10.0.0.5/region"),
        ("credential_source.imdsv2_session_token_url", "http://10.0.0.5/token"),
        ("credential_source.regional_cred_verification_url", "https://evil.example"),
        ("credential_source.regional_cred_verification_url", "https://sts.evil.example.amazonaws.com"),
        ("credential_source.regional_cred_verification_url", "http://sts.us-east-1.amazonaws.com"),
    ],
)
def test_unsafe_federation_json_is_rejected(
    aws_federation_info: dict[str, Any], path: str, value: Any
):
    bad = _set_nested(aws_federation_info, path, value)
    with pytest.raises(GCPCredentialError):
        build_credentials(GcpConfig(auth="credentials_json", credentials_json=json.dumps(bad)))


def test_errors_never_contain_the_credential():
    with pytest.raises(GCPCredentialError) as exc:
        build_credentials(GcpConfig(auth="credentials_json", credentials_json="{SECRETMARK"))
    assert "SECRETMARK" not in str(exc.value)
    assert exc.value.__cause__ is None


def test_empty_credentials_json_is_rejected():
    with pytest.raises(GCPCredentialError):
        build_credentials(GcpConfig(auth="credentials_json", credentials_json="   "))


def test_gcp_modules_do_not_import_google_at_import_time():
    code = (
        "import sys; "
        "import etl_framework.gcp; "
        "import etl_framework.gcp.config; "
        "import etl_framework.gcp.credentials; "
        "assert not any(k == 'google' or k.startswith('google.') for k in sys.modules)"
    )
    import subprocess

    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr
