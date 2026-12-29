"""Gestión de rutas de configuración y perfiles en el directorio del usuario.

Almacena credenciales, caché y metadatos de forma local y aislada por usuario y perfil:
    - Windows: %APPDATA%\\gsc-cli\\
    - macOS:   ~/Library/Application Support/gsc-cli/ (o $XDG_CONFIG_HOME/gsc-cli)
    - Linux:   $XDG_CONFIG_HOME/gsc-cli/ (por defecto ~/.config/gsc-cli/)

Todas las escrituras se realizan de forma atómica (archivo temporal + os.replace) para
evitar corrupción cuando un agente de IA lanza múltiples comandos en paralelo.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from gsc_cli.errors import ToolError

DEFAULT_PROFILE_NAME = "default"
_PROFILE_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")


@dataclass(frozen=True)
class ProfilePaths:
    """Rutas de archivos asociadas a un perfil local."""

    name: str
    root: Path
    client_secret_file: Path
    token_file: Path
    profile_file: Path
    copied_service_account_file: Path
    sites_cache_file: Path


def secure_chmod(path: Path, *, is_dir: bool = False) -> None:
    """Restringe permisos del archivo/carpeta al usuario propietario en sistemas POSIX."""
    if os.name != "posix":
        return
    try:
        os.chmod(path, 0o700 if is_dir else 0o600)
    except OSError:
        pass


def atomic_write_text(path: Path, content: str, *, private: bool = True) -> None:
    """Escribe un archivo de forma atómica (seguro ante procesos concurrentes)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if private:
        secure_chmod(path.parent, is_dir=True)

    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        if private:
            secure_chmod(tmp_path, is_dir=False)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(str(tmp_path), str(path))
        if private:
            secure_chmod(path, is_dir=False)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def get_config_dir() -> Path:
    """Devuelve el directorio base de configuración de gsc-cli para el usuario actual."""
    override = (os.environ.get("GSC_CONFIG_DIR") or "").strip()
    if override:
        return Path(override).expanduser()

    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "gsc-cli"
        return Path.home() / ".config" / "gsc-cli"

    xdg = (os.environ.get("XDG_CONFIG_HOME") or "").strip()
    if xdg:
        return Path(xdg).expanduser() / "gsc-cli"

    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "gsc-cli"

    return Path.home() / ".config" / "gsc-cli"


def validate_profile_name(name: str) -> str:
    """Valida el nombre de un perfil para evitar rutas inválidas o inseguras."""
    cleaned = (name or "").strip()
    if not cleaned or not _PROFILE_NAME_RE.match(cleaned):
        raise ToolError(
            f"Nombre de perfil no válido: {name!r}. "
            "Usa entre 1 y 64 caracteres alfanuméricos, '.', '_' o '-' (empezando por letra o número)."
        )
    return cleaned


def _global_config_path() -> Path:
    return get_config_dir() / "config.json"


def load_global_config() -> Dict[str, Any]:
    path = _global_config_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_global_config(data: Dict[str, Any]) -> Path:
    path = _global_config_path()
    atomic_write_text(
        path,
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        private=True,
    )
    return path


def resolve_profile_name(profile: Optional[str] = None) -> str:
    """Resuelve el perfil activo: argumento CLI > GSC_PROFILE > config.json > 'default'."""
    if profile is not None and str(profile).strip():
        return validate_profile_name(str(profile))

    env_profile = (os.environ.get("GSC_PROFILE") or "").strip()
    if env_profile:
        return validate_profile_name(env_profile)

    saved = (load_global_config().get("default_profile") or "").strip()
    if saved:
        try:
            return validate_profile_name(saved)
        except ToolError:
            pass

    return DEFAULT_PROFILE_NAME


def get_profile_paths(profile: Optional[str] = None) -> ProfilePaths:
    name = resolve_profile_name(profile)
    root = get_config_dir() / "profiles" / name
    return ProfilePaths(
        name=name,
        root=root,
        client_secret_file=root / "client_secret.json",
        token_file=root / "token.json",
        profile_file=root / "profile.json",
        copied_service_account_file=root / "service_account.json",
        sites_cache_file=root / "sites_cache.json",
    )


def ensure_profile_dir(paths: ProfilePaths) -> None:
    config_dir = get_config_dir()
    config_dir.mkdir(parents=True, exist_ok=True)
    secure_chmod(config_dir, is_dir=True)

    profiles_root = config_dir / "profiles"
    profiles_root.mkdir(parents=True, exist_ok=True)
    secure_chmod(profiles_root, is_dir=True)

    paths.root.mkdir(parents=True, exist_ok=True)
    secure_chmod(paths.root, is_dir=True)


def load_profile_meta(profile: Optional[str] = None) -> Dict[str, Any]:
    paths = get_profile_paths(profile)
    if not paths.profile_file.is_file():
        return {}
    try:
        data = json.loads(paths.profile_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_profile_meta(data: Dict[str, Any], profile: Optional[str] = None) -> Path:
    paths = get_profile_paths(profile)
    ensure_profile_dir(paths)
    atomic_write_text(
        paths.profile_file,
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        private=True,
    )
    return paths.profile_file


def list_profile_names() -> List[str]:
    profiles_root = get_config_dir() / "profiles"
    names: List[str] = []
    if profiles_root.is_dir():
        for child in sorted(profiles_root.iterdir()):
            if child.is_dir() and _PROFILE_NAME_RE.match(child.name):
                names.append(child.name)
    default_name = resolve_profile_name(None)
    if default_name not in names:
        names.insert(0, default_name)
    return names


def set_default_profile(profile_name: str) -> Dict[str, Any]:
    name = validate_profile_name(profile_name)
    cfg = load_global_config()
    cfg["default_profile"] = name
    config_file = save_global_config(cfg)
    return {
        "default_profile": name,
        "config_file": str(config_file),
    }


def get_default_site(profile: Optional[str] = None) -> str:
    env_site = (os.environ.get("GSC_DEFAULT_SITE") or "").strip()
    if env_site:
        return env_site
    meta = load_profile_meta(profile)
    return str(meta.get("default_site") or "").strip()


def set_profile_default_site(site_url: str, profile: Optional[str] = None) -> Dict[str, Any]:
    cleaned = (site_url or "").strip()
    paths = get_profile_paths(profile)
    meta = load_profile_meta(paths.name)
    if cleaned:
        meta["default_site"] = cleaned
    else:
        meta.pop("default_site", None)
    save_profile_meta(meta, paths.name)
    return {
        "profile": paths.name,
        "default_site": cleaned or None,
        "profile_file": str(paths.profile_file),
    }
