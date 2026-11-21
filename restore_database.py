from __future__ import annotations

from pathlib import Path

from backup_database import check_database_integrity, database_path, restore_database_backup


def main() -> int:
    database = database_path()
    backup_dir = database.resolve().parent / "backups"
    if not backup_dir.is_dir():
        print(f"لم يُعثر على مجلد النسخ الاحتياطية: {backup_dir}")
        return 2

    print("تأكد من إيقاف MarzouqiFlix وعدم تشغيل أي عملية تستخدم قاعدة البيانات.")
    if input("اكتب STOPPED للمتابعة: ").strip() != "STOPPED":
        print("أُلغيت العملية دون تغيير الملفات.")
        return 1

    candidates = sorted(
        (path for path in backup_dir.glob("library-*.sqlite3") if path.is_file()),
        key=lambda item: item.stat().st_mtime,
        reverse=True,
    )
    valid_backups = []
    print("\nفحص النسخ الاحتياطية (قد يستغرق وقتًا إذا كانت القاعدة كبيرة)...")
    for candidate in candidates:
        valid, details = check_database_integrity(candidate)
        if valid:
            valid_backups.append(candidate)
            print(f"{len(valid_backups)}. سليمة — {candidate.name}")
        else:
            print(f"تُستبعد نسخة غير سليمة: {candidate.name} — {'; '.join(details)}")

    if not valid_backups:
        print("لم توجد نسخة اجتازت PRAGMA integrity_check؛ لم يتم تعديل قاعدة البيانات.")
        return 3

    try:
        choice = int(input("\nاكتب رقم النسخة المراد استعادتها: ").strip())
        if choice < 1 or choice > len(valid_backups):
            raise ValueError
    except ValueError:
        print("اختيار غير صالح؛ لم يتم تعديل أي ملف.")
        return 1

    selected = valid_backups[choice - 1]
    print(f"النسخة المحددة: {selected.name}")
    if input("للتأكيد النهائي، اكتب RESTORE: ").strip() != "RESTORE":
        print("أُلغيت العملية دون تغيير الملفات.")
        return 1

    try:
        preservation_dir = restore_database_backup(database, selected)
    except Exception as exc:
        print(f"تعذر إكمال الاستعادة: {type(exc).__name__}: {exc}")
        print("احتُفظ بالنسخة المختارة وبأي نسخة أمكن حفظها من القاعدة الحالية.")
        return 4
    print("تمت الاستعادة واجتازت قاعدة البيانات فحص السلامة: ok")
    print(f"النسخة المستخدمة: {selected.name}")
    print(f"حُفظت القاعدة السابقة وملفاتها إن وجدت في: {preservation_dir}")
    print("يمكنك الآن تشغيل start_app.bat.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
