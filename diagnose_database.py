from __future__ import annotations

import os
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except ImportError:
    pass


def db_location() -> Path:
    raw = os.environ.get("MARZOUQIFLIX_DB_PATH", "data/library.db")
    path = Path(raw)
    return path if path.is_absolute() else ROOT / path


def sqlite_integrity(path: Path) -> tuple[str, list[str]]:
    """Run a read-only SQLite integrity check against a snapshot file."""
    uri = path.resolve().as_uri() + "?mode=ro"
    try:
        connection = sqlite3.connect(uri, uri=True, timeout=10)
        try:
            rows = [str(row[0]) for row in connection.execute("PRAGMA integrity_check")]
        finally:
            connection.close()
        if rows == ["ok"]:
            return "سليمة", rows
        return "تحتاج استعادة/فحص", rows[:30]
    except (sqlite3.Error, OSError, ValueError) as exc:
        return "تعذر الفحص", [f"{type(exc).__name__}: {exc}"]


def copy_sqlite_bundle(source: Path, destination: Path) -> list[Path]:
    copied = []
    for candidate in (
        source,
        Path(str(source) + "-wal"),
        Path(str(source) + "-shm"),
        Path(str(source) + "-journal"),
    ):
        if candidate.is_file():
            target = destination / candidate.name
            shutil.copy2(candidate, target)
            copied.append(target)
    return copied


def main() -> int:
    database = db_location()
    if not database.is_file():
        print(f"لم يُعثر على قاعدة البيانات: {database}")
        print("إذا ضبطت MARZOUQIFLIX_DB_PATH في .env، تأكد أن هذا هو مجلد المشروع الصحيح.")
        return 1

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    snapshot_dir = database.parent / f"database-recovery-snapshot-{stamp}"
    snapshot_dir.mkdir(parents=True, exist_ok=False)
    report_lines = [
        "MarzouqiFlix SQLite diagnostic",
        f"Database path: {database}",
        f"Snapshot directory: {snapshot_dir}",
        "Source files were only copied; this tool does not modify or restore the original database.",
        "",
        "Current database snapshot:",
    ]

    try:
        current_snapshot_dir = snapshot_dir / "current"
        current_snapshot_dir.mkdir()
        current_copies = copy_sqlite_bundle(database, current_snapshot_dir)
    except OSError as exc:
        report_lines.append(f"Could not copy current database and sidecars: {type(exc).__name__}: {exc}")
        report = snapshot_dir / "diagnostic-report.txt"
        report.write_text("\n".join(report_lines) + "\n", encoding="utf-8")
        print("تعذر نسخ القاعدة؛ لم يجرِ فحصها. تأكد من إيقاف التطبيق ثم أعد المحاولة.")
        print(f"التقرير: {report}")
        return 2

    if not current_copies:
        report_lines.append("No database files were copied.")
    else:
        current_main = snapshot_dir / "current" / database.name
        status, details = sqlite_integrity(current_main)
        report_lines.append(f"Status: {status}")
        report_lines.extend(f"  {line}" for line in details)
        report_lines.append("Copied files: " + ", ".join(path.name for path in current_copies))

    backup_dir = database.parent / "backups"
    backup_files = []
    if backup_dir.is_dir():
        backup_files = sorted(
            (path for path in backup_dir.iterdir()
             if path.is_file() and path.suffix.lower() in {".sqlite3", ".sqlite", ".db"}),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )

    report_lines.extend(["", f"Existing backup files found: {len(backup_files)}"])
    if backup_files:
        backup_snapshot_dir = snapshot_dir / "existing_backups"
        backup_snapshot_dir.mkdir()
        for backup in backup_files:
            copies = copy_sqlite_bundle(backup, backup_snapshot_dir)
            snapshot_copy = backup_snapshot_dir / backup.name
            if snapshot_copy.is_file():
                status, details = sqlite_integrity(snapshot_copy)
                report_lines.append(f"{backup.name}: {status}")
                report_lines.extend(f"  {line}" for line in details)
            else:
                report_lines.append(f"{backup.name}: تعذر إنشاء نسخة منها")
            if copies:
                report_lines.append("  copied: " + ", ".join(path.name for path in copies))
    else:
        report_lines.append("No recognized SQLite backups were found beside the database.")

    report = snapshot_dir / "diagnostic-report.txt"
    report.write_text("\n".join(report_lines) + "\n", encoding="utf-8")
    print(f"اكتمل التشخيص دون تعديل قاعدة البيانات الأصلية.\nالتقرير: {report}\nالنسخة المحفوظة: {snapshot_dir}")
    print("أرسل محتوى diagnostic-report.txt فقط؛ لا ترسل ملفات قاعدة البيانات أو ملفات WAL/SHM.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
