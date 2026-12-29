"""Autenticación multiusuario para Google Search Console (solo lectura).

Usa imports perezosos para las librerías pesadas de Google (googleapiclient,
google_auth_oauthlib, httplib2) de modo que comandos locales como `auth status`,
`auth profiles` o `gsc --help` arranquen de forma casi instantánea.

Soporta:
1. OAuth 2.0 interactivo con el propio client_secret.json del usuario (BYOC):
   `gsc auth login --client-secrets /ruta/a/client_secret.json`
2. Service Account (ideal para CI/CD o automatizaciones sin navegador):
   `gsc auth service-account --key-file /ruta/a/service-account.json`
   o mediante la variable de entorno `GSC_SERVICE_ACCOUNT`.

Alcance estricto de solo lectura:
    https://www.googleapis.com/auth/webmasters.readonly
"""

from __future__ import annotations

import json
import logging
import os
import platform
import shutil
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib import error as urllib_error
from urllib import parse as urllib_parse
from urllib import request as urllib_request

from gsc_cli import __version__
from gsc_cli.config import (
    DEFAULT_PROFILE_NAME,
    atomic_write_text,
    ensure_profile_dir,
    get_config_dir,
    get_default_site,
    get_profile_paths,
    list_profile_names,
    load_profile_meta,
    resolve_profile_name,
    save_profile_meta,
    secure_chmod,
)
from gsc_cli.errors import ToolError

logger = logging.getLogger("gsc_cli")

READONLY_SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"

_service_cache: Dict[str, Dict[str, Any]] = {}
_service_lock = threading.Lock()


def clear_service_cache(profile: Optional[str] = None) -> None:
    """Limpia la caché de clientes autenticados (de un perfil o de todos)."""
    with _service_lock:
        if profile is None:
            _service_cache.clear()
        else:
            _service_cache.pop(resolve_profile_name(profile), None)


def _read_json_file(path: Path, label: str) -> Dict[str, Any]:
    if not path.is_file():
        raise ToolError(f"No existe el archivo de {label}: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ToolError(f"No se pudo leer {label} ({path}) como JSON válido: {exc}") from exc
    if not isinstance(data, dict):
        raise ToolError(f"El archivo de {label} ({path}) debe contener un objeto JSON.")
    return data


def validate_oauth_client_file(path: Path) -> Dict[str, Any]:
    """Valida que el archivo sea un client_secret.json de OAuth (Desktop o Web)."""
    data = _read_json_file(path, "credenciales OAuth")
    if data.get("type") == "service_account":
        raise ToolError(
            f"El archivo {path} es una clave de Service Account, no un cliente OAuth. "
            "Usa 'gsc auth service-account --key-file <ruta>' en su lugar."
        )
    client = data.get("installed") or data.get("web")
    if not isinstance(client, dict) or not client.get("client_id"):
        raise ToolError(
            f"El archivo {path} no parece un client_secret.json válido de Google Cloud "
            "(falta la sección 'installed' o 'web' con 'client_id')."
        )
    return data


def validate_service_account_file(path: Path) -> Dict[str, Any]:
    """Valida que el archivo sea un JSON de Service Account de Google Cloud."""
    data = _read_json_file(path, "service account")
    if "installed" in data or "web" in data:
        raise ToolError(
            f"El archivo {path} parece un client_secret.json de OAuth, no una Service Account. "
            "Usa 'gsc auth login --client-secrets <ruta>' en su lugar."
        )
    if (
        data.get("type") != "service_account"
        or not data.get("client_email")
        or not data.get("private_key")
    ):
        raise ToolError(
            f"El archivo {path} no es un JSON válido de Service Account "
            "(se requieren 'type=service_account', 'client_email' y 'private_key')."
        )
    return data


def resolve_client_secret_path(
    profile: Optional[str] = None,
    provided: Optional[str] = None,
) -> Tuple[Optional[Path], str]:
    """Localiza el client_secret.json y devuelve (ruta, origen)."""
    if provided and str(provided).strip():
        path = Path(str(provided).strip()).expanduser()
        validate_oauth_client_file(path)
        return path, "cli_arg"

    env_path = (os.environ.get("GSC_CLIENT_SECRETS") or "").strip()
    if env_path:
        path = Path(env_path).expanduser()
        validate_oauth_client_file(path)
        return path, "env:GSC_CLIENT_SECRETS"

    paths = get_profile_paths(profile)
    if paths.client_secret_file.is_file():
        return paths.client_secret_file, f"profile:{paths.name}"

    if paths.name != DEFAULT_PROFILE_NAME:
        default_paths = get_profile_paths(DEFAULT_PROFILE_NAME)
        if default_paths.client_secret_file.is_file():
            return default_paths.client_secret_file, f"profile:{DEFAULT_PROFILE_NAME}"

    return None, "none"


def resolve_token_path(profile: Optional[str] = None) -> Tuple[Path, str]:
    """Devuelve (ruta_token, origen)."""
    env_token = (os.environ.get("GSC_TOKEN_FILE") or "").strip()
    if env_token:
        return Path(env_token).expanduser(), "env:GSC_TOKEN_FILE"
    paths = get_profile_paths(profile)
    return paths.token_file, f"profile:{paths.name}"


def resolve_service_account_path(profile: Optional[str] = None) -> Tuple[Optional[Path], str]:
    """Devuelve (ruta_service_account, origen) si está configurada."""
    env_sa = (os.environ.get("GSC_SERVICE_ACCOUNT") or "").strip()
    if env_sa:
        path = Path(env_sa).expanduser()
        validate_service_account_file(path)
        return path, "env:GSC_SERVICE_ACCOUNT"

    paths = get_profile_paths(profile)
    meta = load_profile_meta(paths.name)
    sa_path_str = str(meta.get("service_account_file") or "").strip()
    if sa_path_str:
        path = Path(sa_path_str).expanduser()
        if not path.is_file():
            raise ToolError(
                f"La Service Account configurada en el perfil '{paths.name}' no existe: {path}. "
                "Vuelve a configurarla con 'gsc auth service-account --key-file <ruta>'."
            )
        return path, f"profile:{paths.name}"

    return None, "none"


def _missing_client_secret_error(profile_name: str) -> ToolError:
    profile_flag = f" --profile {profile_name}" if profile_name != DEFAULT_PROFILE_NAME else ""
    return ToolError(
        "No se encontró un archivo client_secret.json para iniciar sesión con OAuth.\n"
        "Pasos rápidos (2 minutos, gratis):\n"
        "  1. Entra en https://console.cloud.google.com/ y crea o selecciona un proyecto.\n"
        "  2. Activa la 'Google Search Console API'.\n"
        "  3. En 'APIs y servicios > Credenciales', crea un 'ID de cliente de OAuth' de tipo 'Aplicación de escritorio' y descarga el JSON.\n"
        f"  4. Ejecuta en tu terminal: gsc auth login{profile_flag} --client-secrets /ruta/a/client_secret.json\n"
        "Alternativa sin navegador (Service Account):\n"
        f"  gsc auth service-account{profile_flag} --key-file /ruta/a/service-account.json"
    )


def _missing_session_error(profile_name: str) -> ToolError:
    profile_flag = f" --profile {profile_name}" if profile_name != DEFAULT_PROFILE_NAME else ""
    client_path, _ = resolve_client_secret_path(profile_name)
    if client_path is not None:
        return ToolError(
            f"No hay sesión activa para el perfil '{profile_name}'. "
            f"Pide al usuario que ejecute en su terminal: gsc auth login{profile_flag}"
        )
    return ToolError(
        f"No hay sesión configurada para el perfil '{profile_name}'. "
        f"Pide al usuario que inicie sesión en su terminal con: "
        f"gsc auth login{profile_flag} --client-secrets /ruta/a/client_secret.json "
        f"(o configure una Service Account con: gsc auth service-account{profile_flag} --key-file /ruta/a/key.json)."
    )


def _save_token(token_path: Path, creds: Any) -> None:
    atomic_write_text(token_path, creds.to_json(), private=True)


def build_service_from_credentials(creds: Any):
    """Construye una instancia fresca (no compartida entre hilos) del cliente Search Console."""
    import google_auth_httplib2
    import httplib2
    from googleapiclient.discovery import build

    timeout = int(os.environ.get("GSC_TIMEOUT", "60"))
    http = google_auth_httplib2.AuthorizedHttp(creds, http=httplib2.Http(timeout=timeout))
    return build("searchconsole", "v1", http=http, cache_discovery=False)


def _verify_access(creds: Any) -> Dict[str, Any]:
    service = build_service_from_credentials(creds)
    response = service.sites().list().execute()
    entries = response.get("siteEntry", [])
    sites = sorted(
        entry.get("siteUrl", "")
        for entry in entries
        if isinstance(entry, dict) and entry.get("siteUrl")
    )
    return {
        "accessible_sites_count": len(sites),
        "sample_sites": sites[:10],
    }


def _revoke_token_remote(token_value: str) -> Dict[str, Any]:
    """Revoca un token OAuth en el endpoint oficial de Google (best-effort)."""
    data = urllib_parse.urlencode({"token": token_value}).encode("utf-8")
    req = urllib_request.Request(
        GOOGLE_REVOKE_URL,
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib_request.urlopen(req, timeout=15) as resp:
            return {"revoked": resp.status == 200, "http_status": resp.status}
    except urllib_error.HTTPError as exc:
        return {"revoked": False, "http_status": exc.code, "error": str(exc)}
    except Exception as exc:
        return {"revoked": False, "error": str(exc)}


def login_oauth(
    *,
    profile: Optional[str] = None,
    client_secrets: Optional[str] = None,
    port: int = 0,
    no_browser: bool = False,
    default_site: Optional[str] = None,
    verify: bool = True,
) -> Dict[str, Any]:
    """Ejecuta el flujo OAuth interactivo de solo lectura y guarda el token del perfil."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    paths = get_profile_paths(profile)
    ensure_profile_dir(paths)

    source_client, origin = resolve_client_secret_path(paths.name, provided=client_secrets)
    if source_client is None:
        raise _missing_client_secret_error(paths.name)

    validate_oauth_client_file(source_client)

    effective_client = source_client
    if client_secrets:
        if source_client.resolve() != paths.client_secret_file.resolve():
            shutil.copyfile(source_client, paths.client_secret_file)
            secure_chmod(paths.client_secret_file, is_dir=False)
        effective_client = paths.client_secret_file
        origin = f"profile:{paths.name}"

    token_path, _ = resolve_token_path(paths.name)

    try:
        flow = InstalledAppFlow.from_client_secrets_file(
            str(effective_client), [READONLY_SCOPE]
        )
        creds = flow.run_local_server(
            port=int(port),
            open_browser=not no_browser,
            authorization_prompt_message=(
                "Abre esta URL en tu navegador para autorizar el acceso de SOLO LECTURA "
                "a Google Search Console:\n{url}"
            ),
            success_message=(
                "Autorización completada correctamente. Ya puedes cerrar esta pestaña "
                "y volver a la terminal."
            ),
        )
    except Exception as exc:
        raise ToolError(f"Error durante la autorización OAuth: {exc}") from exc

    _save_token(token_path, creds)

    # Limpia posible caché de sitios de una cuenta anterior en el mismo perfil.
    paths.sites_cache_file.unlink(missing_ok=True)

    meta = load_profile_meta(paths.name)
    meta["auth_method"] = "oauth"
    meta.pop("service_account_file", None)
    meta["updated_at"] = datetime.now(timezone.utc).isoformat()
    if default_site and default_site.strip():
        meta["default_site"] = default_site.strip()
    save_profile_meta(meta, paths.name)

    clear_service_cache(paths.name)

    result: Dict[str, Any] = {
        "status": "authenticated",
        "auth_method": "oauth",
        "profile": paths.name,
        "client_secret_file": str(effective_client),
        "client_secret_source": origin,
        "token_file": str(token_path),
        "scopes": list(creds.scopes or [READONLY_SCOPE]),
        "default_site": meta.get("default_site"),
    }

    if verify:
        try:
            result.update(_verify_access(creds))
        except Exception as exc:
            result["verification_warning"] = (
                f"Token guardado, pero no se pudo verificar sites.list: {exc}"
            )

    return result


def configure_service_account(
    *,
    key_file: str,
    profile: Optional[str] = None,
    copy_key: bool = False,
    default_site: Optional[str] = None,
    verify: bool = True,
) -> Dict[str, Any]:
    """Configura una cuenta de servicio (Service Account) para un perfil."""
    from google.oauth2.service_account import Credentials as ServiceAccountCredentials

    source = Path(str(key_file).strip()).expanduser()
    info = validate_service_account_file(source)

    paths = get_profile_paths(profile)
    ensure_profile_dir(paths)

    if copy_key:
        if source.resolve() != paths.copied_service_account_file.resolve():
            shutil.copyfile(source, paths.copied_service_account_file)
            secure_chmod(paths.copied_service_account_file, is_dir=False)
        stored_path = paths.copied_service_account_file.resolve()
    else:
        stored_path = source.resolve()

    creds = ServiceAccountCredentials.from_service_account_file(
        str(stored_path), scopes=[READONLY_SCOPE]
    )

    paths.sites_cache_file.unlink(missing_ok=True)

    meta = load_profile_meta(paths.name)
    meta["auth_method"] = "service_account"
    meta["service_account_file"] = str(stored_path)
    meta["client_email"] = info.get("client_email", "")
    meta["updated_at"] = datetime.now(timezone.utc).isoformat()
    if default_site and default_site.strip():
        meta["default_site"] = default_site.strip()
    save_profile_meta(meta, paths.name)

    clear_service_cache(paths.name)

    result: Dict[str, Any] = {
        "status": "configured",
        "auth_method": "service_account",
        "profile": paths.name,
        "client_email": info.get("client_email", ""),
        "service_account_file": str(stored_path),
        "copied_into_profile": bool(copy_key),
        "scopes": [READONLY_SCOPE],
        "default_site": meta.get("default_site"),
    }

    if verify:
        try:
            result.update(_verify_access(creds))
        except Exception as exc:
            result["verification_warning"] = (
                f"Service Account guardada, pero no se pudo verificar sites.list: {exc}"
            )

    return result


def logout(
    *,
    profile: Optional[str] = None,
    remove_client_secret: bool = False,
    revoke: bool = False,
) -> Dict[str, Any]:
    """Elimina las credenciales activas guardadas para un perfil (y opcionalmente revoca el token)."""
    paths = get_profile_paths(profile)
    removed: List[str] = []
    revocation: Optional[Dict[str, Any]] = None

    token_path, token_origin = resolve_token_path(paths.name)
    if revoke and token_path.is_file():
        try:
            token_data = json.loads(token_path.read_text(encoding="utf-8"))
            token_val = token_data.get("refresh_token") or token_data.get("token")
            if token_val:
                revocation = _revoke_token_remote(str(token_val))
            else:
                revocation = {"revoked": False, "error": "No había token revocable en token.json."}
        except Exception as exc:
            revocation = {"revoked": False, "error": str(exc)}

    if token_origin.startswith("profile:") and token_path.is_file():
        token_path.unlink()
        removed.append(str(token_path))

    if paths.sites_cache_file.is_file():
        paths.sites_cache_file.unlink()
        removed.append(str(paths.sites_cache_file))

    if paths.copied_service_account_file.is_file():
        paths.copied_service_account_file.unlink()
        removed.append(str(paths.copied_service_account_file))

    if remove_client_secret and paths.client_secret_file.is_file():
        paths.client_secret_file.unlink()
        removed.append(str(paths.client_secret_file))

    meta = load_profile_meta(paths.name)
    if meta:
        meta.pop("auth_method", None)
        meta.pop("service_account_file", None)
        meta.pop("client_email", None)
        save_profile_meta(meta, paths.name)

    clear_service_cache(paths.name)

    result: Dict[str, Any] = {
        "status": "logged_out",
        "profile": paths.name,
        "removed_files": removed,
    }
    if revoke:
        result["revocation"] = revocation
    return result


def _inspect_oauth_token(token_path: Path) -> Dict[str, Any]:
    """Inspecciona token.json sin importar googleapiclient ni abrir conexiones."""
    if not token_path.is_file():
        return {"exists": False}
    try:
        info = json.loads(token_path.read_text(encoding="utf-8"))
        if not isinstance(info, dict):
            return {"exists": True, "valid_json": False}
        scopes = info.get("scopes") or [READONLY_SCOPE]
        if isinstance(scopes, str):
            scopes = scopes.split()
        expiry_str = info.get("expiry")
        expired: Optional[bool] = None
        if isinstance(expiry_str, str) and expiry_str:
            try:
                norm = expiry_str.replace("Z", "+00:00")
                dt = datetime.fromisoformat(norm)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                expired = dt <= datetime.now(timezone.utc)
            except ValueError:
                expired = None
        has_token = bool(info.get("token"))
        has_refresh = bool(info.get("refresh_token"))
        valid = has_token and (expired is False)
        return {
            "exists": True,
            "valid_json": True,
            "valid": valid,
            "expired": expired,
            "has_refresh_token": has_refresh,
            "scopes": list(scopes),
            "expiry": expiry_str,
        }
    except Exception as exc:
        return {"exists": True, "valid_json": False, "error": str(exc)}


def auth_status(profile: Optional[str] = None) -> Dict[str, Any]:
    """Devuelve el estado de autenticación local de un perfil (sin llamadas de red)."""
    active_profile = resolve_profile_name(profile)
    default_profile = resolve_profile_name(None)
    paths = get_profile_paths(active_profile)
    meta = load_profile_meta(active_profile)

    sa_path: Optional[Path] = None
    sa_origin = "none"
    sa_error: Optional[str] = None
    try:
        sa_path, sa_origin = resolve_service_account_path(active_profile)
    except ToolError as exc:
        sa_error = str(exc)

    client_path: Optional[Path] = None
    client_origin = "none"
    client_error: Optional[str] = None
    try:
        client_path, client_origin = resolve_client_secret_path(active_profile)
    except ToolError as exc:
        client_error = str(exc)

    token_path, token_origin = resolve_token_path(active_profile)
    token_info = _inspect_oauth_token(token_path)

    if sa_path is not None:
        method = "service_account"
        authenticated = True
    elif token_info.get("exists") and (
        token_info.get("valid") or token_info.get("has_refresh_token")
    ):
        method = "oauth"
        authenticated = True
    else:
        method = "none"
        authenticated = False

    env_overrides = {
        var: os.environ[var]
        for var in (
            "GSC_CONFIG_DIR",
            "GSC_PROFILE",
            "GSC_SERVICE_ACCOUNT",
            "GSC_CLIENT_SECRETS",
            "GSC_TOKEN_FILE",
            "GSC_DEFAULT_SITE",
            "GSC_EXPORT_DIR",
            "GSC_TIMEOUT",
        )
        if os.environ.get(var)
    }

    result: Dict[str, Any] = {
        "profile": active_profile,
        "default_profile": default_profile,
        "authenticated": authenticated,
        "auth_method": method,
        "config_dir": str(get_config_dir()),
        "profile_dir": str(paths.root),
        "default_site": get_default_site(active_profile) or None,
        "oauth": {
            "client_secret_file": str(client_path) if client_path else None,
            "client_secret_source": client_origin,
            "token_file": str(token_path),
            "token_source": token_origin,
            "token": token_info,
        },
        "service_account": {
            "file": str(sa_path) if sa_path else None,
            "source": sa_origin,
            "client_email": meta.get("client_email"),
        },
        "env_overrides": env_overrides,
        "profiles": list_profile_names(),
    }
    if sa_error:
        result["service_account"]["error"] = sa_error
    if client_error:
        result["oauth"]["error"] = client_error
    return result


def auth_doctor(profile: Optional[str] = None) -> Dict[str, Any]:
    """Diagnóstico completo de entorno, credenciales y conectividad real con Google Search Console."""
    status = auth_status(profile)
    active_profile = status["profile"]
    checks: Dict[str, Any] = {
        "cli_version": __version__,
        "python_version": platform.python_version(),
        "platform": sys.platform,
        "profile": active_profile,
        "config_dir": status["config_dir"],
        "auth_method": status["auth_method"],
        "credentials_ok": False,
        "api_connectivity_ok": False,
        "accessible_sites_count": 0,
        "sample_sites": [],
        "latency_ms": None,
        "ready": False,
    }

    try:
        creds, method = load_credentials(active_profile)
        checks["credentials_ok"] = True
        checks["auth_method"] = method
    except ToolError as exc:
        checks["error"] = str(exc)
        checks["next_action"] = (
            f"Ejecuta 'gsc auth login --client-secrets /ruta/a/client_secret.json'"
            if active_profile == DEFAULT_PROFILE_NAME
            else f"Ejecuta 'gsc auth login --profile {active_profile} --client-secrets /ruta/a/client_secret.json'"
        )
        return checks

    started = time.perf_counter()
    try:
        verified = _verify_access(creds)
        checks["latency_ms"] = round((time.perf_counter() - started) * 1000, 1)
        checks["api_connectivity_ok"] = True
        checks["accessible_sites_count"] = verified["accessible_sites_count"]
        checks["sample_sites"] = verified["sample_sites"]
        checks["ready"] = True
    except Exception as exc:
        checks["latency_ms"] = round((time.perf_counter() - started) * 1000, 1)
        checks["error"] = f"Fallo al consultar sites.list: {exc}"

    return checks


def list_profiles() -> Dict[str, Any]:
    """Lista todos los perfiles locales configurados y su estado."""
    default_profile = resolve_profile_name(None)
    items: List[Dict[str, Any]] = []
    for name in list_profile_names():
        status = auth_status(name)
        items.append(
            {
                "profile": name,
                "is_default": name == default_profile,
                "authenticated": status["authenticated"],
                "auth_method": status["auth_method"],
                "default_site": status["default_site"],
                "has_client_secret": bool(status["oauth"]["client_secret_file"]),
                "has_token": bool(status["oauth"]["token"].get("exists")),
                "client_email": status["service_account"].get("client_email"),
            }
        )
    return {
        "config_dir": str(get_config_dir()),
        "default_profile": default_profile,
        "total": len(items),
        "profiles": items,
    }


def load_credentials(profile: Optional[str] = None) -> Tuple[Any, str]:
    """Carga credenciales válidas para llamadas API sin abrir el navegador.

    Renueva automáticamente el token OAuth si está caducado y tiene refresh_token.
    """
    profile_name = resolve_profile_name(profile)

    # 1. Service Account (env var o perfil)
    sa_path, _ = resolve_service_account_path(profile_name)
    if sa_path is not None:
        from google.oauth2.service_account import Credentials as ServiceAccountCredentials

        validate_service_account_file(sa_path)
        creds = ServiceAccountCredentials.from_service_account_file(
            str(sa_path), scopes=[READONLY_SCOPE]
        )
        return creds, "service_account"

    # 2. Token OAuth guardado
    token_path, _ = resolve_token_path(profile_name)
    if not token_path.is_file():
        raise _missing_session_error(profile_name)

    try:
        info = json.loads(token_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ToolError(
            f"El archivo de token OAuth está dañado ({token_path}): {exc}. "
            "Vuelve a iniciar sesión con 'gsc auth login'."
        ) from exc

    if not isinstance(info, dict):
        raise ToolError(
            f"Formato inválido en {token_path}. Vuelve a iniciar sesión con 'gsc auth login'."
        )

    client_path, _ = resolve_client_secret_path(profile_name)
    if client_path is not None:
        try:
            client_cfg = validate_oauth_client_file(client_path)
            client_section = client_cfg.get("installed") or client_cfg["web"]
            if info.get("client_id") and info.get("client_id") != client_section.get("client_id"):
                profile_flag = (
                    f" --profile {profile_name}" if profile_name != DEFAULT_PROFILE_NAME else ""
                )
                raise ToolError(
                    f"El token guardado en '{profile_name}' pertenece a otro client_id de OAuth. "
                    f"Ejecuta 'gsc auth login{profile_flag}' para reautorizar con el client_secret actual."
                )
        except ToolError:
            raise
        except Exception:
            pass

    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    scopes = info.get("scopes") or [READONLY_SCOPE]
    if isinstance(scopes, str):
        scopes = scopes.split()

    try:
        creds = Credentials.from_authorized_user_info(info, scopes)
    except Exception as exc:
        raise ToolError(
            f"No se pudieron cargar las credenciales OAuth de {token_path}: {exc}. "
            "Vuelve a iniciar sesión con 'gsc auth login'."
        ) from exc

    if not creds.valid:
        if creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except RefreshError as exc:
                profile_flag = (
                    f" --profile {profile_name}" if profile_name != DEFAULT_PROFILE_NAME else ""
                )
                raise ToolError(
                    f"No se pudo renovar el token OAuth (puede haber caducado o sido revocado): {exc}. "
                    f"Vuelve a iniciar sesión con 'gsc auth login{profile_flag}'."
                ) from exc
            try:
                _save_token(token_path, creds)
            except OSError:
                logger.warning("No se pudo guardar el token OAuth actualizado en %s", token_path)
        else:
            profile_flag = (
                f" --profile {profile_name}" if profile_name != DEFAULT_PROFILE_NAME else ""
            )
            raise ToolError(
                f"El token OAuth del perfil '{profile_name}' ha caducado y no tiene refresh_token. "
                f"Vuelve a iniciar sesión con 'gsc auth login{profile_flag}'."
            )

    return creds, "oauth"


def _service_cache_key(profile_name: str) -> Tuple[Any, ...]:
    env_sa = (os.environ.get("GSC_SERVICE_ACCOUNT") or "").strip()
    if env_sa:
        p = Path(env_sa).expanduser()
        sig = p.stat().st_mtime_ns if p.is_file() else None
        return ("env_sa", str(p), sig)

    meta = load_profile_meta(profile_name)
    sa_str = str(meta.get("service_account_file") or "").strip()
    if sa_str:
        p = Path(sa_str).expanduser()
        sig = p.stat().st_mtime_ns if p.is_file() else None
        return ("profile_sa", profile_name, str(p), sig)

    token_path, _ = resolve_token_path(profile_name)
    try:
        st = token_path.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        sig = None
    return ("oauth", profile_name, str(token_path), sig, os.environ.get("GSC_CLIENT_SECRETS"))


def get_service(profile: Optional[str] = None, *, fresh: bool = False):
    """Devuelve el cliente autenticado de Google Search Console.

    Si `fresh=True`, crea una instancia independiente segura para usar en un hilo paralelo.
    """
    profile_name = resolve_profile_name(profile)
    if fresh:
        try:
            creds, _ = load_credentials(profile_name)
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(
                f"No se pudo autenticar con Google Search Console (perfil '{profile_name}'): {exc}"
            ) from exc
        return build_service_from_credentials(creds)

    key = _service_cache_key(profile_name)

    with _service_lock:
        cached = _service_cache.get(profile_name)
        if cached is not None and cached.get("key") == key:
            return cached["service"]

        try:
            creds, method = load_credentials(profile_name)
            logger.info("Perfil '%s' autenticado mediante %s", profile_name, method)
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(
                f"No se pudo autenticar con Google Search Console (perfil '{profile_name}'): {exc}"
            ) from exc

        service = build_service_from_credentials(creds)
        _service_cache[profile_name] = {
            "key": _service_cache_key(profile_name),
            "service": service,
        }
        return service
