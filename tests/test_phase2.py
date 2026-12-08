import gc
import os
import sqlite3
import tempfile
import threading
import json
import unittest
from pathlib import Path
from unittest.mock import patch

_ISOLATED_TEMP = tempfile.TemporaryDirectory(prefix='marzouqiflix-phase2-')
os.environ['MARZOUQIFLIX_HOME'] = _ISOLATED_TEMP.name
os.environ['MARZOUQIFLIX_DB_PATH'] = 'fixture/library.db'
os.environ['MARZOUQIFLIX_HLS_DIR'] = 'fixture/hls'
os.environ['MARZOUQIFLIX_BACKUP_DIR'] = 'fixture/backups'

import app as app_module
import hls_service
import runtime_paths
from database_migrations import Migration, MigrationRunner
from backup_database import restore_database_backup


class Phase2PathTests(unittest.TestCase):
    def test_relative_paths_resolve_under_application_home(self):
        os.environ['MARZOUQIFLIX_DB_PATH'] = 'fixture/library.db'
        os.environ['MARZOUQIFLIX_HLS_DIR'] = 'fixture/hls'
        os.environ['MARZOUQIFLIX_BACKUP_DIR'] = 'fixture/backups'
        self.assertEqual(runtime_paths.get_database_path(), runtime_paths.APP_HOME / 'fixture' / 'library.db')
        self.assertEqual(runtime_paths.get_hls_root(), runtime_paths.APP_HOME / 'fixture' / 'hls')
        self.assertEqual(runtime_paths.get_backup_directory(), runtime_paths.APP_HOME / 'fixture' / 'backups')

    def test_absolute_path_remains_absolute(self):
        with tempfile.TemporaryDirectory() as directory:
            absolute = os.path.join(directory, 'database.sqlite3')
            self.assertEqual(runtime_paths.resolve_app_path(absolute), Path(absolute).resolve())

    def test_hls_relative_and_absolute_overrides(self):
        os.environ['MARZOUQIFLIX_DB_PATH'] = 'fixture/library.db'
        os.environ['MARZOUQIFLIX_HLS_DIR'] = 'custom/hls'
        db_path = runtime_paths.get_database_path()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(db_path) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS libraries (id INTEGER PRIMARY KEY, enabled INTEGER, root TEXT)")
            conn.execute("CREATE TABLE IF NOT EXISTS content_items (id INTEGER PRIMARY KEY, library_id INTEGER, file_abs_path TEXT, mime_type TEXT)")
        self.assertEqual(hls_service.get_hls_status(1, db_path=db_path, hls_root='relative/hls')['status'], 'unavailable')
        self.assertEqual(runtime_paths.get_hls_root(), runtime_paths.APP_HOME / 'custom' / 'hls')
        with tempfile.TemporaryDirectory() as directory:
            absolute = os.path.join(directory, 'hls-output')
            self.assertEqual(runtime_paths.resolve_app_path(absolute), Path(absolute).resolve())

    def test_relative_db_override_is_resolved_for_library_lookup(self):
        with patch('hls_service.get_library_media_path', return_value=None) as lookup:
            self.assertIsNone(hls_service.get_source_path(1, db_path='fixture/library.db'))
            lookup.assert_called_once_with(str(runtime_paths.APP_HOME / 'fixture' / 'library.db'), 1)

    def test_backup_environment_override_is_used_by_admin_and_runtime_helpers(self):
        os.environ['MARZOUQIFLIX_BACKUP_DIR'] = 'custom/backups'
        self.assertEqual(app_module._backup_directory(), str(runtime_paths.APP_HOME / 'custom' / 'backups'))
        self.assertEqual(runtime_paths.get_backup_directory(app_module.DB_PATH), runtime_paths.APP_HOME / 'custom' / 'backups')


class Phase2SettingsTests(unittest.TestCase):
    def setUp(self):
        # 각 اختبار يبدأ بملف إعدادات نظيف وصالح
        settings_path = Path(app_module.SETTINGS_FILE)
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(
            json.dumps({'known': 'initial', 'custom_nested': {'preserved': True}},
                       ensure_ascii=False, indent=2),
            encoding='utf-8',
        )

    def test_concurrent_updates_do_not_lost_updates_and_preserve_custom_keys(self):
        threads = [threading.Thread(target=app_module.update_settings, args=({'thread_key_' + str(index): index},)) for index in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        settings = app_module.load_settings()
        for index in range(20):
            self.assertEqual(settings['thread_key_' + str(index)], index)
        self.assertEqual(settings['custom_nested'], {'preserved': True})

    def _write_corrupt_settings(self):
        Path(app_module.SETTINGS_FILE).parent.mkdir(parents=True, exist_ok=True)
        Path(app_module.SETTINGS_FILE).write_text('{bad json', encoding='utf-8')

    def _assert_no_corrupt_files(self):
        corrupt_files = list(Path(app_module.SETTINGS_FILE).parent.glob(Path(app_module.SETTINGS_FILE).name + '.corrupt-*'))
        self.assertEqual(len(corrupt_files), 0,
                         f'تم إنشاء ملفات .corrupt بشكل غير متوقع: {corrupt_files}')

    def _assert_original_file_preserved(self):
        self.assertTrue(Path(app_module.SETTINGS_FILE).exists(),
                        'ملف الإعدادات الأصلي لم يعد موجوداً')
        content = Path(app_module.SETTINGS_FILE).read_text(encoding='utf-8')
        self.assertEqual(content, '{bad json',
                         'تم تعديل ملف الإعدادات الأصلي بدلاً من preservationه')

    def test_load_settings_raises_runtime_error_on_invalid_json(self):
        """عند وجود JSON تالف، يتم رفع RuntimeError والحفاظ على الملف الأصلي."""
        self._write_corrupt_settings()
        with self.assertRaises(RuntimeError):
            app_module.load_settings()
        self._assert_original_file_preserved()
        self._assert_no_corrupt_files()

    def test_save_settings_raises_runtime_error_on_invalid_json(self):
        """عند وجود JSON تالف، يرفع save_settings RuntimeError ويحافظ على الملف الأصلي."""
        self._write_corrupt_settings()
        with self.assertRaises(RuntimeError):
            app_module.save_settings({'custom_from_save': {'preserved': True}})
        self._assert_original_file_preserved()
        self._assert_no_corrupt_files()

    def test_update_settings_raises_runtime_error_on_invalid_json(self):
        """عند وجود JSON تالف، يرفع update_settings RuntimeError ويحافظ على الملف الأصلي."""
        self._write_corrupt_settings()
        with self.assertRaises(RuntimeError):
            app_module.update_settings({'custom_from_update': 42})
        self._assert_original_file_preserved()
        self._assert_no_corrupt_files()


class Phase2MigrationTests(unittest.TestCase):
    def test_numbered_migrations_are_pending_applied_once_and_opt_in(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            database = os.path.join(directory, 'fixture.db')

            def add_marker(connection):
                connection.execute('CREATE TABLE marker (id INTEGER PRIMARY KEY)')
                connection.execute('INSERT INTO marker DEFAULT VALUES')

            runner = MigrationRunner(database, [Migration(2, 'add-marker', add_marker), Migration(1, 'create-first', lambda connection: connection.execute('CREATE TABLE first_table (id INTEGER PRIMARY KEY)'))])

            self.assertEqual(runner.applied_versions(), set())
            self.assertEqual(runner.migrate(), [1, 2])
            self.assertEqual(runner.migrate(), [])
            self.assertEqual(runner.applied_versions(), {1, 2})

            connection = sqlite3.connect(database)
            try:
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM first_table').fetchone()[0], 0)
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM marker').fetchone()[0], 1)
            finally:
                connection.close()

    def test_migration_inspection_is_read_only_when_history_table_is_absent(self):
        with tempfile.TemporaryDirectory() as directory:
            database = os.path.join(directory, 'read-only-check.db')
            connection = sqlite3.connect(database)
            try:
                connection.execute('CREATE TABLE existing_marker (id INTEGER PRIMARY KEY)')
                connection.commit()
            finally:
                connection.close()
            runner = MigrationRunner(database, [Migration(1, 'unused', lambda connection: None)])
            self.assertEqual(runner.applied_versions(), set())
            connection = sqlite3.connect(database)
            try:
                tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            finally:
                connection.close()
            self.assertIn('existing_marker', tables)
            self.assertNotIn('schema_migrations', tables)


class Phase2BackupRestoreTests(unittest.TestCase):
    def test_restore_keeps_verified_pre_restore_database_in_preservation_dir(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / 'library.db'
            backup_dir = runtime_paths.get_backup_directory(database)
            backup_dir.mkdir(parents=True, exist_ok=True)
            for target, value in ((database, 'before'), (backup_dir / 'library-manual-test.sqlite3', 'after')):
                connection = sqlite3.connect(target)
                try:
                    connection.execute('CREATE TABLE state (value TEXT)')
                    connection.execute('INSERT INTO state(value) VALUES(?)', (value,))
                    connection.commit()
                finally:
                    connection.close()
            backup = backup_dir / 'library-manual-test.sqlite3'
            preservation = restore_database_backup(database, backup)
            saved_current = preservation / 'current' / database.name
            self.assertTrue(saved_current.is_file())
            connection = sqlite3.connect(saved_current)
            try:
                self.assertEqual(connection.execute('SELECT value FROM state').fetchone()[0], 'before')
            finally:
                connection.close()
            connection = sqlite3.connect(database)
            try:
                self.assertEqual(connection.execute('SELECT value FROM state').fetchone()[0], 'after')
            finally:
                connection.close()




if __name__ == '__main__':
    unittest.main()
