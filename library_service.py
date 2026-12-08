"""Local, read-only media library indexing for MarzouqiFlix.

The scanner stores file paths and metadata in SQLite only. It never copies,
renames, uploads, or reads media contents. Media is streamed from its source
path after verifying that it remains inside an enabled library root.
"""
from __future__ import annotations

import hashlib
import mimetypes
import ntpath
import os
import re
import sqlite3
import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable
from contextlib import contextmanager
from tmdb_service import TMDBClient, TMDBError

logger = logging.getLogger(__name__)

VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v",
    ".ts", ".mpg", ".mpeg", ".3gp", ".ogv",
}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".ogg", ".m4a", ".flac", ".aac", ".opus", ".wma"}
BOOK_EXTENSIONS = {".pdf", ".epub", ".mobi", ".cbz", ".cbr"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}
SUPPORTED_EXTENSIONS = VIDEO_EXTENSIONS | AUDIO_EXTENSIONS | BOOK_EXTENSIONS | IMAGE_EXTENSIONS
YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
EPISODE_RE = re.compile(r"(?i)\bS\s*(\d{1,2})\s*E\s*(\d{1,3})\b|\b(\d{1,2})x(\d{1,3})\b")
SEASON_FOLDER_RE = re.compile(r"(?i)^(?:season|s|الموسم|موسم)[\s._-]*0*(\d{1,2})$")
SEASON_EPISODE_RE = re.compile(r"(?i)(?:season|الموسم|موسم)\s*0*(\d{1,2}).{0,24}?(?:episode|ep|الحلقة|حلقة)\s*0*(\d{1,3})")
EPISODE_WORD_RE = re.compile(r"(?i)(?:episode|ep(?:isode)?|الحلقة|حلقة|(?<![a-z])e)\s*0*(\d{1,3})")
NUMBERED_EPISODE_RE = re.compile(r"(?<!\d)0*(\d{1,3})(?!\d)")
NOISE_RE = re.compile(
    r"(?i)\b(2160p|1080p|720p|480p|x264|x265|h\.?264|h\.?265|hevc|av1|bluray|blu-ray|web[- .]?dl|web[- .]?rip|hdr10?|dv|aac\d?(?:\.\d)?|dts(?:-hd)?|proper|repack)\b"
)


@contextmanager
def _connect(db_path: str):
    """Open and always close a SQLite connection tuned for concurrent access."""
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA journal_mode=WAL")
        yield conn
    finally:
        conn.close()


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _is_audio_library_type(value: str | None) -> bool:
    lowered = str(value or "").strip().casefold()
    return any(token in lowered for token in (
        "صوت", "قرآن", "قران", "quran", "موسيقى", "music", "بودكاست", "podcast",
    ))


def init_library_schema(db_path: str) -> None:
    """Create library tables and add backward-compatible source-path columns."""
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    with _connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute(
            """CREATE TABLE IF NOT EXISTS content_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT,
                type TEXT,
                subcategory_id INTEGER,
                file_abs_path TEXT,
                library_id INTEGER,
                mime_type TEXT,
                uploaded_at TEXT,
                added_at TEXT,
                views INTEGER NOT NULL DEFAULT 0,
                likes INTEGER NOT NULL DEFAULT 0
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS libraries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                root TEXT NOT NULL UNIQUE,
                media_type TEXT NOT NULL DEFAULT 'أفلام',
                subcategory_id INTEGER,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                last_scanned_at TEXT,
                item_count INTEGER NOT NULL DEFAULT 0
            )"""
        )
        columns = _columns(conn, "content_items")
        if "file_abs_path" not in columns:
            conn.execute("ALTER TABLE content_items ADD COLUMN file_abs_path TEXT")
        if "library_id" not in columns:
            conn.execute("ALTER TABLE content_items ADD COLUMN library_id INTEGER")
        if "source_mtime" not in columns:
            conn.execute("ALTER TABLE content_items ADD COLUMN source_mtime REAL")
        for column, declaration in (
            ("uploaded_at", "TEXT"),
            ("added_at", "TEXT"),
            ("tmdb_id", "INTEGER"),
            ("tmdb_media_type", "TEXT"),
            ("tmdb_collection_id", "INTEGER"),
            ("tmdb_collection_name", "TEXT"),
            ("tmdb_collection_poster", "TEXT"),
            ("tmdb_rating", "REAL"),
            ("tmdb_vote_count", "INTEGER"),
            ("age_rating", "TEXT"),
            ("backdrop", "TEXT"),
            ("original_title", "TEXT"),
            ("cast_json", "TEXT"),
            ("crew_json", "TEXT"),
            ("genres_json", "TEXT"),
            ("tmdb_updated_at", "TEXT"),
            ("tmdb_sync_locked", "INTEGER NOT NULL DEFAULT 0"),
            ("series_key", "TEXT"),
            ("series_title", "TEXT"),
            ("season_number", "INTEGER"),
            ("episode_number", "INTEGER"),
            ("episode_title", "TEXT"),
            ("collection_key", "TEXT"),
            ("collection_title", "TEXT"),
            ("collection_path", "TEXT"),
        ):
            if column not in columns:
                conn.execute(f"ALTER TABLE content_items ADD COLUMN {column} {declaration}")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_content_library_id ON content_items(library_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_content_source_path ON content_items(file_abs_path)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_content_admin_latest ON content_items(COALESCE(added_at, uploaded_at) DESC, id DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_content_admin_type_latest ON content_items(type, COALESCE(added_at, uploaded_at) DESC, id DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_content_admin_category_latest ON content_items(subcategory_id, COALESCE(added_at, uploaded_at) DESC, id DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_content_type_views ON content_items(type, views DESC, id DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_content_views ON content_items(views DESC, id DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_content_series_key ON content_items(series_key)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_content_series_season_episode ON content_items(series_key,season_number,episode_number,id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_content_collection_key ON content_items(collection_key)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_content_library_path ON content_items(library_id,file_abs_path)")
        # FTS5 is optional in some Python/SQLite builds. Isolate this migration in
        # a savepoint so an unavailable module never aborts normal application startup.
        conn.execute("CREATE TABLE IF NOT EXISTS library_schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
        fts_migration = "content_items_fts5_v1"
        migrated = conn.execute("SELECT 1 FROM library_schema_migrations WHERE version=?", (fts_migration,)).fetchone()
        if not migrated:
            try:
                conn.execute("SAVEPOINT content_items_fts5_migration")
                conn.execute('''CREATE VIRTUAL TABLE IF NOT EXISTS content_items_fts USING fts5(
                    title, original_title, series_title, description, cast_json, crew_json,
                    genres_json, year, content='content_items', content_rowid='id',
                    tokenize='unicode61 remove_diacritics 0'
                )''')
                conn.execute('''CREATE TRIGGER IF NOT EXISTS content_items_fts_ai AFTER INSERT ON content_items BEGIN
                    INSERT INTO content_items_fts(rowid,title,original_title,series_title,description,cast_json,crew_json,genres_json,year)
                    VALUES(new.id,new.title,new.original_title,new.series_title,new.description,new.cast_json,new.crew_json,new.genres_json,new.year);
                END''')
                conn.execute('''CREATE TRIGGER IF NOT EXISTS content_items_fts_ad AFTER DELETE ON content_items BEGIN
                    INSERT INTO content_items_fts(content_items_fts,rowid,title,original_title,series_title,description,cast_json,crew_json,genres_json,year)
                    VALUES('delete',old.id,old.title,old.original_title,old.series_title,old.description,old.cast_json,old.crew_json,old.genres_json,old.year);
                END''')
                conn.execute('''CREATE TRIGGER IF NOT EXISTS content_items_fts_au AFTER UPDATE OF title,original_title,series_title,description,cast_json,crew_json,genres_json,year ON content_items BEGIN
                    INSERT INTO content_items_fts(content_items_fts,rowid,title,original_title,series_title,description,cast_json,crew_json,genres_json,year)
                    VALUES('delete',old.id,old.title,old.original_title,old.series_title,old.description,old.cast_json,old.crew_json,old.genres_json,old.year);
                    INSERT INTO content_items_fts(rowid,title,original_title,series_title,description,cast_json,crew_json,genres_json,year)
                    VALUES(new.id,new.title,new.original_title,new.series_title,new.description,new.cast_json,new.crew_json,new.genres_json,new.year);
                END''')
                # Rebuild exactly once when the FTS schema migration is first installed.
                conn.execute("INSERT INTO content_items_fts(content_items_fts) VALUES('rebuild')")
                conn.execute("INSERT INTO library_schema_migrations(version,applied_at) VALUES(?,?)",
                             (fts_migration, datetime.now().isoformat(timespec='seconds')))
                conn.execute("RELEASE SAVEPOINT content_items_fts5_migration")
            except sqlite3.Error as exc:
                try:
                    conn.execute("ROLLBACK TO SAVEPOINT content_items_fts5_migration")
                    conn.execute("RELEASE SAVEPOINT content_items_fts5_migration")
                except sqlite3.Error:
                    pass
                logger.warning("FTS5 unavailable; content search will use LIKE fallback: %s", exc)
        # Repair only missing collection metadata. This is an idempotent SQLite-only
        # migration and never touches source files or overwrites an existing group key.
        audio_rows = conn.execute(
            """SELECT c.id,c.library_id,c.file_abs_path,l.root,l.name,l.media_type,c.type
               FROM content_items c LEFT JOIN libraries l ON l.id=c.library_id
               WHERE c.library_id IS NOT NULL AND c.file_abs_path IS NOT NULL
                 AND (c.collection_key IS NULL OR c.collection_title IS NULL OR c.collection_path IS NULL)"""
        ).fetchall()
        for row in audio_rows:
            source = os.path.realpath(str(row["file_abs_path"] or ""))
            library_root = os.path.realpath(str(row["root"] or ""))
            extension = os.path.splitext(source)[1].lower()
            if (extension not in AUDIO_EXTENSIONS and
                    not (_is_audio_library_type(row["media_type"]) or _is_audio_library_type(row["type"]))):
                continue
            if not source or not library_root or not is_within_root(source, library_root):
                continue
            directory = os.path.dirname(source)
            relative = os.path.relpath(directory, library_root)
            collection_path = "" if relative == "." else relative.replace(os.sep, "/")
            collection_title = str(row["name"] or os.path.basename(library_root)) if not collection_path else os.path.basename(directory)
            collection_key = hashlib.sha256(
                f"audio:{row['library_id']}:{os.path.normcase(directory)}".encode("utf-8", errors="replace")
            ).hexdigest()[:32]
            conn.execute(
                "UPDATE content_items SET collection_key=COALESCE(collection_key,?),collection_title=COALESCE(collection_title,?),collection_path=COALESCE(collection_path,?) WHERE id=?",
                (collection_key, collection_title, collection_path, row["id"]),
            )


def import_legacy_libraries(db_path: str, settings: dict, categories: list[dict] | None = None) -> int:
    """Import existing settings.json library entries without requiring roots online."""
    imported = 0
    now = datetime.now().isoformat(timespec="seconds")
    with _connect(db_path) as conn:
        for old in settings.get("libraries", []) or []:
            root = str(old.get("root") or "").strip()
            if not root:
                continue
            name = str(old.get("name") or os.path.basename(root.rstrip("\\/")) or "مكتبة محلية")
            media_type = str(old.get("type") or old.get("main_section") or "أفلام")
            sub_name = str(old.get("sub_section") or "").strip()
            subcategory_id = next((c.get("id") for c in (categories or []) if c.get("name") == sub_name), None)
            exists = conn.execute("SELECT id FROM libraries WHERE root = ?", (root,)).fetchone()
            if exists:
                continue
            conn.execute(
                "INSERT INTO libraries(name, root, media_type, subcategory_id, created_at) VALUES(?,?,?,?,?)",
                (name, root, media_type, subcategory_id, now),
            )
            imported += 1
        conn.commit()
    return imported


def _path_module(path: str, root: str):
    windows_style = bool(re.match(r"^[A-Za-z]:[\\/]", path) or path.startswith("\\\\") or re.match(r"^[A-Za-z]:[\\/]", root) or root.startswith("\\\\"))
    return ntpath if windows_style else os.path


def is_within_root(path: str, root: str) -> bool:
    """Return True only when a path is the root itself or a descendant."""
    if not path or not root:
        return False
    module = _path_module(path, root)
    try:
        candidate = module.normcase(module.abspath(path))
        base = module.normcase(module.abspath(root))
        return module.commonpath([candidate, base]) == base
    except (ValueError, OSError):
        return False


def normalize_existing_root(root: str) -> str:
    """Normalize a server-side folder path and require it to exist as a directory."""
    root = str(root or "").strip().strip('"')
    if not root:
        raise ValueError("أدخل مسار المجلد على جهاز الخادم.")
    if not os.path.isabs(root):
        raise ValueError("يجب إدخال مسار مطلق، مثل D:\\Media\\Movies أو /srv/media/movies.")
    resolved = os.path.realpath(root)
    if not os.path.isdir(resolved):
        raise ValueError("المجلد غير موجود أو لا يستطيع حساب الخادم الوصول إليه.")
    return resolved


def _category_type(library_type: str, extension: str) -> str:
    lowered = (library_type or "").strip().lower()
    if extension in AUDIO_EXTENSIONS:
        if any(token in lowered for token in ("قرآن", "قران", "quran")):
            return "القرآن الكريم"
        return "موسيقى" if any(token in lowered for token in ("موسيق", "music")) else "بودكاست" if any(token in lowered for token in ("بودكاست", "podcast")) else "صوت"
    if extension in BOOK_EXTENSIONS:
        return "كتاب"
    if extension in IMAGE_EXTENSIONS:
        return "صورة"
    if "أنمي" in lowered or "انمي" in lowered or "anime" in lowered:
        return "أنمي"
    if any(token in lowered for token in ("كرتون", "cartoon", "رسوم")):
        return "مسلسلات الكرتون"
    if "مسلسل" in lowered or "series" in lowered or "tv" == lowered:
        return "مسلسل"
    return "فيلم"


def title_from_filename(filename: str) -> tuple[str, int | None]:
    """Create a readable title and optional year from common media filenames."""
    stem = Path(filename).stem
    year_match = YEAR_RE.search(stem)
    year = int(year_match.group(1)) if year_match else None
    cleaned = EPISODE_RE.sub(" ", stem)
    cleaned = YEAR_RE.sub(" ", cleaned)
    cleaned = NOISE_RE.sub(" ", cleaned)
    cleaned = re.sub(r"[._]+", " ", cleaned)
    cleaned = re.sub(r"[\[\](){}]", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -_.,")
    return (cleaned or stem), year


def _clean_title_part(value: str) -> str:
    cleaned = NOISE_RE.sub(" ", str(value or ""))
    cleaned = YEAR_RE.sub(" ", cleaned)
    cleaned = re.sub(r"[._]+", " ", cleaned)
    cleaned = re.sub(r"[\[\](){}]", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip(" -_.,")


def _season_folder(name: str) -> int | None:
    normalized = str(name or "").translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")).strip()
    if normalized.casefold() in {"special", "specials", "extras", "خاص", "حلقات خاصة"}:
        return 0
    match = SEASON_FOLDER_RE.fullmatch(normalized)
    return int(match.group(1)) if match else None


def parse_series_episode(file_path: str, root: str, library_id: int) -> dict:
    """Infer a show's identity and episode coordinates from folders and filenames."""
    stem = Path(file_path).stem.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    relative = os.path.relpath(file_path, root)
    parts = Path(relative).parts
    folders = list(parts[:-1])
    season_index = None
    season_number = None
    for index, folder in enumerate(folders):
        parsed_season = _season_folder(folder)
        if parsed_season is not None:
            season_index, season_number = index, parsed_season
            break

    match = None
    episode_number = None
    season_match = SEASON_EPISODE_RE.search(stem)
    if season_match:
        season_number = int(season_match.group(1))
        episode_number = int(season_match.group(2))
        match = season_match
    else:
        standard_match = EPISODE_RE.search(stem)
        if standard_match:
            if standard_match.group(1) is not None:
                season_number = int(standard_match.group(1))
                episode_number = int(standard_match.group(2))
            else:
                season_number = int(standard_match.group(3))
                episode_number = int(standard_match.group(4))
            match = standard_match
        else:
            word_match = EPISODE_WORD_RE.search(stem)
            if word_match:
                episode_number = int(word_match.group(1))
                match = word_match
            elif season_index is not None or folders:
                number_match = NUMBERED_EPISODE_RE.search(stem)
                if number_match:
                    episode_number = int(number_match.group(1))
                    match = number_match

    if season_number is None:
        season_number = 1

    if season_index is not None:
        series_parts = folders[:season_index]
    else:
        series_parts = folders[:1]
    if series_parts:
        series_dir = os.path.join(root, *series_parts)
        series_title = os.path.basename(series_dir.rstrip("\\/"))
        identity = "path:" + os.path.normcase(os.path.realpath(series_dir))
    else:
        series_dir = root
        prefix = _clean_title_part(stem[:match.start()]) if match else ""
        series_title = prefix or os.path.basename(root.rstrip("\\/")) or "مسلسل"
        identity = "flat:" + series_title.casefold()

    episode_title = _clean_title_part(stem[match.end():]) if match else ""
    key_input = f"{library_id}:{identity}".encode("utf-8", errors="replace")
    return {
        "series_key": hashlib.sha256(key_input).hexdigest()[:32],
        "series_title": _clean_title_part(series_title) or "مسلسل",
        "season_number": season_number,
        "episode_number": episode_number,
        "episode_title": episode_title or None,
        "has_episode_marker": match is not None,
        "has_season_folder": season_index is not None,
    }


def _tmdb_cache_is_stale(value: str | None) -> bool:
    """Treat missing or older-than-six-month TMDb metadata as due for refresh."""
    if not value:
        return True
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo is not None:
            stamp = stamp.astimezone().replace(tzinfo=None)
        return datetime.now() - stamp > timedelta(days=180)
    except (TypeError, ValueError, OverflowError):
        return True


def _walk_media(root: str, media_type: str):
    ignored_dirs = {".git", ".venv", "venv", "node_modules", "__pycache__", "$recycle.bin", "system volume information"}
    selected = (media_type or "").lower()
    if any(token in selected for token in ("صوت", "قرآن", "قران", "quran", "موسيقى", "music", "بودكاست", "podcast")):
        allowed = AUDIO_EXTENSIONS
    elif "كتب" in selected or "كتاب" in selected:
        allowed = BOOK_EXTENSIONS
    elif "صور" in selected:
        allowed = IMAGE_EXTENSIONS
    elif "كل الوسائط" in selected:
        allowed = SUPPORTED_EXTENSIONS
    else:
        allowed = VIDEO_EXTENSIONS
    def raise_walk_error(error):
        raise error
    for current, dirs, filenames in os.walk(root, topdown=True, followlinks=False, onerror=raise_walk_error):
        dirs[:] = [d for d in dirs if d.lower() not in ignored_dirs and not d.startswith(".")]
        for filename in filenames:
            extension = os.path.splitext(filename)[1].lower()
            if extension not in allowed or filename.startswith("."):
                continue
            full_path = os.path.realpath(os.path.join(current, filename))
            if is_within_root(full_path, root) and os.path.isfile(full_path):
                yield full_path, extension


def scan_library(
    db_path: str,
    library_id: int,
    progress: Callable[[dict], None] | None = None,
    tmdb_api_key: str | None = None,
    tmdb_bearer: str | None = None,
    posters_dir: str = "posters",
    refresh_tmdb: bool = False,
    auto_sync: bool = False,
) -> dict:
    """Index local files and optionally enrich video metadata with TMDb.

    Source media is never opened, copied, renamed, uploaded, or modified. Only
    TMDb poster images may be downloaded to ``posters_dir``.
    """
    progress = progress or (lambda _status: None)
    tmdb = TMDBClient(tmdb_api_key, tmdb_bearer, posters_dir) if tmdb_api_key or tmdb_bearer else None
    with _connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        library = conn.execute("SELECT * FROM libraries WHERE id = ?", (library_id,)).fetchone()
        if not library:
            raise ValueError("المكتبة غير موجودة.")
        root = library["root"]
        if not os.path.isdir(root):
            raise ValueError(f"المجلد غير متاح لهذا الخادم: {root}")
        root = os.path.realpath(root)
        found = added = updated = tmdb_enriched = tmdb_failures = 0
        seen_paths: set[str] = set()
        progress({"status": "running", "phase": "scanning", "found": 0, "processed": 0})

        library_type = str(library["media_type"] or "").lower()
        is_cartoon_library = any(token in library_type for token in ("كرتون", "cartoon", "رسوم"))
        is_series_library = is_cartoon_library or any(token in library_type for token in ("مسلسل", "series", "tv"))
        is_anime_library = any(token in library_type for token in ("أنمي", "انمي", "anime"))

        for full_path, extension in _walk_media(root, library["media_type"]):
            try:
                stat = os.stat(full_path, follow_symlinks=False)
            except OSError:
                continue
            normalized_path = os.path.normcase(os.path.realpath(full_path))
            seen_paths.add(normalized_path)
            found += 1
            mime_type = mimetypes.guess_type(full_path)[0] or "application/octet-stream"
            filename_title, filename_year = title_from_filename(os.path.basename(full_path))
            content_type = _category_type(library["media_type"], extension)
            collection_key = collection_title = collection_path = None
            if extension in AUDIO_EXTENSIONS:
                media_directory = os.path.dirname(full_path)
                relative_directory = os.path.relpath(media_directory, root)
                collection_path = "" if relative_directory == "." else relative_directory.replace(os.sep, "/")
                collection_title = str(library["name"] or os.path.basename(root)) if not collection_path else os.path.basename(media_directory)
                collection_key = hashlib.sha256(
                    f"audio:{library_id}:{os.path.normcase(media_directory)}".encode("utf-8", errors="replace")
                ).hexdigest()[:32]
            parsed_series = parse_series_episode(full_path, root, library_id) if (is_series_library or is_anime_library) and extension in VIDEO_EXTENSIONS else None
            relative_parts = Path(os.path.relpath(full_path, root)).parts
            clear_series_folder = is_series_library and len(relative_parts) == 2
            series_info = parsed_series if parsed_series and (
                parsed_series["has_episode_marker"] or parsed_series["has_season_folder"] or clear_series_folder
            ) else None
            if series_info:
                content_type = ("أنمي" if is_anime_library and not is_series_library
                                else "مسلسلات الكرتون" if is_cartoon_library else "مسلسل")
            now = datetime.now().isoformat(timespec="seconds")
            old = conn.execute(
                """SELECT id,title,year,file_size,source_mtime,description,poster,country,duration,
                          tmdb_id,tmdb_media_type,tmdb_collection_id,tmdb_collection_name,tmdb_collection_poster,
                          tmdb_rating,tmdb_vote_count,age_rating,backdrop,original_title,
                          cast_json,crew_json,genres_json,tmdb_updated_at,series_key,series_title,
                          season_number,episode_number,episode_title
                   FROM content_items WHERE library_id=? AND file_abs_path=? ORDER BY id LIMIT 1""",
                (library_id, full_path),
            ).fetchone()

            metadata = None
            is_video = extension in VIDEO_EXTENSIONS
            tmdb_stale = _tmdb_cache_is_stale(old["tmdb_updated_at"] if old else None)
            missing_metadata = not old or not old["tmdb_id"] or tmdb_stale
            # Minute-by-minute sync should enrich newly discovered files, but
            # must not retry every missing/stale record on every pass and hit
            # TMDb rate limits. Manual scans and explicit refreshes retain the
            # existing missing/stale lookup behavior.
            auto_sync_lookup = missing_metadata and (not auto_sync or old is None)
            should_lookup = bool(tmdb and is_video and (refresh_tmdb or auto_sync_lookup))
            if should_lookup:
                lookup_title = series_info["series_title"] if series_info else filename_title
                lookup_year = filename_year if not series_info else title_from_filename(series_info["series_title"])[1]
                conn.commit()  # Do not hold a SQLite write transaction during network requests.
                progress({"status": "running", "phase": "tmdb", "found": found,
                          "processed": found - 1, "added": added, "updated": updated,
                          "tmdb_enriched": tmdb_enriched})
                prefer_tv = bool(series_info) or is_series_library or is_anime_library
                try:
                    metadata = tmdb.lookup(lookup_title, lookup_year, prefer_tv=prefer_tv,
                                           refresh=refresh_tmdb or tmdb_stale)
                    if metadata:
                        tmdb_enriched += 1
                except TMDBError:
                    tmdb_failures += 1

            if series_info:
                series_title = ((metadata or {}).get("title") or (old["series_title"] if old else None)
                                or series_info["series_title"])
                episode_title = (series_info["episode_title"] or (old["episode_title"] if old else None)
                                 or (f"الحلقة {series_info['episode_number']}" if series_info["episode_number"] else filename_title))
                title = episode_title
                year = (metadata or {}).get("year") or (old["year"] if old else None) or title_from_filename(series_title)[1]
            elif old and old["tmdb_id"]:
                title = old["title"] or filename_title
                year = old["year"] or filename_year
            else:
                title = filename_title
                year = filename_year
            if metadata and not series_info:
                title = metadata.get("title") or title
                year = metadata.get("year") or year

            values = {
                "description": (metadata or {}).get("description") or (old["description"] if old else None),
                "poster": (metadata or {}).get("poster") or (old["poster"] if old else None),
                "backdrop": (metadata or {}).get("backdrop") or (old["backdrop"] if old else None),
                "country": (metadata or {}).get("country") or (old["country"] if old else None),
                "duration": (metadata or {}).get("duration") or (old["duration"] if old else None),
                "tmdb_id": (metadata or {}).get("tmdb_id") or (old["tmdb_id"] if old else None),
                "tmdb_media_type": (metadata or {}).get("tmdb_media_type") or (old["tmdb_media_type"] if old else None),
                "tmdb_collection_id": ((metadata or {}).get("tmdb_collection_id") if metadata is not None
                                        else (old["tmdb_collection_id"] if old else None)),
                "tmdb_collection_name": ((metadata or {}).get("tmdb_collection_name") if metadata is not None
                                         else (old["tmdb_collection_name"] if old else None)),
                "tmdb_collection_poster": ((metadata or {}).get("tmdb_collection_poster") if metadata is not None
                                           else (old["tmdb_collection_poster"] if old else None)),
                "tmdb_rating": (metadata or {}).get("tmdb_rating") if (metadata or {}).get("tmdb_rating") is not None else (old["tmdb_rating"] if old else None),
                "tmdb_vote_count": (metadata or {}).get("tmdb_vote_count") or (old["tmdb_vote_count"] if old else None),
                "age_rating": (metadata or {}).get("age_rating") or (old["age_rating"] if old else None),
                "original_title": (metadata or {}).get("original_title") or (old["original_title"] if old else None),
                "cast_json": (metadata or {}).get("cast_json") or (old["cast_json"] if old else None) or "[]",
                "crew_json": (metadata or {}).get("crew_json") or (old["crew_json"] if old else None) or "[]",
                "genres_json": (metadata or {}).get("genres_json") or (old["genres_json"] if old else None) or "[]",
                "tmdb_updated_at": (metadata or {}).get("tmdb_updated_at") or (now if metadata else (old["tmdb_updated_at"] if old else None)),
                "series_key": series_info["series_key"] if series_info else None,
                "series_title": ((metadata or {}).get("title") or series_info["series_title"]) if series_info else None,
                "season_number": series_info["season_number"] if series_info else None,
                "episode_number": series_info["episode_number"] if series_info else None,
                "episode_title": (series_info["episode_title"] or (old["episode_title"] if old else None)
                                  or (f"الحلقة {series_info['episode_number']}" if series_info and series_info["episode_number"] else filename_title)) if series_info else None,
            }

            if old:
                conn.execute(
                    """UPDATE content_items SET title=?,type=?,year=?,subcategory_id=COALESCE(?,subcategory_id),
                       file_size=?,mime_type=?,source_mtime=?,description=?,poster=?,backdrop=?,country=?,duration=?,
                       tmdb_id=?,tmdb_media_type=?,tmdb_collection_id=?,tmdb_collection_name=?,tmdb_collection_poster=?,
                       tmdb_rating=?,tmdb_vote_count=?,age_rating=?,original_title=?,
                       cast_json=?,crew_json=?,genres_json=?,tmdb_updated_at=?,series_key=?,series_title=?,
                       season_number=?,episode_number=?,episode_title=?,collection_key=?,collection_title=?,collection_path=? WHERE id=?""",
                    (title, content_type, year, library["subcategory_id"], stat.st_size, mime_type, stat.st_mtime,
                     values["description"], values["poster"], values["backdrop"], values["country"], values["duration"],
                     values["tmdb_id"], values["tmdb_media_type"], values["tmdb_collection_id"],
                     values["tmdb_collection_name"], values["tmdb_collection_poster"], values["tmdb_rating"],
                     values["tmdb_vote_count"], values["age_rating"],
                     values["original_title"], values["cast_json"], values["crew_json"], values["genres_json"],
                     values["tmdb_updated_at"], values["series_key"], values["series_title"],
                     values["season_number"], values["episode_number"], values["episode_title"],
                     collection_key, collection_title, collection_path, old["id"]),
                )
                updated += 1
            else:
                columns = (
                    "title", "type", "year", "subcategory_id", "uploaded_at", "added_at", "file_size",
                    "mime_type", "file_abs_path", "library_id", "source_mtime", "views", "likes",
                    "ratings_count", "ratings_sum", "comments_json", "description", "poster", "backdrop", "country",
                    "duration", "tmdb_id", "tmdb_media_type", "tmdb_collection_id", "tmdb_collection_name",
                    "tmdb_collection_poster", "tmdb_rating", "tmdb_vote_count", "age_rating",
                    "original_title", "cast_json", "crew_json", "genres_json", "tmdb_updated_at", "series_key",
                    "series_title", "season_number", "episode_number", "episode_title",
                    "collection_key", "collection_title", "collection_path",
                )
                row_values = (
                    title, content_type, year, library["subcategory_id"], now, now, stat.st_size, mime_type,
                    full_path, library_id, stat.st_mtime, 0, 0, 0, 0, "[]", values["description"],
                    values["poster"], values["backdrop"], values["country"], values["duration"], values["tmdb_id"],
                    values["tmdb_media_type"], values["tmdb_collection_id"], values["tmdb_collection_name"],
                    values["tmdb_collection_poster"], values["tmdb_rating"], values["tmdb_vote_count"], values["age_rating"],
                    values["original_title"], values["cast_json"], values["crew_json"], values["genres_json"],
                    values["tmdb_updated_at"], values["series_key"], values["series_title"],
                    values["season_number"], values["episode_number"], values["episode_title"],
                    collection_key, collection_title, collection_path,
                )
                placeholders = ",".join("?" for _ in columns)
                conn.execute(f"INSERT INTO content_items ({','.join(columns)}) VALUES ({placeholders})", row_values)
                added += 1

            if found % 25 == 0:
                conn.commit()
            progress({"status": "running", "phase": "scanning", "found": found, "processed": found,
                      "added": added, "updated": updated, "tmdb_enriched": tmdb_enriched,
                      "tmdb_failures": tmdb_failures})

        conn.execute("CREATE TEMP TABLE scan_seen(path TEXT PRIMARY KEY)")
        conn.executemany("INSERT OR IGNORE INTO scan_seen(path) VALUES(?)", ((p,) for p in seen_paths))
        before = conn.total_changes
        conn.execute(
            """DELETE FROM content_items
               WHERE library_id=? AND file_abs_path IS NOT NULL
                 AND lower(file_abs_path) NOT IN (SELECT lower(path) FROM scan_seen)""",
            (library_id,),
        )
        removed = conn.total_changes - before
        now = datetime.now().isoformat(timespec="seconds")
        conn.execute("UPDATE libraries SET last_scanned_at=?,item_count=? WHERE id=?", (now, found, library_id))
        conn.commit()
    result = {"status": "completed", "phase": "done", "found": found, "processed": found,
              "added": added, "updated": updated, "removed": removed,
              "tmdb_enriched": tmdb_enriched, "tmdb_failures": tmdb_failures, "finished_at": now}
    progress(result)
    return result


def get_library_media_path(db_path: str, content_id: int) -> tuple[str, str] | None:
    """Resolve a media source path only when confined to its enabled library root."""
    with _connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            """SELECT ci.file_abs_path, ci.mime_type, l.root, l.enabled
               FROM content_items ci JOIN libraries l ON l.id=ci.library_id
               WHERE ci.id=?""", (content_id,),
        ).fetchone()
    if not row or not row["enabled"] or not row["file_abs_path"]:
        return None
    path = os.path.realpath(row["file_abs_path"])
    root = os.path.realpath(row["root"])
    if not is_within_root(path, root) or not os.path.isfile(path):
        return None
    return path, row["mime_type"] or mimetypes.guess_type(path)[0] or "application/octet-stream"


_SUBTITLE_LANGUAGE_RE = re.compile(r"[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})*")
_SUBTITLE_LABELS = {
    "ar": "العربية", "en": "English", "fr": "Français", "es": "Español",
    "de": "Deutsch", "it": "Italiano", "pt": "Português", "ja": "日本語",
    "ko": "한국어", "zh": "中文", "ru": "Русский", "tr": "Türkçe",
    "hi": "हिन्दी", "ur": "اردو", "fa": "فارسی",
}


def _safe_library_file(path: str, root: str) -> bool:
    """Require a regular file lexically inside root with no symlink path components."""
    if not path or not root:
        return False
    absolute_root = os.path.abspath(root)
    absolute_path = os.path.abspath(path)
    if not is_within_root(absolute_path, absolute_root):
        return False
    try:
        relative = os.path.relpath(absolute_path, absolute_root)
        current = absolute_root
        for component in relative.split(os.sep):
            if component in ("", ".", ".."):
                return False
            current = os.path.join(current, component)
            if os.path.islink(current):
                return False
        return os.path.isfile(absolute_path) and os.path.realpath(absolute_path) == absolute_path
    except (OSError, ValueError):
        return False


def _read_webvtt_signature(path: str) -> bool:
    """Accept an optional UTF-8 BOM and require the file to start with WEBVTT."""
    try:
        with open(path, "rb") as subtitle:
            prefix = subtitle.read(3 + 6)
        if prefix.startswith(b"\xef\xbb\xbf"):
            prefix = prefix[3:]
        return prefix.startswith(b"WEBVTT")
    except OSError:
        return False


def get_library_subtitles(db_path: str, content_id: int) -> list[dict] | None:
    """Find adjacent WebVTT tracks for an enabled library video; None means invalid video."""
    with _connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            """SELECT ci.file_abs_path, l.root, l.enabled
               FROM content_items ci JOIN libraries l ON l.id=ci.library_id
               WHERE ci.id=?""", (content_id,),
        ).fetchone()
    if not row or not row["enabled"] or not row["file_abs_path"]:
        return None
    video_path = os.path.abspath(str(row["file_abs_path"]))
    root = os.path.realpath(str(row["root"] or ""))
    if (os.path.splitext(video_path)[1].lower() not in VIDEO_EXTENSIONS or
            not _safe_library_file(video_path, root)):
        return None

    folder = os.path.dirname(video_path)
    stem = os.path.basename(video_path)[:-len(os.path.splitext(video_path)[1])]
    try:
        names = os.listdir(folder)
    except OSError:
        return []

    candidates: list[tuple[str, str | None]] = []
    for name in names:
        if name.casefold() == f"{stem}.vtt".casefold():
            candidates.append((name, None))
            continue
        prefix = f"{stem}."
        folded_name = name.casefold()
        if not folded_name.startswith(prefix.casefold()) or not folded_name.endswith(".vtt"):
            continue
        language = name[len(prefix):-4]
        if _SUBTITLE_LANGUAGE_RE.fullmatch(language):
            candidates.append((name, language))

    tracks = []
    seen_languages: set[str] = set()
    for name, raw_language in sorted(candidates, key=lambda entry: (entry[1] is not None, (entry[1] or "").casefold(), entry[0])):
        subtitle_path = os.path.join(folder, name)
        if not _safe_library_file(subtitle_path, root) or not _read_webvtt_signature(subtitle_path):
            continue
        if raw_language is None:
            language = "und"
            label = "ترجمة عامة"
            key_material = "default"
        else:
            language = raw_language.replace("_", "-").lower()
            if language in seen_languages:
                continue
            seen_languages.add(language)
            primary = language.split("-", 1)[0]
            label = _SUBTITLE_LABELS.get(primary, language.upper())
            key_material = language
        key = hashlib.sha256(key_material.encode("utf-8")).hexdigest()
        tracks.append({"key": key, "path": subtitle_path, "language": language, "label": label,
                       "is_default": raw_language is None})
    return tracks


def get_library_subtitle_path(db_path: str, content_id: int, track_key: str) -> str | None:
    """Resolve one opaque sidecar track key and repeat all confinement checks."""
    if not re.fullmatch(r"[a-f0-9]{64}", str(track_key or "")):
        return None
    tracks = get_library_subtitles(db_path, content_id)
    if tracks is None:
        return None
    track = next((entry for entry in tracks if entry["key"] == track_key), None)
    if not track:
        return None
    with _connect(db_path) as conn:
        row = conn.execute(
            """SELECT l.root FROM content_items ci JOIN libraries l ON l.id=ci.library_id
               WHERE ci.id=? AND l.enabled=1""", (content_id,),
        ).fetchone()
    root = os.path.realpath(str(row[0] or "")) if row else ""
    if not _safe_library_file(track["path"], root) or not _read_webvtt_signature(track["path"]):
        return None
    return track["path"]
