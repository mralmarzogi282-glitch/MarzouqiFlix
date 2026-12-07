"""Safe, optional sidecar metadata export for indexed media.

The SQLite catalogue remains authoritative. This module only reads it and writes
small hidden sidecar folders next to source videos; it never moves or copies
video files, downloads remote images, or deletes existing files.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import uuid
from datetime import datetime
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from library_service import is_within_root
from runtime_paths import APP_HOME

VIDEO_SUFFIXES = {".avi", ".flv", ".m2ts", ".m4v", ".mkv", ".mov", ".mp4", ".mpeg", ".mpg", ".mts", ".ogv", ".ts", ".vob", ".webm", ".wmv"}
IMAGE_SUFFIXES = {".gif", ".jpeg", ".jpg", ".png", ".webp"}
MAX_POSTER_BYTES = 12 * 1024 * 1024


def _parse_json(value):
    if not value:
        return []
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, (list, dict)) else []
    except (TypeError, ValueError, json.JSONDecodeError):
        return []


def _relative(path: Path, root: Path) -> str:
    resolved = Path(os.path.realpath(path))
    base = Path(os.path.realpath(root))
    if not is_within_root(str(resolved), str(base)):
        raise ValueError("المسار خارج جذر المكتبة")
    rel = os.path.relpath(resolved, base)
    pure = PurePosixPath(Path(rel).as_posix())
    if pure.is_absolute() or ".." in pure.parts:
        raise ValueError("مسار نسبي غير آمن")
    return pure.as_posix()


def _sidecar_dir(media_path: Path, library_root: Path, content_id: int, suffix: str = "content") -> Path:
    directory = media_path.parent / f".marzouqiflix-{suffix}-{int(content_id)}"
    directory.mkdir(parents=True, exist_ok=True)
    resolved = Path(os.path.realpath(directory))
    if not is_within_root(str(resolved), str(library_root)):
        raise ValueError("مجلد البيانات الجانبية خرج عن جذر المكتبة")
    return resolved


def _backup(path: Path, sidecar_dir: Path) -> None:
    if path.is_symlink():
        raise ValueError("لن يتم نسخ ملف جانبي مرتبط برابط رمزي")
    if not path.is_file():
        return
    if not is_within_root(str(Path(os.path.realpath(path))), str(Path(os.path.realpath(sidecar_dir)))):
        raise ValueError("الملف المراد نسخه الاحتياطي خارج مجلد البيانات الجانبية")
    backup_dir = sidecar_dir / ".backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    if not is_within_root(str(Path(os.path.realpath(backup_dir))), str(Path(os.path.realpath(sidecar_dir)))):
        raise ValueError("مجلد النسخ الاحتياطية غير آمن")
    stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
    backup_path = backup_dir / f"{path.name}.{stamp}.{uuid.uuid4().hex[:8]}.bak"
    shutil.copy2(path, backup_path)


def _atomic_json(path: Path, payload: dict, sidecar_dir: Path) -> bool:
    if path.is_symlink() or not is_within_root(str(Path(os.path.realpath(path.parent))), str(Path(os.path.realpath(sidecar_dir)))):
        raise ValueError("مسار metadata غير آمن")
    encoded = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if path.is_file():
        try:
            if path.read_text(encoding="utf-8") == encoded:
                return False
        except (OSError, UnicodeError):
            pass
        _backup(path, sidecar_dir)
    fd, temp_name = tempfile.mkstemp(prefix=".metadata-", suffix=".tmp", dir=str(sidecar_dir))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
    return True


def _resolve_local_poster(value, library_root: Path, posters_dir: str | os.PathLike | None) -> Path | None:
    raw = str(value or "").strip()
    if not raw or urlsplit(raw).scheme.lower() in {"http", "https", "data", "file"}:
        return None
    root = Path(os.path.realpath(library_root))
    candidates: list[Path] = []
    poster_root = Path(os.path.realpath(posters_dir or (APP_HOME / "posters")))
    if raw.replace("\\", "/").startswith("/posters/"):
        raw = raw.replace("\\", "/").split("/posters/", 1)[1]
        candidates.append(poster_root / raw)
    else:
        candidate = Path(raw)
        if candidate.is_absolute():
            candidates.append(candidate)
        else:
            pure = PurePosixPath(raw.replace("\\", "/"))
            if pure.is_absolute() or ".." in pure.parts:
                return None
            candidates.extend((poster_root.joinpath(*pure.parts), root.joinpath(*pure.parts)))
    for candidate in candidates:
        try:
            resolved = Path(os.path.realpath(candidate))
            if (resolved.suffix.lower() in IMAGE_SUFFIXES and resolved.is_file()
                    and resolved.stat().st_size <= MAX_POSTER_BYTES
                    and (is_within_root(str(resolved), str(root))
                         or is_within_root(str(resolved), str(poster_root)))):
                return resolved
        except OSError:
            continue
    return None


def _old_poster_path(metadata_path: Path, sidecar_dir: Path) -> str | None:
    if metadata_path.is_symlink():
        return None
    try:
        previous = json.loads(metadata_path.read_text(encoding="utf-8"))
        value = previous.get("poster_path") if isinstance(previous, dict) else None
        pure = PurePosixPath(str(value or ""))
        candidate = sidecar_dir.joinpath(*pure.parts)
        if (pure.parts and not pure.is_absolute() and ".." not in pure.parts
                and candidate.is_file() and is_within_root(str(Path(os.path.realpath(candidate))), str(Path(os.path.realpath(sidecar_dir))))):
            return pure.as_posix()
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        pass
    for candidate in sorted(sidecar_dir.glob("poster.*")):
        if candidate.suffix.lower() in IMAGE_SUFFIXES and candidate.is_file():
            return candidate.name
    return None


def _copy_poster(source: Path | None, sidecar_dir: Path, metadata_path: Path) -> tuple[str | None, bool]:
    if metadata_path.is_symlink():
        raise ValueError("ملف metadata مرتبط برابط رمزي")
    existing = _old_poster_path(metadata_path, sidecar_dir)
    if source is None:
        return existing, False
    destination = sidecar_dir / f"poster{source.suffix.lower()}"
    if destination.is_symlink():
        raise ValueError("ملف الملصق الجانبي مرتبط برابط رمزي")
    if destination.is_file():
        try:
            if destination.stat().st_size == source.stat().st_size and _same_bytes(destination, source):
                return destination.name, False
        except OSError:
            pass
        _backup(destination, sidecar_dir)
    fd, temp_name = tempfile.mkstemp(prefix=".poster-", suffix=destination.suffix, dir=str(sidecar_dir))
    os.close(fd)
    try:
        shutil.copy2(source, temp_name)
        if os.path.getsize(temp_name) > MAX_POSTER_BYTES:
            raise ValueError("حجم الملصق المحلي يتجاوز الحد المسموح")
        os.replace(temp_name, destination)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
    return destination.name, True


def _same_bytes(left: Path, right: Path) -> bool:
    with left.open("rb") as a, right.open("rb") as b:
        while True:
            block_a, block_b = a.read(65536), b.read(65536)
            if block_a != block_b:
                return False
            if not block_a:
                return True


def _item_payload(row: sqlite3.Row, root: Path, video_path: Path, poster_rel: str | None) -> dict:
    return {
        "schema_version": 1,
        "content_id": row["id"],
        "title": row["title"],
        "original_title": row["original_title"],
        "description": row["description"],
        "year": row["year"],
        "type": row["type"],
        "subcategory_id": row["subcategory_id"],
        "age_rating": row["age_rating"],
        "rating": row["tmdb_rating"],
        "rating_vote_count": row["tmdb_vote_count"],
        "duration": row["duration"],
        "added_at": row["added_at"] or row["uploaded_at"],
        "tmdb_id": row["tmdb_id"],
        "tmdb_media_type": row["tmdb_media_type"],
        "genres": _parse_json(row["genres_json"]),
        "series": {
            "id": row["series_key"],
            "title": row["series_title"],
            "season_number": row["season_number"],
            "episode_number": row["episode_number"],
            "episode_title": row["episode_title"],
        } if row["series_key"] else None,
        "video_path": _relative(video_path, root),
        "poster_path": poster_rel,
    }


def sync_library_sidecars(db_path: str | os.PathLike, library_id: int, posters_dir: str | os.PathLike | None = None) -> dict:
    """Export/upsert sidecars for one indexed library without rescanning files or changing SQLite."""
    stats = {"status": "completed", "written": 0, "unchanged": 0, "posters_copied": 0, "skipped": 0, "errors": []}
    try:
        with sqlite3.connect(str(db_path), timeout=20) as conn:
            conn.row_factory = sqlite3.Row
            library = conn.execute("SELECT id,root,enabled FROM libraries WHERE id=?", (int(library_id),)).fetchone()
            if not library or not library["enabled"]:
                raise ValueError("المكتبة غير موجودة أو غير مفعّلة")
            root = Path(os.path.realpath(library["root"]))
            if not root.is_dir():
                raise ValueError("جذر المكتبة غير متاح")
            rows = conn.execute("SELECT * FROM content_items WHERE library_id=? ORDER BY id", (int(library_id),)).fetchall()
    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        stats["status"] = "failed"
        stats["errors"].append(str(exc))
        return stats

    series: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        try:
            media_path = Path(os.path.realpath(row["file_abs_path"] or ""))
            if (media_path.suffix.lower() not in VIDEO_SUFFIXES or not media_path.is_file()
                    or not is_within_root(str(media_path), str(root))):
                stats["skipped"] += 1
                continue
            sidecar_dir = _sidecar_dir(media_path, root, int(row["id"]))
            metadata_path = sidecar_dir / "metadata.json"
            poster_source = _resolve_local_poster(row["poster"], root, posters_dir)
            poster_rel, copied = _copy_poster(poster_source, sidecar_dir, metadata_path)
            if copied:
                stats["posters_copied"] += 1
            payload = _item_payload(row, root, media_path, poster_rel)
            if _atomic_json(metadata_path, payload, sidecar_dir):
                stats["written"] += 1
            else:
                stats["unchanged"] += 1
            if row["series_key"]:
                series.setdefault(str(row["series_key"]), []).append(row)
        except Exception as exc:
            stats["errors"].append(f"content_id={row['id']}: {type(exc).__name__}: {exc}")

    for series_key, episodes in series.items():
        try:
            valid_paths = [Path(os.path.realpath(r["file_abs_path"])) for r in episodes if r["file_abs_path"]]
            valid_paths = [p for p in valid_paths if p.is_file() and is_within_root(str(p), str(root))]
            if not valid_paths:
                stats["skipped"] += len(episodes)
                continue
            common = Path(os.path.commonpath([str(p.parent) for p in valid_paths]))
            if not is_within_root(str(common), str(root)):
                common = root
            digest = hashlib.sha256(f"{library_id}:{series_key}".encode("utf-8")).hexdigest()[:12]
            series_dir = common / f".marzouqiflix-series-{digest}"
            series_dir.mkdir(parents=True, exist_ok=True)
            series_dir = Path(os.path.realpath(series_dir))
            if not is_within_root(str(series_dir), str(root)):
                raise ValueError("مجلد بيانات المسلسل خارج جذر المكتبة")
            metadata_path = series_dir / "metadata.json"
            representative = episodes[0]
            poster_source = _resolve_local_poster(representative["poster"], root, posters_dir)
            poster_rel, copied = _copy_poster(poster_source, series_dir, metadata_path)
            if copied:
                stats["posters_copied"] += 1
            episode_rows = sorted(episodes, key=lambda r: (int(r["season_number"] or 0), int(r["episode_number"] or 0), int(r["id"])))
            payload = {
                "schema_version": 1,
                "content_type": "series",
                "library_id": int(library_id),
                "series_id": series_key,
                "title": representative["series_title"] or representative["title"],
                "original_title": representative["original_title"],
                "description": representative["description"],
                "year": representative["year"],
                "age_rating": representative["age_rating"],
                "rating": representative["tmdb_rating"],
                "tmdb_id": representative["tmdb_id"],
                "poster_path": poster_rel,
                "episodes": [
                    {"content_id": r["id"], "season_number": r["season_number"],
                     "episode_number": r["episode_number"], "title": r["episode_title"] or r["title"],
                     "video_path": _relative(Path(r["file_abs_path"]), root)}
                    for r in episode_rows if r["file_abs_path"] and Path(os.path.realpath(r["file_abs_path"])).is_file()
                ],
            }
            if _atomic_json(metadata_path, payload, series_dir):
                stats["written"] += 1
            else:
                stats["unchanged"] += 1
        except Exception as exc:
            stats["errors"].append(f"series_key={series_key}: {type(exc).__name__}: {exc}")

    if stats["errors"]:
        stats["status"] = "partial"
    return stats
