"""Shared application and writable-path resolution."""
from __future__ import annotations

import os
import sys
from pathlib import Path


def resolve_app_home() -> Path:
    configured = os.environ.get("MARZOUQIFLIX_HOME", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


APP_HOME = resolve_app_home()


def resolve_app_path(value: str | os.PathLike[str], default: str | None = None) -> Path:
    """Resolve an application path: absolute paths stay absolute, relatives use APP_HOME."""
    selected = os.fspath(value).strip() if value is not None else ""
    if not selected:
        selected = default or "."
    path = Path(selected).expanduser()
    return path.resolve() if path.is_absolute() else (APP_HOME / path).resolve()


def get_database_path() -> Path:
    return resolve_app_path(os.environ.get("MARZOUQIFLIX_DB_PATH", ""), "data/library.db")


def get_settings_path() -> Path:
    return resolve_app_path("data/settings.json")


def get_backup_directory(database: str | os.PathLike[str] | None = None) -> Path:
    configured = os.environ.get("MARZOUQIFLIX_BACKUP_DIR", "").strip()
    if configured:
        return resolve_app_path(configured)
    db_path = resolve_app_path(database) if database is not None else get_database_path()
    return (db_path.parent / "backups").resolve()


def get_hls_root() -> Path:
    return resolve_app_path(os.environ.get("MARZOUQIFLIX_HLS_DIR", ""), "data/hls")


def ensure_user_directories() -> None:
    """Create writable user folders; never place mutable state in PyInstaller _MEIPASS."""
    for name in ("config", "data", "media", "posters", "logs"):
        (APP_HOME / name).mkdir(parents=True, exist_ok=True)
