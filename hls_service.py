"""Helpers for versioned, immutable HLS outputs for enabled library videos.

This module does not start transcoding. Call ``tools/transcode_hls.py`` from a
worker or administrative command, never from a Flask request handler.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from library_service import get_library_media_path
from runtime_paths import APP_HOME, get_database_path, get_hls_root, resolve_app_path

PROJECT_ROOT = APP_HOME


def _configured_path(env_name: str, default: str) -> Path:
    return resolve_app_path(os.environ.get(env_name, default), default)


DB_PATH = str(get_database_path())
HLS_ROOT = get_hls_root()
HLS_URL_PREFIX = "/hls"
_CONTENT_ID_RE = re.compile(r"^[1-9][0-9]*$")


def _validated_content_id(content_id: int | str) -> int:
    if isinstance(content_id, bool) or not _CONTENT_ID_RE.fullmatch(str(content_id)):
        raise ValueError("content_id must be a positive integer")
    return int(content_id)


def get_source_path(content_id: int | str, db_path: str | os.PathLike[str] | None = None) -> str | None:
    """Resolve a video using the library's enabled-root confinement checks."""
    content_id = _validated_content_id(content_id)
    selected_db = resolve_app_path(db_path, DB_PATH) if db_path is not None else Path(DB_PATH)
    resolved = get_library_media_path(str(selected_db), content_id)
    if not resolved:
        return None
    source, _mime_type = resolved
    return source


def source_version_key(source_path: str | os.PathLike[str]) -> str:
    """Return a deterministic SHA-256 key for the current source file version."""
    real_path = os.path.realpath(os.fspath(source_path))
    stat = os.stat(real_path)
    if not os.path.isfile(real_path):
        raise ValueError("source path is not a regular file")
    material = json.dumps(
        [real_path, stat.st_size, stat.st_mtime_ns],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8", errors="surrogatepass")
    return hashlib.sha256(material).hexdigest()


def get_output_dir(
    content_id: int | str,
    source_path: str | os.PathLike[str] | None = None,
    *,
    db_path: str | os.PathLike[str] | None = None,
    hls_root: str | os.PathLike[str] | None = None,
) -> Path | None:
    """Return ``<root>/<content-id>/<source-version-key>`` or None if unresolved."""
    numeric_id = _validated_content_id(content_id)
    source = os.fspath(source_path) if source_path is not None else get_source_path(numeric_id, db_path)
    if source is None:
        return None
    key = source_version_key(source)
    root = resolve_app_path(hls_root, str(HLS_ROOT)) if hls_root is not None else HLS_ROOT
    return root / str(numeric_id) / key


def _playlist_references(path: Path) -> list[str] | None:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return None
    if not text.startswith("#EXTM3U"):
        return None
    return [line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]


def is_hls_output_complete(output_dir: str | os.PathLike[str]) -> bool:
    """Check master, every referenced rendition playlist, and all VOD segments."""
    folder = Path(output_dir)
    master = folder / "master.m3u8"
    master_refs = _playlist_references(master)
    if not master_refs:
        return False
    for ref in master_refs:
        # Generated HLS URIs are relative local paths; reject traversal/absolute URIs.
        relative = Path(ref)
        if relative.is_absolute() or ".." in relative.parts or relative.suffix.lower() != ".m3u8":
            return False
        playlist = folder / relative
        segment_refs = _playlist_references(playlist)
        if not segment_refs:
            return False
        try:
            playlist_text = playlist.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            return False
        if "#EXT-X-ENDLIST" not in playlist_text:
            return False
        for segment_ref in segment_refs:
            segment_path = Path(segment_ref)
            if segment_path.is_absolute() or ".." in segment_path.parts:
                return False
            segment = playlist.parent / segment_path
            try:
                if not segment.is_file() or segment.stat().st_size <= 0:
                    return False
            except OSError:
                return False
    return True


def get_hls_status(
    content_id: int | str,
    *,
    db_path: str | os.PathLike[str] | None = None,
    hls_root: str | os.PathLike[str] | None = None,
    url_prefix: str = HLS_URL_PREFIX,
) -> dict[str, str | None]:
    """Return an immutable manifest URL only when the current version is complete.

    Result keys are ``status`` (``ready``, ``not_ready``, or ``unavailable``)
    and ``manifest_url`` (a URL path only for ``ready``; otherwise None).
    """
    numeric_id = _validated_content_id(content_id)
    output_dir = get_output_dir(numeric_id, db_path=db_path, hls_root=hls_root)
    if output_dir is None:
        return {"status": "unavailable", "manifest_url": None}
    if not is_hls_output_complete(output_dir):
        return {"status": "not_ready", "manifest_url": None}
    prefix = "/" + url_prefix.strip("/") if url_prefix.strip("/") else ""
    key = output_dir.name
    manifest_url = f"{prefix}/{numeric_id}/{key}/master.m3u8"
    return {"status": "ready", "manifest_url": manifest_url}
