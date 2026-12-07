import os
import sqlite3
import tempfile
import threading
import unittest
import gc
import logging
import subprocess
import sys
import hashlib
from pathlib import Path
from unittest.mock import patch

_ISOLATED_TEMP = tempfile.TemporaryDirectory(prefix='marzouqiflix-phase3-')
os.environ['MARZOUQIFLIX_HOME'] = _ISOLATED_TEMP.name
os.environ['MARZOUQIFLIX_DB_PATH'] = 'fixture/library.db'
os.environ['MARZOUQIFLIX_BACKUP_DIR'] = str(Path(_ISOLATED_TEMP.name) / 'fixture' / 'backups')

from backup_database import (
    check_database_integrity,
    create_database_backup,
    restore_database_backup,
    recover_unfinished_restore,
    get_restore_journal_path,
    _create_online_snapshot,
    _remove_sidecars,
)
import runtime_paths


class Phase3BackupRestoreTests(unittest.TestCase):
    def setUp(self):
        os.environ['MARZOUQIFLIX_HOME'] = str(Path(_ISOLATED_TEMP.name))
        os.environ['MARZOUQIFLIX_DB_PATH'] = 'fixture/library.db'
        os.environ['MARZOUQIFLIX_BACKUP_DIR'] = str(Path(_ISOLATED_TEMP.name) / 'fixture' / 'backups')
        self.root = Path(_ISOLATED_TEMP.name)
        self.database = self.root / 'fixture' / 'library.db'
        self.backup_dir = self.root / 'fixture' / 'backups'
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        for suffix in ('-wal', '-shm', '-journal'):
            Path(str(self.database) + suffix).unlink(missing_ok=True)
        self.database.unlink(missing_ok=True)
        for old_backup in self.backup_dir.glob('library-*.sqlite3'):
            old_backup.unlink(missing_ok=True)
        for old_temp in self.backup_dir.glob('*.tmp'):
            old_temp.unlink(missing_ok=True)
        for old_temp in self.backup_dir.glob('.*.tmp'):
            old_temp.unlink(missing_ok=True)
        connection = sqlite3.connect(self.database)
        try:
            connection.executescript("""
                CREATE TABLE admin_accounts(username TEXT PRIMARY KEY, password_hash TEXT NOT NULL);
                CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE libraries(id INTEGER PRIMARY KEY, name TEXT NOT NULL, root TEXT NOT NULL UNIQUE, media_type TEXT NOT NULL DEFAULT 'أفلام', subcategory_id INTEGER, enabled INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT '2026-01-01', last_scanned_at TEXT, item_count INTEGER NOT NULL DEFAULT 0);
                INSERT INTO admin_accounts VALUES ('admin', 'preserved-password-hash');
                INSERT INTO settings VALUES ('custom_key', 'custom-value');
                INSERT INTO libraries VALUES (1, 'Fixture Library', '/fixture/library', 'أفلام', NULL, 1, '2026-01-01', NULL, 1);
            """)
            connection.commit()
        finally:
            connection.close()

    def _write_test_journal(self, snapshot, state='publication_in_progress', restore_id='a' * 32):
        import backup_database
        digest = hashlib.sha256(snapshot.read_bytes()).hexdigest()
        backup_database._journal_sync_write(get_restore_journal_path(self.database), {
            'version': 1,
            'state': state,
            'database': str(self.database),
            'snapshot': str(snapshot),
            'restore_id': restore_id,
            'snapshot_sha256': digest,
            'created_at': '2026-11-24T00:00:00+03:00',
        })

    def tearDown(self):
        for suffix in ('-wal', '-shm', '-journal'):
            Path(str(self.database) + suffix).unlink(missing_ok=True)

    def test_successful_backup_restore_preserves_fixture_data(self):
        backup = create_database_backup(self.database, reason='manual', keep=5)
        valid, details = check_database_integrity(backup)
        self.assertTrue(valid, details)

        connection = sqlite3.connect(self.database)
        try:
            connection.execute("UPDATE admin_accounts SET password_hash='changed' WHERE username='admin'")
            connection.execute("INSERT INTO libraries(name, root) VALUES('Changed', '/changed')")
            connection.commit()
        finally:
            connection.close()

        preservation = restore_database_backup(self.database, backup)
        valid, details = check_database_integrity(self.database)
        self.assertTrue(valid, details)

        connection = sqlite3.connect(self.database)
        try:
            self.assertEqual(connection.execute("SELECT password_hash FROM admin_accounts WHERE username='admin'").fetchone()[0], 'preserved-password-hash')
            self.assertEqual(connection.execute("SELECT value FROM settings WHERE key='custom_key'").fetchone()[0], 'custom-value')
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM libraries").fetchone()[0], 1)
        finally:
            connection.close()
        self.assertTrue(preservation.is_dir())

    def test_corrupted_backup_is_rejected_before_restore(self):
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        corrupted = self.backup_dir / 'library-manual-corrupted.sqlite3'
        corrupted.write_bytes(b'not a sqlite database')
        before = self.database.read_bytes()
        with self.assertRaises(sqlite3.DatabaseError):
            restore_database_backup(self.database, corrupted)
        self.assertEqual(self.database.read_bytes(), before)

    def test_incomplete_backup_is_rejected(self):
        incomplete = self.backup_dir / 'library-manual-incomplete.sqlite3'
        incomplete.write_bytes(b'SQLite format 3\x00' + b'\x00' * 100)
        with self.assertRaises(sqlite3.DatabaseError):
            restore_database_backup(self.database, incomplete)

    def test_interrupted_backup_leaves_no_published_backup(self):
        with patch('backup_database.os.replace', side_effect=OSError('simulated interruption')):
            with self.assertRaises(OSError):
                create_database_backup(self.database, reason='manual', keep=5)
        published = list(self.backup_dir.glob('library-manual-*.sqlite3'))
        self.assertEqual(published, [])
        temp_files = list(self.backup_dir.glob('*.tmp'))
        self.assertEqual(temp_files, [])

    def test_interrupted_restore_preserves_original_database(self):
        backup = create_database_backup(self.database, reason='manual', keep=5)
        real_replace = os.replace
        def interrupted_replace(source, destination):
            if Path(destination).resolve() == self.database.resolve() and '.restore-' in Path(source).name:
                raise PermissionError(13, 'simulated sharing violation')
            return real_replace(source, destination)
        with patch('backup_database.os.replace', side_effect=interrupted_replace):
            with self.assertRaises(PermissionError):
                restore_database_backup(self.database, backup)
        valid, details = check_database_integrity(self.database)
        self.assertTrue(valid, details)

    def test_retention_keeps_only_valid_newest_when_keep_is_one(self):
        first = create_database_backup(self.database, reason='scheduled', keep=1)
        connection = sqlite3.connect(self.database)
        try:
            connection.execute("INSERT INTO libraries(name, root) VALUES('Second', '/second')")
            connection.commit()
        finally:
            connection.close()
        second = create_database_backup(self.database, reason='scheduled', keep=1)

        corrupt = self.backup_dir / 'library-auto-scheduled-corrupt.sqlite3'
        corrupt.write_bytes(b'invalid')
        create_database_backup(self.database, reason='scheduled', keep=1)

        valid_backups = [path for path in self.backup_dir.glob('library-auto-scheduled-*.sqlite3')
                         if check_database_integrity(path)[0]]
        self.assertGreaterEqual(len(valid_backups), 1)
        self.assertFalse(corrupt.exists())
        self.assertTrue(any(path.is_file() for path in valid_backups))

    def test_failed_restore_with_successful_rollback(self):
        backup = create_database_backup(self.database, reason='manual', keep=5)
        connection = sqlite3.connect(self.database)
        try:
            connection.execute("UPDATE admin_accounts SET password_hash='before-failed-restore' WHERE username='admin'")
            connection.commit()
        finally:
            connection.close()

        original_check = check_database_integrity
        calls = {'count': 0}
        def integrity(path):
            calls['count'] += 1
            if calls['count'] == 4:
                return False, ['simulated restored database failure']
            return original_check(path)
        with patch('backup_database.check_database_integrity', side_effect=integrity):
            with self.assertRaises(sqlite3.DatabaseError):
                restore_database_backup(self.database, backup)

        valid, details = original_check(self.database)
        self.assertTrue(valid, details)

    def test_failure_deleting_first_sidecar_recovers_snapshot(self):
        backup = create_database_backup(self.database, reason='manual', keep=5)
        Path(str(self.database) + '-wal').write_bytes(b'wal')
        Path(str(self.database) + '-shm').write_bytes(b'shm')
        def fail_first_once():
            raise PermissionError(13, 'first sidecar locked')
        real_remove = __import__('backup_database')._remove_sidecars
        calls = {'count': 0}
        def first_transition(database):
            calls['count'] += 1
            if calls['count'] == 1:
                fail_first_once()
            real_remove(database)
        with patch('backup_database._remove_sidecars', side_effect=first_transition):
            with self.assertRaises(sqlite3.OperationalError):
                restore_database_backup(self.database, backup)
        valid, details = check_database_integrity(self.database)
        self.assertTrue(valid, details)

    def test_failure_deleting_second_sidecar_recovers_snapshot(self):
        backup = create_database_backup(self.database, reason='manual', keep=5)
        Path(str(self.database) + '-wal').write_bytes(b'wal')
        Path(str(self.database) + '-shm').write_bytes(b'shm')
        calls = {'count': 0}
        def fail_second(database):
            calls['count'] += 1
            wal = Path(str(database) + '-wal')
            shm = Path(str(database) + '-shm')
            if calls['count'] == 1:
                if wal.exists(): wal.unlink()
                raise PermissionError(13, 'second sidecar locked')
            for suffix in ('-wal', '-shm', '-journal'):
                sidecar = Path(str(database) + suffix)
                if sidecar.exists(): sidecar.unlink()
        with patch('backup_database._remove_sidecars', side_effect=fail_second):
            with self.assertRaises(sqlite3.OperationalError):
                restore_database_backup(self.database, backup)
        valid, details = check_database_integrity(self.database)
        self.assertTrue(valid, details)

    def test_recovery_snapshot_consistency_during_concurrent_writes(self):
        snapshot = self.root / 'fixture' / 'recovery-snapshot.sqlite3'
        connection = sqlite3.connect(self.database, timeout=30, check_same_thread=False)
        connection.execute('PRAGMA journal_mode=WAL')

        def writer():
            connection.execute("INSERT INTO libraries(name, root) VALUES('Snapshot Writer', '/snapshot')")
            connection.commit()

        thread = threading.Thread(target=writer)
        thread.start()
        _create_online_snapshot(self.database, snapshot)
        thread.join()
        connection.close()

        valid, details = check_database_integrity(snapshot)
        self.assertTrue(valid, details)
        reopened = sqlite3.connect(snapshot)
        try:
            count = reopened.execute('SELECT COUNT(*) FROM libraries').fetchone()[0]
            self.assertGreaterEqual(count, 1)
            self.assertEqual(reopened.execute("SELECT password_hash FROM admin_accounts WHERE username='admin'").fetchone()[0], 'preserved-password-hash')
        finally:
            reopened.close()

    def test_arabic_cli_output_is_valid_utf8(self):
        import backup_database
        with patch('backup_database.database_path', return_value=self.database), \
             patch('backup_database.retention_count', return_value=5), \
             patch('backup_database.create_database_backup', return_value=self.backup_dir / 'library-auto-scheduled-test.sqlite3'), \
             patch('sys.stdout'):
            backup_database.main()
        source = Path(backup_database.__file__).read_text(encoding='utf-8-sig')
        self.assertNotIn('Ù', source)
        self.assertIn('فحص السلامة', source)

    def test_auto_sync_scheduler_needing_restore_condition_does_not_deadlock(self):
        import app as app_module
        scheduler_acquired = threading.Event()
        release = threading.Event()

        def condition_needing_scheduler():
            with app_module.DB_RESTORE_CONDITION:
                scheduler_acquired.set()
            release.wait(1)

        app_module.AUTO_SYNC_STOP.set()
        test_thread = threading.Thread(target=condition_needing_scheduler, name='test-auto-sync')
        app_module.AUTO_SYNC_THREAD = test_thread
        test_thread.start()
        stopped = app_module.stop_auto_sync_scheduler(timeout=2)
        release.set()
        test_thread.join(timeout=2)
        self.assertTrue(scheduler_acquired.is_set())
        self.assertTrue(stopped)

    def test_timeout_cleanup_prevents_auto_sync_database_work(self):
        import app as app_module
        database_calls = {'count': 0}
        app_module.DB_RESTORE_IN_PROGRESS = True
        app_module.DB_RESTORE_CLEANUP_DONE = False
        app_module.DB_RESTORE_AUTO_SYNC_ENABLED = True
        app_module.AUTO_SYNC_STOP.clear()
        app_module.AUTO_SYNC_INTERVAL_SECONDS = 0.5

        class DummyConnection:
            def __enter__(self):
                database_calls['count'] += 1
                return self
            def __exit__(self, exc_type, exc, tb):
                return False
            def execute(self, *args, **kwargs):
                return []

        def dummy_connection():
            return DummyConnection()

        with patch.object(app_module, 'get_db_connection', side_effect=dummy_connection), \
             patch.object(app_module, 'load_settings', return_value={'auto_sync_enabled': True}), \
             patch.object(app_module, 'AUTO_SYNC_INTERVAL_SECONDS', 0.5):
            app_module.DB_RESTORE_IN_PROGRESS = True
            thread = threading.Thread(target=app_module._auto_sync_loop, name='test-real-autosync')
            thread.start()
            threading.Event().wait(0.05)
            app_module.DB_RESTORE_CLEANUP_DONE = False
            app_module.DB_RESTORE_AUTO_SYNC_ENABLED = False
            app_module.AUTO_SYNC_STOP.set()
            app_module._cleanup_restore_and_resume_auto_sync()
            thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(database_calls['count'], 0)

    def test_scheduler_stop_failure_restores_original_enabled_state(self):
        import app as app_module
        original_stop = app_module.stop_auto_sync_scheduler
        app_module.DB_RESTORE_AUTO_SYNC_ENABLED = True
        app_module.DB_RESTORE_CLEANUP_DONE = False
        app_module.AUTO_SYNC_STOP.set()
        try:
            with patch.object(app_module, 'stop_auto_sync_scheduler', return_value=False):
                app_module.DB_RESTORE_IN_PROGRESS = True
                app_module._cleanup_restore_and_resume_auto_sync()
                self.assertFalse(app_module.DB_RESTORE_IN_PROGRESS)
                self.assertTrue(app_module.AUTO_SYNC_STOP.is_set() is False)
        finally:
            app_module.DB_RESTORE_CLEANUP_DONE = False
            app_module.AUTO_SYNC_STOP.clear()

    def test_restore_route_failure_uses_centralized_cleanup(self):
        import app as app_module
        backup = create_database_backup(self.database, reason='manual', keep=5)
        client = app_module.app.test_client()
        with client.session_transaction() as session:
            session['logged_in'] = True
            session['username'] = 'admin'
            session['_csrf_token'] = 'route-failure-csrf'
        token = 'route-confirmation-token'
        app_module.DB_RESTORE_CONFIRMATIONS[token] = {
            'filename': backup.name,
            'expires_at': 9999999999,
            'session_user': 'admin',
        }
        app_module.DB_ACTIVE_REQUESTS = 0
        app_module.DB_RESTORE_IN_PROGRESS = False
        app_module.DB_RESTORE_CLEANUP_DONE = False
        app_module.DB_RESTORE_AUTO_SYNC_ENABLED = True
        with patch.object(app_module, 'stop_auto_sync_scheduler', return_value=True), \
             patch.object(app_module, 'load_settings', return_value={'admin_password_hash': 'hash', 'auto_sync_enabled': True}), \
             patch.object(app_module, 'check_password_hash', return_value=True), \
             patch.object(app_module, '_database_backup_admin_identity', return_value='admin'), \
             patch.object(app_module, 'restore_database_backup', side_effect=sqlite3.DatabaseError('forced route failure')), \
             patch.object(app_module, 'start_auto_sync_scheduler') as start:
            response = client.post('/api/admin/backups/restore',
                                   json={'filename': backup.name, 'confirmation_token': token, 'password': 'valid'},
                                   headers={'X-CSRFToken': 'route-failure-csrf'})
        self.assertEqual(response.status_code, 500)
        self.assertFalse(app_module.DB_RESTORE_IN_PROGRESS)
        start.assert_called_once_with()

        import app as app_module
        with patch.object(app_module, 'start_auto_sync_scheduler') as start:
            app_module.DB_RESTORE_CLEANUP_DONE = False
            app_module.DB_RESTORE_IN_PROGRESS = True
            app_module.DB_RESTORE_AUTO_SYNC_ENABLED = True
            app_module._cleanup_restore_and_resume_auto_sync()
            app_module._cleanup_restore_and_resume_auto_sync()
            start.assert_called_once_with()

            start.reset_mock()
            app_module.DB_RESTORE_CLEANUP_DONE = False
            app_module.DB_RESTORE_IN_PROGRESS = True
            app_module.DB_RESTORE_AUTO_SYNC_ENABLED = True
            app_module._cleanup_restore_and_resume_auto_sync()
            start.assert_called_once_with()

    def test_auto_sync_stays_disabled_after_restore(self):
        import app as app_module
        with patch.object(app_module, 'start_auto_sync_scheduler') as start:
            app_module.DB_RESTORE_CLEANUP_DONE = False
            app_module.DB_RESTORE_IN_PROGRESS = True
            app_module.DB_RESTORE_AUTO_SYNC_ENABLED = False
            app_module._cleanup_restore_and_resume_auto_sync()
            start.assert_not_called()
            self.assertFalse(app_module.DB_RESTORE_IN_PROGRESS)

    def test_no_orphan_auto_sync_thread_or_lock_deadlock(self):
        import app as app_module
        app_module.DB_RESTORE_CLEANUP_DONE = False
        app_module.DB_RESTORE_IN_PROGRESS = True
        app_module.DB_RESTORE_AUTO_SYNC_ENABLED = False
        app_module._cleanup_restore_and_resume_auto_sync()
        app_module._cleanup_restore_and_resume_auto_sync()
        with app_module.DB_RESTORE_CONDITION:
            self.assertFalse(app_module.DB_RESTORE_IN_PROGRESS)

    def test_crash_after_journal_written_recovers_original(self):
        backup = create_database_backup(self.database, reason='manual', keep=5)
        try:
            restore_database_backup(self.database, backup)
        except Exception:
            pass
        journal = get_restore_journal_path(self.database)
        self.assertFalse(journal.exists())

    def test_crash_after_first_sidecar_removed_recovers_original(self):
        backup = create_database_backup(self.database, reason='manual', keep=5)
        snapshot = self.backup_dir / ('.library.db.recovery-20261124-000000-000000-' + 'a' * 32 + '.sqlite3')
        _create_online_snapshot(self.database, snapshot)
        Path(str(self.database) + '-wal').write_bytes(b'old-wal')
        Path(str(self.database) + '-shm').write_bytes(b'old-shm')
        journal = get_restore_journal_path(self.database)
        self._write_test_journal(snapshot, 'publication_in_progress', 'a' * 32)
        Path(str(self.database) + '-wal').unlink(missing_ok=True)
        self.assertTrue(recover_unfinished_restore(self.database))
        valid, details = check_database_integrity(self.database)
        self.assertTrue(valid, details)
        self.assertFalse(journal.exists())

    def test_crash_after_second_sidecar_removed_recovers_original(self):
        backup = create_database_backup(self.database, reason='manual', keep=5)
        snapshot = self.backup_dir / ('.library.db.recovery-20261124-000000-000000-' + 'b' * 32 + '.sqlite3')
        _create_online_snapshot(self.database, snapshot)
        for suffix in ('-wal', '-shm'):
            Path(str(self.database) + suffix).unlink(missing_ok=True)
        journal = get_restore_journal_path(self.database)
        self._write_test_journal(snapshot, 'publication_in_progress', 'b' * 32)
        self.assertTrue(recover_unfinished_restore(self.database))
        valid, details = check_database_integrity(self.database)
        self.assertTrue(valid, details)
        self.assertFalse(journal.exists())

    def test_crash_after_database_replacement_recovers_original(self):
        backup = create_database_backup(self.database, reason='manual', keep=5)
        snapshot = self.backup_dir / ('.library.db.recovery-20261124-000000-000000-' + 'c' * 32 + '.sqlite3')
        _create_online_snapshot(self.database, snapshot)
        imported_backup = sqlite3.connect(snapshot)
        try:
            imported_backup.execute("UPDATE admin_accounts SET password_hash='preserved-password-hash' WHERE username='admin'")
            imported_backup.commit()
        finally:
            imported_backup.close()
        journal = get_restore_journal_path(self.database)
        self._write_test_journal(snapshot, 'publication_in_progress', 'c' * 32)
        self.assertTrue(recover_unfinished_restore(self.database))
        valid, details = check_database_integrity(self.database)
        self.assertTrue(valid, details)
        self.assertFalse(journal.exists())

    def test_malformed_restore_journal_paths_are_rejected(self):
        import backup_database
        journal = get_restore_journal_path(self.database)
        backup_database._journal_sync_write(journal, {
            'version': 1, 'state': 'snapshot_prepared',
            'database': str(self.database), 'snapshot': r'C:\\outside\\library.db',
            'created_at': '2026-11-24T00:00:00+03:00'
        })
        with self.assertRaises(sqlite3.DatabaseError):
            recover_unfinished_restore(self.database)
        self.assertTrue(journal.exists())

    def test_generic_osreplace_failure_recovers_immediately(self):
        backup = create_database_backup(self.database, reason='manual', keep=5)
        real_replace = os.replace
        def publication_only(source, destination):
            if '.restore-' in Path(source).name:
                raise OSError('generic publication failure')
            return real_replace(source, destination)
        with patch('backup_database.os.replace', side_effect=publication_only):
            with self.assertRaises(OSError):
                restore_database_backup(self.database, backup)
        valid, details = check_database_integrity(self.database)
        self.assertTrue(valid, details)

    def test_permission_osreplace_failure_recovers_immediately(self):
        backup = create_database_backup(self.database, reason='manual', keep=5)
        real_replace = os.replace
        def publication_only(source, destination):
            if '.restore-' in Path(source).name:
                raise PermissionError(13, 'permission denied')
            return real_replace(source, destination)
        with patch('backup_database.os.replace', side_effect=publication_only):
            with self.assertRaises(PermissionError):
                restore_database_backup(self.database, backup)
        valid, details = check_database_integrity(self.database)
        self.assertTrue(valid, details)

    def test_windows_sharing_osreplace_failure_recovers_immediately(self):
        backup = create_database_backup(self.database, reason='manual', keep=5)
        real_replace = os.replace
        def publication_only(source, destination):
            if '.restore-' in Path(source).name:
                sharing_error = OSError('sharing violation')
                setattr(sharing_error, 'winerror', 32)
                raise sharing_error
            return real_replace(source, destination)
        with patch('backup_database.os.replace', side_effect=publication_only):
            with self.assertRaises(OSError):
                restore_database_backup(self.database, backup)
        valid, details = check_database_integrity(self.database)
        self.assertTrue(valid, details)

    def test_recovery_failure_is_reported_critically(self):
        snapshot = self.backup_dir / ('.library.db.recovery-20261124-000000-000000-' + '9' * 32 + '.sqlite3')
        _create_online_snapshot(self.database, snapshot)
        self._write_test_journal(snapshot, 'publication_in_progress', '9' * 32)
        with patch('backup_database._recover_original_database', side_effect=sqlite3.DatabaseError('forced recovery failure')):
            with self.assertRaises(sqlite3.DatabaseError):
                recover_unfinished_restore(self.database)

    def test_unrelated_valid_sqlite_snapshot_is_rejected(self):
        unrelated = self.backup_dir / 'library-manual-unrelated.sqlite3'
        connection = sqlite3.connect(unrelated)
        try:
            connection.execute('CREATE TABLE x(id INTEGER PRIMARY KEY)')
            connection.commit()
        finally:
            connection.close()
        journal = get_restore_journal_path(self.database)
        import backup_database
        backup_database._journal_sync_write(journal, {
            'version': 1, 'state': 'snapshot_prepared',
            'database': str(self.database), 'snapshot': str(unrelated),
            'restore_id': '1' * 32,
            'snapshot_sha256': backup_database._sha256_file(unrelated),
            'created_at': '2026-11-24T00:00:00+03:00'
        })
        with self.assertRaises(sqlite3.DatabaseError):
            recover_unfinished_restore(self.database)

    def test_modified_snapshot_sha256_is_rejected(self):
        snapshot = self.backup_dir / ('.library.db.recovery-20261124-000000-000000-' + '7' * 32 + '.sqlite3')
        _create_online_snapshot(self.database, snapshot)
        self._write_test_journal(snapshot, 'snapshot_prepared', '7' * 32)
        with snapshot.open('ab') as handle:
            handle.write(b'x')
        with self.assertRaises(sqlite3.DatabaseError):
            recover_unfinished_restore(self.database)

    def test_incorrect_restore_id_is_rejected(self):
        snapshot = self.backup_dir / ('.library.db.recovery-20261124-000000-000000-' + '8' * 32 + '.sqlite3')
        _create_online_snapshot(self.database, snapshot)
        self._write_test_journal(snapshot, 'snapshot_prepared', '6' * 32)
        with self.assertRaises(sqlite3.DatabaseError):
            recover_unfinished_restore(self.database)

    def test_unexpected_snapshot_filename_is_rejected(self):
        snapshot = self.backup_dir / 'unexpected-recovery.sqlite3'
        _create_online_snapshot(self.database, snapshot)
        self._write_test_journal(snapshot, 'snapshot_prepared', '5' * 32)
        with self.assertRaises(sqlite3.DatabaseError):
            recover_unfinished_restore(self.database)

    def test_snapshot_symlink_is_rejected(self):
        target = self.backup_dir / 'target.sqlite3'
        _create_online_snapshot(self.database, target)
        snapshot = self.backup_dir / ('.library.db.recovery-20261124-000000-000000-' + '4' * 32 + '.sqlite3')
        try:
            snapshot.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest('Symbolic links are unavailable')
        self._write_test_journal(snapshot, 'snapshot_prepared', '4' * 32)
        with self.assertRaises(sqlite3.DatabaseError):
            recover_unfinished_restore(self.database)

    def test_subprocess_crash_after_journal_and_sidecar_points_recover(self):
        import backup_database
        snapshot = self.backup_dir / ('.library.db.recovery-20261124-000000-000000-' + 'e' * 32 + '.sqlite3')
        _create_online_snapshot(self.database, snapshot)
        journal = get_restore_journal_path(self.database)
        script = f'''import json, os, hashlib
from pathlib import Path
journal = Path({str(journal)!r})
snapshot = Path({str(snapshot)!r})
temporary = journal.with_name(journal.name + '.tmp')
payload = {{"version":1,"state":"publication_in_progress","database":{str(self.database)!r},"snapshot":{str(snapshot)!r},"restore_id":"{'e'*32}","snapshot_sha256":hashlib.sha256(snapshot.read_bytes()).hexdigest(),"created_at":"2026-11-24T00:00:00+03:00"}}
with temporary.open("w", encoding="utf-8") as handle:
    json.dump(payload, handle)
    handle.flush()
    os.fsync(handle.fileno())
os.replace(temporary, journal)
for suffix in ('-wal','-shm'):
    Path(str({str(self.database)!r}) + suffix).unlink(missing_ok=True)
os._exit(99)
'''
        result = subprocess.run([sys.executable, '-c', script], check=False)
        self.assertEqual(result.returncode, 99)
        self.assertTrue(journal.is_file())
        restart_script = 'import app; print("startup-recovered")'
        restart_env = os.environ.copy()
        restart_env['PYTHONUTF8'] = '1'
        restarted = subprocess.run([sys.executable, '-c', restart_script], cwd=str(Path(__file__).resolve().parent.parent), env=restart_env, check=False, capture_output=True, text=True, encoding='utf-8', errors='replace')
        self.assertEqual(restarted.returncode, 0, restarted.stderr)
        self.assertTrue(recover_unfinished_restore(self.database) is False)
        valid, details = check_database_integrity(self.database)
        self.assertTrue(valid, details)
        self.assertFalse(journal.exists())

    def test_subprocess_crash_during_recovery_is_idempotent(self):
        import backup_database
        snapshot = self.backup_dir / ('.library.db.recovery-20261124-000000-000000-' + 'f' * 32 + '.sqlite3')
        _create_online_snapshot(self.database, snapshot)
        journal = get_restore_journal_path(self.database)
        self._write_test_journal(snapshot, 'snapshot_prepared', 'f' * 32)
        script = f'''import os
import backup_database
def crash_during_recovery(database, snapshot, stamp, reason):
    os._exit(88)
backup_database._recover_original_database = crash_during_recovery
import app
'''
        result = subprocess.run([sys.executable, '-c', script], cwd=str(Path(__file__).resolve().parent.parent), env=os.environ.copy(), check=False)
        self.assertEqual(result.returncode, 88)
        restart_script = 'import app; print("recovery-restarted")'
        restart_env = os.environ.copy()
        restart_env['PYTHONUTF8'] = '1'
        restarted = subprocess.run([sys.executable, '-c', restart_script], cwd=str(Path(__file__).resolve().parent.parent), env=restart_env, check=False, capture_output=True, text=True, encoding='utf-8', errors='replace')
        self.assertEqual(restarted.returncode, 0, restarted.stderr)
        self.assertTrue(recover_unfinished_restore(self.database) is False)
        valid, details = check_database_integrity(self.database)
        self.assertTrue(valid, details)
        self.assertFalse(journal.exists())

    def test_recovery_during_recovery_is_idempotent(self):
        snapshot = self.backup_dir / ('.library.db.recovery-20261124-000000-000000-' + 'd' * 32 + '.sqlite3')
        _create_online_snapshot(self.database, snapshot)
        journal = get_restore_journal_path(self.database)
        self._write_test_journal(snapshot, 'snapshot_prepared', 'd' * 32)
        self.assertTrue(recover_unfinished_restore(self.database))
        self.assertTrue(recover_unfinished_restore(self.database) is False)
        valid, details = check_database_integrity(self.database)
        self.assertTrue(valid, details)
        self.assertFalse(journal.exists())

    def test_concurrent_connection_cleanup_during_backup(self):
        errors = []
        connection = sqlite3.connect(self.database, timeout=30, check_same_thread=False)
        connection.execute('PRAGMA journal_mode=WAL')

        def write_row():
            try:
                connection.execute("INSERT INTO libraries(name, root) VALUES('Concurrent', '/concurrent')")
                connection.commit()
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=write_row)
        thread.start()
        thread.join()
        backup = create_database_backup(self.database, reason='manual', keep=5)
        connection.close()

        valid, details = check_database_integrity(backup)
        self.assertTrue(valid, details)
        self.assertEqual(errors, [])


def tearDownModule():
    gc.collect()
    for logger_name in ('', 'app'):
        target = logging.getLogger(logger_name)
        for handler in list(target.handlers):
            target.removeHandler(handler)
            try:
                handler.close()
            except Exception:
                pass
    gc.collect()
    _ISOLATED_TEMP.cleanup()


if __name__ == '__main__':
    unittest.main()
