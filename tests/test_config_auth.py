"""Tests de configuración por usuario, perfiles y autenticación."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from gsc_cli import auth, config
from gsc_cli.errors import ToolError


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cfg_dir = tmp_path / "config"
    monkeypatch.setenv("GSC_CONFIG_DIR", str(cfg_dir))
    for var in (
        "GSC_PROFILE",
        "GSC_SERVICE_ACCOUNT",
        "GSC_CLIENT_SECRETS",
        "GSC_TOKEN_FILE",
        "GSC_DEFAULT_SITE",
        "GSC_EXPORT_DIR",
    ):
        monkeypatch.delenv(var, raising=False)
    auth.clear_service_cache()
    return cfg_dir


def _write_oauth_client(
    path: Path, client_id: str = "test-client-123.apps.googleusercontent.com"
) -> Path:
    payload = {
        "installed": {
            "client_id": client_id,
            "client_secret": "test-secret",
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _write_service_account(
    path: Path, email: str = "bot@ejemplo.iam.gserviceaccount.com"
) -> Path:
    payload = {
        "type": "service_account",
        "project_id": "ejemplo",
        "private_key_id": "abc",
        "private_key": "-----BEGIN PRIVATE KEY-----\nFAKE\n-----END PRIVATE KEY-----\n",
        "client_email": email,
        "client_id": "123456",
        "token_uri": "https://oauth2.googleapis.com/token",
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_profile_name_validation():
    assert config.validate_profile_name("cliente-1_ok.es") == "cliente-1_ok.es"
    for bad in ("", " ", "../escape", "a/b", "a\\b", "-empieza-guion", "con espacios"):
        with pytest.raises(ToolError):
            config.validate_profile_name(bad)


def test_atomic_write_text_replaces_cleanly(tmp_path: Path):
    target = tmp_path / "nested" / "token.json"
    config.atomic_write_text(target, '{"v": 1}\n')
    assert json.loads(target.read_text(encoding="utf-8")) == {"v": 1}
    config.atomic_write_text(target, '{"v": 2}\n')
    assert json.loads(target.read_text(encoding="utf-8")) == {"v": 2}
    # No deben quedar archivos temporales .tmp sueltos.
    assert list(target.parent.glob("*.tmp")) == []


def test_profile_resolution_and_default_site(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
):
    assert config.resolve_profile_name() == "default"
    config.set_default_profile("agencia")
    assert config.resolve_profile_name() == "agencia"

    monkeypatch.setenv("GSC_PROFILE", "desde-env")
    assert config.resolve_profile_name() == "desde-env"
    assert config.resolve_profile_name("desde-cli") == "desde-cli"

    config.set_profile_default_site("sc-domain:ejemplo.com", profile="agencia")
    assert config.get_default_site("agencia") == "sc-domain:ejemplo.com"

    monkeypatch.setenv("GSC_DEFAULT_SITE", "https://override.com/")
    assert config.get_default_site("agencia") == "https://override.com/"


def test_validate_oauth_and_sa_cross_rejection(tmp_path: Path):
    oauth_file = _write_oauth_client(tmp_path / "client_secret.json")
    sa_file = _write_service_account(tmp_path / "sa.json")

    auth.validate_oauth_client_file(oauth_file)
    auth.validate_service_account_file(sa_file)

    with pytest.raises(ToolError, match="Service Account"):
        auth.validate_oauth_client_file(sa_file)

    with pytest.raises(ToolError, match="client_secret.json"):
        auth.validate_service_account_file(oauth_file)


def test_unauthenticated_load_credentials_and_doctor(isolated_env: Path):
    with pytest.raises(ToolError, match="gsc auth login"):
        auth.load_credentials()

    doc = auth.auth_doctor()
    assert doc["ready"] is False
    assert doc["credentials_ok"] is False
    assert "next_action" in doc


def test_login_oauth_doctor_and_logout_revoke(isolated_env: Path, tmp_path: Path):
    src_client = _write_oauth_client(tmp_path / "descargado_client_secret.json")

    fake_creds = MagicMock()
    fake_creds.scopes = [auth.READONLY_SCOPE]
    fake_creds.to_json.return_value = json.dumps(
        {
            "token": "ya29.fake",
            "refresh_token": "1//fake-refresh",
            "client_id": "test-client-123.apps.googleusercontent.com",
            "client_secret": "test-secret",
            "token_uri": "https://oauth2.googleapis.com/token",
            "scopes": [auth.READONLY_SCOPE],
            "expiry": "2099-01-01T00:00:00Z",
        }
    )

    fake_flow = MagicMock()
    fake_flow.run_local_server.return_value = fake_creds

    with (
        patch(
            "google_auth_oauthlib.flow.InstalledAppFlow.from_client_secrets_file",
            return_value=fake_flow,
        ),
        patch.object(
            auth,
            "_verify_access",
            return_value={"accessible_sites_count": 2, "sample_sites": ["sc-domain:ejemplo.com"]},
        ),
    ):
        res = auth.login_oauth(
            client_secrets=str(src_client),
            default_site="sc-domain:ejemplo.com",
        )

    assert res["status"] == "authenticated"
    assert res["profile"] == "default"
    assert res["accessible_sites_count"] == 2

    paths = config.get_profile_paths("default")
    assert paths.client_secret_file.is_file()
    assert paths.token_file.is_file()

    # Un segundo perfil puede reutilizar el client_secret del perfil default.
    resolved_client, origin = auth.resolve_client_secret_path("cliente-2")
    assert resolved_client == paths.client_secret_file
    assert origin == "profile:default"

    status = auth.auth_status("default")
    assert status["authenticated"] is True
    assert status["auth_method"] == "oauth"
    assert status["default_site"] == "sc-domain:ejemplo.com"

    with patch.object(
        auth,
        "_verify_access",
        return_value={"accessible_sites_count": 2, "sample_sites": ["sc-domain:ejemplo.com"]},
    ):
        doc = auth.auth_doctor("default")
    assert doc["ready"] is True
    assert doc["api_connectivity_ok"] is True
    assert doc["accessible_sites_count"] == 2

    # Logout con --revoke llama a _revoke_token_remote y elimina el token.
    with patch.object(
        auth, "_revoke_token_remote", return_value={"revoked": True, "http_status": 200}
    ) as mock_revoke:
        out = auth.logout(profile="default", revoke=True)
    mock_revoke.assert_called_once_with("1//fake-refresh")
    assert out["status"] == "logged_out"
    assert out["revocation"]["revoked"] is True
    assert not paths.token_file.is_file()
    assert paths.client_secret_file.is_file()

    status_after = auth.auth_status("default")
    assert status_after["authenticated"] is False


def test_configure_service_account_and_profiles(isolated_env: Path, tmp_path: Path):
    sa_file = _write_service_account(tmp_path / "sa.json")
    with (
        patch(
            "google.oauth2.service_account.Credentials.from_service_account_file",
            return_value=MagicMock(),
        ),
        patch.object(
            auth,
            "_verify_access",
            return_value={"accessible_sites_count": 1, "sample_sites": ["https://ejemplo.com/"]},
        ),
    ):
        res = auth.configure_service_account(
            key_file=str(sa_file),
            profile="ci",
            copy_key=True,
            default_site="https://ejemplo.com/",
        )

    assert res["status"] == "configured"
    assert res["auth_method"] == "service_account"
    assert res["copied_into_profile"] is True
    assert config.get_profile_paths("ci").copied_service_account_file.is_file()

    profiles = auth.list_profiles()
    by_name = {p["profile"]: p for p in profiles["profiles"]}
    assert "ci" in by_name
    assert by_name["ci"]["authenticated"] is True
    assert by_name["ci"]["auth_method"] == "service_account"
