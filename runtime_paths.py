"""Shared writable-path policy for source runs and PyInstaller bundles."""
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


def ensure_user_directories() -> None:
    """Create writable user folders; never place mutable state in PyInstaller _MEIPASS."""
    for name in ("config", "data", "media", "posters", "logs"):
        (APP_HOME / name).mkdir(parents=True, exist_ok=True)
