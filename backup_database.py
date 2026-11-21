from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from runtime_paths import APP_HOME

ROOT = APP_HOME
try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except ImportError:
    pass

BACKUP_LOCK = threading.RLock()
SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")


def database_path() -> Path:
    configured = os.environ.get("MARZOUQIFLIX_DB_PATH", "data/library.db")
    path = Path(configured)
    return path if path.is_absolute() else ROOT / path


def retention_count() -> int:
    try:
        value = int(os.environ.get("MARZOUQIFLIX_BACKUP_KEEP", "30"))
    except ValueError as exc:
        raise ValueError("MARZOUQIFLIX_BACKUP_KEEP must be a positive integer") from exc
    if value < 1 or value > 1000:
        raise ValueError("MARZOUQIFLIX_BACKUP_KEEP must be between 1 and 1000")
    return value


def check_database_integrity(path: str | Path) -> tuple[bool, list[str]]:
    """Read-only integrity check; never repairs or writes to the source file."""
    target = Path(path)
    uri = target.resolve().as_uri() + "?mode=ro"
    try:
        connection = sqlite3.connect(uri, uri=True, timeout=30)
        try:
            result = [str(row[0]) for row in connection.execute("PRAGMA integrity_check")]
        finally:
            connection.close()
        return result == ["ok"], result[:30]
    except (sqlite3.Error, OSError, ValueError) as exc:
        return False, [f"{type(exc).__name__}: {exc}"]


def _copy_database_bundle(source: Path, destination_dir: Path) -> list[Path]:
    destination_dir.mkdir(parents=True, exist_ok=True)
    copied = []
    for candidate in (source, *(Path(str(source) + suffix) for suffix in SIDECAR_SUFFIXES)):
        if candidate.is_file():
            target = destination_dir / candidate.name
            shutil.copy2(candidate, target)
            copied.append(target)
    return copied


def _append_log(log_path: Path, message: str) -> None:
    stamp = datetime.now().astimezone().isoformat(timespec="seconds")
    with log_path.open("a", encoding="utf-8") as log:
        log.write(f"[{stamp}] {message}\n")


def create_database_backup(
    database: str | Path,
    *,
    reason: str = "manual",
    keep: int = 30,
) -> Path:
    """Create a transactionally consistent SQLite backup and verify it before publishing."""
    database = Path(database).resolve()
    reasons = {"scheduled", "new-content", "manual"}
    if reason not in reasons:
        raise ValueError("Unsupported database backup reason")
    if isinstance(keep, bool) or not isinstance(keep, int) or keep < 1 or keep > 1000:
        raise ValueError("Backup retention must be between 1 and 1000")
    if not database.is_file():
        raise FileNotFoundError(f"Database file not found: {database}")

    backup_dir = database.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    prefix = f"library-auto-{reason}" if reason != "manual" else "library-manual"
    final_path = backup_dir / f"{prefix}-{stamp}.sqlite3"
    temporary_path = backup_dir / f".{prefix}-{stamp}.tmp"
    log_path = ROOT / "logs" / "automatic-backup.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)

    with BACKUP_LOCK:
        source = target = None
        try:
            # SQLite's online backup API includes committed WAL data and provides a
            # consistent snapshot while the application is serving requests.
            source = sqlite3.connect(str(database), timeout=60)
            target = sqlite3.connect(str(temporary_path), timeout=60)
            source.backup(target, pages=256, sleep=0.25)
            target.commit()
            result = [str(row[0]) for row in target.execute("PRAGMA integrity_check")]
            if result != ["ok"]:
                raise sqlite3.DatabaseError("Backup integrity check failed: " + " | ".join(result[:20]))
            target.close()
            target = None
            source.close()
            source = None
            if not temporary_path.is_file() or temporary_path.stat().st_size == 0:
                raise OSError("SQLite produced an empty backup file")
            os.replace(temporary_path, final_path)

            if reason != "manual":
                automatic = sorted(
                    backup_dir.glob("library-auto-*.sqlite3"),
                    key=lambda item: item.stat().st_mtime,
                    reverse=True,
                )
                for expired in automatic[keep:]:
                    try:
                        expired.unlink()
                    except OSError as exc:
                        try:
                            _append_log(log_path, f"WARNING could not remove {expired.name}: {exc}")
                        except OSError:
                            pass
            try:
                _append_log(log_path, f"SUCCESS reason={reason} path={final_path} integrity=ok")
            except OSError:
                pass
            return final_path
        except Exception:
            if target is not None:
                try:
                    target.close()
                except Exception:
                    pass
            if source is not None:
                try:
                    source.close()
                except Exception:
                    pass
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise


def restore_database_backup(database: str | Path, backup: str | Path) -> Path:
    """Restore a verified backup atomically, first preserving the current DB and sidecars."""
    database = Path(database).resolve()
    backup = Path(backup).resolve()
    allowed_dir = (database.parent / "backups").resolve()
    if backup.parent != allowed_dir or not backup.name.startswith("library-") or backup.suffix.lower() != ".sqlite3":
        raise ValueError("The selected backup is outside the permitted backup directory")
    if not backup.is_file():
        raise FileNotFoundError("The selected backup does not exist")
    valid, details = check_database_integrity(backup)
    if not valid:
        raise sqlite3.DatabaseError("Selected backup failed integrity_check: " + "; ".join(details))

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    preservation_dir = database.parent / f"database-before-restore-{stamp}"
    current_dir = preservation_dir / "current"
    staged = database.parent / f".{database.name}.restore-{stamp}.tmp"
    preservation_dir.mkdir(parents=True, exist_ok=False)
    try:
        _copy_database_bundle(database, current_dir)
        shutil.copy2(backup, staged)
        staged_ok, staged_details = check_database_integrity(staged)
        if not staged_ok:
            raise sqlite3.DatabaseError("Staged backup failed integrity_check: " + "; ".join(staged_details))

        # The old sidecars are preserved above and must not be paired with a new DB.
        for suffix in SIDECAR_SUFFIXES:
            sidecar = Path(str(database) + suffix)
            if sidecar.exists():
                sidecar.unlink()
        replace_error = None
        published = False
        for attempt in range(12):
            try:
                os.replace(staged, database)
                replace_error = None
                published = True
                break
            except OSError as exc:
                # Windows can report an open SQLite handle as either
                # PermissionError or a generic OSError with sharing-violation
                # winerror codes. Retry briefly before giving up.
                winerror = getattr(exc, 'winerror', None)
                if not isinstance(exc, PermissionError) and winerror not in {32, 33}:
                    raise
                replace_error = exc
                if attempt == 11:
                    # The running Flask process may keep library.db open on
                    # Windows, which blocks rename/delete even though SQLite
                    # permits writing the existing file. Publish the verified
                    # snapshot in place as a safe fallback; the current DB was
                    # already preserved above for rollback/recovery.
                    if os.name == 'nt':
                        shutil.copyfile(staged, database)
                        published = True
                        break
                    raise
                time.sleep(0.5)
        if not published and replace_error is not None:
            raise replace_error
        restored_ok, restored_details = check_database_integrity(database)
        if not restored_ok:
            failed_restore = preservation_dir / "failed-restored-database.sqlite3"
            try:
                shutil.copy2(database, failed_restore)
            except OSError:
                pass
            old_main = current_dir / database.name
            if old_main.is_file():
                rollback = database.parent / f".{database.name}.rollback-{stamp}.tmp"
                shutil.copy2(old_main, rollback)
                os.replace(rollback, database)
                for suffix in SIDECAR_SUFFIXES:
                    saved_sidecar = current_dir / (database.name + suffix)
                    if saved_sidecar.is_file():
                        shutil.copy2(saved_sidecar, Path(str(database) + suffix))
            raise sqlite3.DatabaseError("Restored database failed integrity_check: " + "; ".join(restored_details))
        return preservation_dir
    except Exception:
        try:
            staged.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def main() -> int:
    database = database_path()
    try:
        keep = retention_count()
        backup = create_database_backup(database, reason="scheduled", keep=keep)
    except Exception as exc:
        print("فشل إنشاء النسخة الاحتياطية أو اجتياز فحص سلامتها.")
        print(f"التفاصيل: {type(exc).__name__}: {exc}")
        print("لم تُحذف النسخ السابقة ولم يتم استبدال قاعدة البيانات الأصلية.")
        return 1
    backup_dir = database.resolve().parent / "backups"
    retained = len(list(backup_dir.glob("library-auto-*.sqlite3")))
    print(f"نجح النسخ الاحتياطي وفحص السلامة: {backup}")
    print(f"عدد النسخ التلقائية المحتفظ بها: {retained}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
