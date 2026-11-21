"""فهرسة مجلد محلي في قاعدة MarzouqiFlix نفسها، من دون رفع أو نسخ ملفات."""
import argparse
import json
import os
import sqlite3
import sys

os.environ.setdefault('PYTHONIOENCODING', 'utf-8')
os.environ.setdefault('PYTHONUTF8', '1')
try:
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    if hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

from app import DB_PATH, POSTERS_FOLDER, get_tmdb_credentials
from library_service import normalize_existing_root, scan_library

MEDIA_TYPES = ("أفلام", "مسلسلات", "أنمي", "صوتيات", "كتب", "صور", "كل الوسائط")


def main():
    parser = argparse.ArgumentParser(description="فهرسة ملفات محلية في مكتبة MarzouqiFlix")
    parser.add_argument("--root", required=True, help="مسار مجلد الوسائط على جهاز الخادم")
    parser.add_argument("--name", default="مكتبة محلية", help="اسم المكتبة المعروض")
    parser.add_argument("--type", choices=MEDIA_TYPES, default="أفلام", dest="media_type", help="نوع الملفات التي يفحصها المجلد")
    parser.add_argument("--subcategory", type=int, help="معرف القسم الفرعي الاختياري")
    parser.add_argument("--refresh-tmdb", action="store_true", help="إعادة طلب بيانات TMDb لكل ملف فيديو")
    args = parser.parse_args()

    root = normalize_existing_root(args.root)
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute("SELECT id FROM libraries WHERE root=?", (root,)).fetchone()
        if row:
            library_id = row[0]
        else:
            cursor = conn.execute(
                "INSERT INTO libraries(name,root,media_type,subcategory_id,created_at) VALUES(?,?,?,?,datetime('now'))",
                (args.name, root, args.media_type, args.subcategory),
            )
            library_id = cursor.lastrowid
        conn.commit()

    tmdb_api_key, tmdb_bearer = get_tmdb_credentials()
    result = scan_library(DB_PATH, library_id, tmdb_api_key=tmdb_api_key,
                          tmdb_bearer=tmdb_bearer, posters_dir=POSTERS_FOLDER,
                          refresh_tmdb=args.refresh_tmdb)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
