from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import threading
import time
import json
import hashlib
import re
import uuid
from datetime import datetime
from pathlib import Path
from runtime_paths import APP_HOME, get_database_path, get_backup_directory

ROOT = APP_HOME
try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except ImportError:
    pass

BACKUP_LOCK = threading.RLock()
SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")
RESTORE_STATES = {"snapshot_prepared", "publication_in_progress", "completed"}



def database_path() -> Path:
    return get_database_path()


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


def _create_online_snapshot(source: Path, snapshot: Path) -> None:
    """Create a transactionally consistent SQLite snapshot using the backup API."""
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    source_connection = target_connection = None
    try:
        source_connection = sqlite3.connect(str(source), timeout=60)
        target_connection = sqlite3.connect(str(snapshot), timeout=60)
        target_connection.execute("PRAGMA synchronous=FULL")
        source_connection.backup(target_connection, pages=256, sleep=0.25)
        target_connection.commit()
        result = [str(row[0]) for row in target_connection.execute("PRAGMA integrity_check")]
        if result != ["ok"]:
            raise sqlite3.DatabaseError("Recovery snapshot failed integrity_check: " + " | ".join(result[:20]))
    finally:
        if target_connection is not None:
            target_connection.close()
        if source_connection is not None:
            source_connection.close()
        try:
            with snapshot.open("rb") as snapshot_handle:
                os.fsync(snapshot_handle.fileno())
        except (OSError, AttributeError):
            pass


def _remove_sidecars(database: Path) -> None:
    for suffix in SIDECAR_SUFFIXES:
        sidecar = Path(str(database) + suffix)
        if sidecar.exists():
            sidecar.unlink()


def get_restore_journal_path(database: str | Path) -> Path:
    database = Path(database).resolve()
    return get_backup_directory(database) / f".{database.name}.restore-journal.json"


def _journal_sync_write(journal: Path, payload: dict) -> None:
    journal.parent.mkdir(parents=True, exist_ok=True)
    temporary = journal.with_name(journal.name + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, journal)
    try:
        directory_fd = os.open(str(journal.parent), os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except (OSError, AttributeError):
        pass


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_restore_journal(database: Path, journal: dict) -> tuple[Path, Path]:
    if not isinstance(journal, dict):
        raise sqlite3.DatabaseError("Restore journal root is invalid")
    if journal.get("version") != 1:
        raise sqlite3.DatabaseError("Restore journal version is unsupported")
    if journal.get("state") not in RESTORE_STATES:
        raise sqlite3.DatabaseError("Restore journal state is invalid")
    restore_id = journal.get("restore_id")
    snapshot_sha256 = journal.get("snapshot_sha256")
    if not isinstance(restore_id, str) or re.fullmatch(r"[0-9a-f]{32}", restore_id) is None:
        raise sqlite3.DatabaseError("Restore journal restore_id is invalid")
    if not isinstance(snapshot_sha256, str) or re.fullmatch(r"[0-9a-f]{64}", snapshot_sha256) is None:
        raise sqlite3.DatabaseError("Restore journal snapshot identity is invalid")

    allowed_database = database.resolve()
    allowed_backup_dir = get_backup_directory(database).resolve()
    try:
        recorded_database = Path(str(journal["database"])).resolve()
        recorded_snapshot = Path(str(journal["snapshot"])).resolve()
    except (KeyError, TypeError, ValueError, OSError) as exc:
        raise sqlite3.DatabaseError("Restore journal paths are malformed") from exc

    if recorded_database != allowed_database:
        raise sqlite3.DatabaseError("Restore journal database path is outside the expected database")
    if recorded_snapshot.parent != allowed_backup_dir:
        raise sqlite3.DatabaseError("Restore journal snapshot path is outside the backup directory")
    if recorded_database.is_symlink() or recorded_snapshot.is_symlink():
        raise sqlite3.DatabaseError("Restore journal paths may not contain symbolic links")
    expected_name = re.compile(
        re.escape(f".{database.name}.recovery-")
        + r"[0-9]{8}-[0-9]{6}-[0-9]{6}-[0-9a-f]{32}\.sqlite3"
    )
    if expected_name.fullmatch(recorded_snapshot.name) is None:
        raise sqlite3.DatabaseError("Restore journal snapshot filename is unexpected")
    if not recorded_snapshot.name.endswith(f"-{restore_id}.sqlite3"):
        raise sqlite3.DatabaseError("Restore journal restore_id does not match snapshot")
    if not recorded_snapshot.is_file():
        raise sqlite3.DatabaseError("Restore journal recovery snapshot is missing")
    if _sha256_file(recorded_snapshot) != snapshot_sha256:
        raise sqlite3.DatabaseError("Restore journal snapshot SHA-256 identity mismatch")
    return recorded_database, recorded_snapshot


def recover_unfinished_restore(database: str | Path) -> bool:
    """Idempotent startup recovery; returns True if a journal was recovered."""
    database = Path(database).resolve()
    journal = get_restore_journal_path(database)
    if not journal.is_file():
        return False
    if journal.is_symlink():
        raise sqlite3.DatabaseError("Critical restore journal may not be a symbolic link")
    try:
        payload = json.loads(journal.read_text(encoding="utf-8"))
        _database, snapshot = _validate_restore_journal(database, payload)
    except Exception as exc:
        raise sqlite3.DatabaseError(f"Critical restore journal recovery failure: {exc}") from exc

    state = payload.get("state")
    if state == "completed":
        valid, details = check_database_integrity(database)
        if not valid:
            raise sqlite3.DatabaseError("Critical completed restore database failed integrity_check: " + "; ".join(details))
        journal.unlink(missing_ok=True)
        return True

    valid, details = check_database_integrity(snapshot)
    if not valid:
        raise sqlite3.DatabaseError("Critical restore recovery snapshot failed integrity_check: " + "; ".join(details))

    try:
        _recover_original_database(database, snapshot, datetime.now().strftime("%Y%m%d-%H%M%S-%f"), "Startup restore recovery")
    except sqlite3.DatabaseError:
        raise

    valid, details = check_database_integrity(database)
    if not valid:
        raise sqlite3.DatabaseError("Critical recovered database failed integrity_check: " + "; ".join(details))

    journal.unlink(missing_ok=True)
    try:
        directory_fd = os.open(str(journal.parent), os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except (OSError, AttributeError):
        pass
    return True


def _remove_sidecars_with_retry(database: Path) -> None:
    last_error = None
    for attempt in range(12):
        try:
            _remove_sidecars(database)
            return
        except OSError as exc:
            last_error = exc
            winerror = getattr(exc, 'winerror', None)
            if not isinstance(exc, PermissionError) and winerror not in {32, 33}:
                raise
            if attempt < 11:
                time.sleep(0.25)
    raise last_error or OSError("Could not remove SQLite sidecars")


def _recover_original_database(database: Path, snapshot: Path, stamp: str, reason: str) -> None:
    """Restore the verified online snapshot and leave no stale SQLite sidecars."""
    rollback = database.parent / f".{database.name}.recovery-{stamp}.tmp"
    try:
        _remove_sidecars_with_retry(database)
        shutil.copy2(snapshot, rollback)
        valid, details = check_database_integrity(rollback)
        if not valid:
            raise sqlite3.DatabaseError("Recovery snapshot failed integrity_check: " + "; ".join(details))
        last_error = None
        for attempt in range(12):
            try:
                os.replace(rollback, database)
                last_error = None
                break
            except OSError as exc:
                last_error = exc
                winerror = getattr(exc, 'winerror', None)
                if not isinstance(exc, PermissionError) and winerror not in {32, 33}:
                    raise
                if attempt < 11:
                    time.sleep(0.25)
        if last_error is not None:
            raise last_error
        valid, details = check_database_integrity(database)
        if not valid:
            raise sqlite3.DatabaseError("Recovered database failed integrity_check: " + "; ".join(details))
    except Exception as exc:
        try:
            rollback.unlink(missing_ok=True)
        except OSError:
            pass
        raise sqlite3.DatabaseError(
            f"{reason}; original database recovery failed: {type(exc).__name__}: {exc}"
        ) from exc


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

    backup_dir = get_backup_directory(database)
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
                valid_backups = []
                invalid_backups = []
                for candidate in backup_dir.glob("library-auto-*.sqlite3"):
                    valid, _details = check_database_integrity(candidate)
                    (valid_backups if valid else invalid_backups).append(candidate)
                valid_backups.sort(key=lambda item: item.stat().st_mtime, reverse=True)

                # A backup is only retained if it passes integrity.  Never remove
                # the newest valid recovery point, even if keep=1.
                for expired in valid_backups[keep:]:
                    if expired == valid_backups[0]:
                        continue
                    try:
                        expired.unlink()
                    except OSError as exc:
                        try:
                            _append_log(log_path, f"WARNING could not remove {expired.name}: {exc}")
                        except OSError:
                            pass
                for invalid in invalid_backups:
                    try:
                        invalid.unlink()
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
    allowed_dir = get_backup_directory(database).resolve()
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
    restore_id = uuid.uuid4().hex
    snapshot = get_backup_directory(database) / f".{database.name}.recovery-{stamp}-{restore_id}.sqlite3"
    try:
        current_dir.mkdir(parents=True, exist_ok=True)
        _create_online_snapshot(database, snapshot)
        snapshot_valid, snapshot_details = check_database_integrity(snapshot)
        if not snapshot_valid:
            raise sqlite3.DatabaseError("Recovery snapshot failed integrity_check: " + "; ".join(snapshot_details))
        snapshot_sha256 = _sha256_file(snapshot)
        preserved_current = current_dir / database.name
        shutil.copy2(snapshot, preserved_current)
        preserved_ok, preserved_details = check_database_integrity(preserved_current)
        if not preserved_ok:
            raise sqlite3.DatabaseError("Preserved pre-restore database failed integrity_check: " + "; ".join(preserved_details))

        journal = get_restore_journal_path(database)
        _journal_sync_write(journal, {
            "version": 1,
            "state": "snapshot_prepared",
            "database": str(database),
            "snapshot": str(snapshot),
            "restore_id": restore_id,
            "snapshot_sha256": snapshot_sha256,
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        })
        shutil.copy2(backup, staged)
        staged_ok, staged_details = check_database_integrity(staged)
        if not staged_ok:
            raise sqlite3.DatabaseError("Staged backup failed integrity_check: " + "; ".join(staged_details))

        replace_error = None
        published = False
        _journal_sync_write(journal, {
            "version": 1,
            "state": "publication_in_progress",
            "database": str(database),
            "snapshot": str(snapshot),
            "restore_id": restore_id,
            "snapshot_sha256": snapshot_sha256,
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        })

        # Sidecars are cleaned only after the online recovery snapshot and staged
        # backup are both verified.  Sidecar cleanup itself is recoverable.
        try:
            _remove_sidecars(database)
        except OSError as exc:
            try:
                _recover_original_database(database, snapshot, stamp, "Sidecar removal failed")
            except sqlite3.DatabaseError as recovery_exc:
                raise recovery_exc
            raise sqlite3.OperationalError(
                f"Sidecar removal failed; original database was restored safely: {exc}"
            ) from exc

        for attempt in range(12):
            try:
                os.replace(staged, database)
                replace_error = None
                published = True
                break
            except Exception as exc:
                replace_error = exc
                try:
                    _recover_original_database(database, snapshot, stamp, "Database replacement failed")
                except sqlite3.DatabaseError as recovery_exc:
                    raise recovery_exc
                raise replace_error
        if not published and replace_error is not None:
            raise replace_error
        restored_ok, restored_details = check_database_integrity(database)
        if not restored_ok:
            failed_restore = preservation_dir / "failed-restored-database.sqlite3"
            try:
                shutil.copy2(database, failed_restore)
            except OSError:
                pass
            try:
                _recover_original_database(database, snapshot, stamp, "Restored database failed integrity_check")
            except sqlite3.DatabaseError as rollback_error:
                raise sqlite3.DatabaseError(
                    "Restored database failed integrity_check and rollback could not complete: "
                    f"{rollback_error}; restoration details: {'; '.join(restored_details)}"
                ) from rollback_error
            raise sqlite3.DatabaseError("Restored database failed integrity_check; original database restored: " + "; ".join(restored_details))
        _journal_sync_write(journal, {
            "version": 1,
            "state": "completed",
            "database": str(database),
            "snapshot": str(snapshot),
            "restore_id": restore_id,
            "snapshot_sha256": snapshot_sha256,
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        })
        journal.unlink(missing_ok=True)
        try:
            directory_fd = os.open(str(journal.parent), os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except (OSError, AttributeError):
            pass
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
    backup_dir = get_backup_directory(database)
    retained = len(list(backup_dir.glob("library-auto-*.sqlite3")))
    print(f"نجح النسخ الاحتياطي وفحص السلامة: {backup}")
    print(f"عدد النسخ التلقائية المحفوظة: {retained}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
