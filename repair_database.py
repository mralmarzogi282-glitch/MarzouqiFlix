from __future__ import annotations

import os
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def database_path() -> Path:
    configured = os.environ.get("MARZOUQIFLIX_DB_PATH", "data/library.db")
    path = Path(configured)
    return path if path.is_absolute() else ROOT / path


def integrity(path: Path) -> list[str]:
    uri = path.resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=60) as connection:
        return [str(row[0]) for row in connection.execute("PRAGMA integrity_check")]


def rebuild_database(source: Path) -> tuple[Path, Path]:
    source = source.resolve()
    if not source.is_file():
        raise FileNotFoundError(f"لم يُعثر على قاعدة البيانات: {source}")
    if integrity(source) == ["ok"]:
        raise RuntimeError("قاعدة البيانات سليمة بالفعل؛ لم يُجرَ أي تعديل.")

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    temporary = source.with_name(f".{source.name}.rebuilt-{stamp}.tmp")
    preserved = source.with_name(f"{source.name}.malformed-{stamp}")
    reader = sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True, timeout=60)
    writer = sqlite3.connect(temporary, timeout=60)
    try:
        # iterdump includes the FTS5 shadow tables but Python's sqlite3 dump does
        # not reliably emit the virtual-table DDL. Skip the derived FTS data and
        # rebuild it from the authoritative content_items rows below.
        for statement in reader.iterdump():
            if statement.startswith(("BEGIN", "COMMIT")):
                continue
            if "content_items_fts" in statement.lower() and not statement.startswith("CREATE TRIGGER"):
                continue
            writer.execute(statement)
        writer.execute(
            "CREATE VIRTUAL TABLE content_items_fts USING fts5("
            "title, original_title, series_title, description, cast_json, crew_json, "
            "genres_json, year, content='content_items', content_rowid='id', "
            "tokenize='unicode61 remove_diacritics 0')"
        )
        writer.execute("INSERT INTO content_items_fts(content_items_fts) VALUES('rebuild')")
        writer.commit()
    finally:
        reader.close()
        writer.close()

    try:
        if integrity(temporary) != ["ok"]:
            raise sqlite3.DatabaseError("فشل فحص قاعدة البيانات المُعاد بناؤها.")
        shutil.copy2(source, preserved)
        os.replace(temporary, source)
        if integrity(source) != ["ok"]:
            raise sqlite3.DatabaseError("فشل الفحص بعد استبدال قاعدة البيانات.")
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return source, preserved


if __name__ == "__main__":
    database = database_path()
    try:
        repaired, preserved = rebuild_database(database)
    except Exception as exc:
        print(f"فشل إصلاح قاعدة البيانات: {type(exc).__name__}: {exc}")
        raise SystemExit(1)
    print(f"تم إصلاح قاعدة البيانات وفحصها: {repaired}")
    print(f"تم حفظ الأصل التالف دون تعديل: {preserved}")
    print("أعد تشغيل التطبيق ثم أنشئ نسخة احتياطية يدوية من لوحة الإدارة.")
