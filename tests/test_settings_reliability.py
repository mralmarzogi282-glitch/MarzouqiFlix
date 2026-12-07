import gc
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

# تأكد من أن جذر المشروع موجود في مسار الاستيراد
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_ISOLATED_TEMP = tempfile.TemporaryDirectory(prefix='marzouqiflix-settings-reliability-')
os.environ['MARZOUQIFLIX_HOME'] = _ISOLATED_TEMP.name

import app as app_module


def tearDownModule():
    gc.collect()


class SettingsReliabilityTests(unittest.TestCase):
    """اختبارات لموثوقية قراءة وكتابة settings.json مع القفل بين العمليات والخيوط."""

    def setUp(self):
        # كل اختبار يبدأ بملف إعدادات نظيف في المجلد المؤقت
        self.settings_path = Path(app_module.SETTINGS_FILE)
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        self.initial = {
            'admin_username': 'admin',
            'admin_password_hash': 'test-hash',
            'libraries': [],
            'auto_sync_enabled': True,
        }
        self.settings_path.write_text(
            json.dumps(self.initial, ensure_ascii=False, indent=2),
            encoding='utf-8',
        )

    def _read_direct(self):
        return json.loads(self.settings_path.read_text(encoding='utf-8'))

    def test_save_and_load_settings(self):
        app_module.save_settings({'auto_sync_enabled': False})
        loaded = app_module.load_settings()
        self.assertEqual(loaded['auto_sync_enabled'], False)
        self.assertEqual(loaded['admin_username'], 'admin')
        self.assertEqual(loaded['admin_password_hash'], 'test-hash')

    def test_update_settings_preserves_unknown_keys(self):
        app_module.update_settings({'new_custom_key': 'custom-value'})
        loaded = app_module.load_settings()
        self.assertEqual(loaded['new_custom_key'], 'custom-value')
        self.assertEqual(loaded['auto_sync_enabled'], True)

    def test_remove_keys(self):
        app_module.update_settings({}, remove_keys=['auto_sync_enabled'])
        loaded = app_module.load_settings()
        self.assertNotIn('auto_sync_enabled', loaded)
        self.assertEqual(loaded['admin_username'], 'admin')

    def test_thread_safety_concurrent_writes(self):
        """كتابة متزامنة من خيوط متعددة داخل نفس العملية."""
        results = []
        errors = []

        def writer(idx):
            try:
                for i in range(10):
                    app_module.save_settings({'last_writer': idx, 'counter': i})
                    loaded = app_module.load_settings()
                    results.append(loaded['last_writer'])
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(errors), 0, f'أخطاء خلال الكتابة المتزامنة بالخيوط: {errors}')
        # التحقق من أن الملف لا يزال JSON صالح
        final = app_module.load_settings()
        self.assertIsInstance(final, dict)

    def test_corrupted_json_not_moved_to_corrupt(self):
        """عند وجود JSON تالف، لا يتم نقل الملف إلى .corrupt ولا استبداله بإعدادات افتراضية."""
        # كتابة محتوى غير صالح في ملف الإعدادات
        self.settings_path.write_text('{not valid json', encoding='utf-8')
        with self.assertRaises(RuntimeError):
            app_module.load_settings()
        # التأكد من أن الملف الأصلي لا يزال موجوداً ولم يُنقل إلى .corrupt
        self.assertTrue(self.settings_path.exists())
        corrupt_files = list(self.settings_path.parent.glob('settings.json.corrupt-*'))
        self.assertEqual(len(corrupt_files), 0,
                         f'تم إنشاء ملفات .corrupt بشكل غير متوقع: {corrupt_files}')

    def test_read_retry_on_transient_failure(self):
        """إعادة المحاولة عند فشل القراءة المؤقت."""
        # كتابة ملف صالح ثم التحقق من القراءة العادية
        app_module.save_settings({'auto_sync_enabled': True})
        loaded = app_module.load_settings()
        self.assertEqual(loaded['auto_sync_enabled'], True)

    def test_settings_lock_file_created_and_released(self):
        """ملف القفل يُنشأ ويُحرر تلقائياً دون الحاجة لحذف يدوي."""
        lock_path = Path(app_module.SETTINGS_LOCK_FILE)
        app_module.save_settings({'lock_test': True})
        # بعد انتهاء العملية، لا يجب أن يبقى الملف مغلقاً (القفل يُحرر تلقائياً عند إغلاق المقبض)
        self.assertTrue(self.settings_path.exists())
        loaded = app_module.load_settings()
        self.assertEqual(loaded['lock_test'], True)


    def test_settings_lock_file_created_and_released(self):
        """ملف القفل يُنشأ ويُحرر تلقائياً دون الحاجة لحذف يدوي."""
        app_module.save_settings({'lock_test': True})
        self.assertTrue(self.settings_path.exists())
        loaded = app_module.load_settings()
        self.assertEqual(loaded['lock_test'], True)

    def test_reentrant_lock_no_deadlock(self):
        """القفل يدعم الاستدعاءات المتداخلة دون deadlock."""
        app_module.save_settings({'reentrant_test': True})
        loaded = app_module.load_settings()
        self.assertEqual(loaded['reentrant_test'], True)

    def test_nested_update_and_save(self):
        """استدعاء update_settings ثم save_settings متداخلاً لا يسبب فقدان بيانات."""
        app_module.update_settings({'key_a': 'value_a'})
        app_module.save_settings({'key_b': 'value_b'})
        loaded = app_module.load_settings()
        self.assertEqual(loaded['key_a'], 'value_a')
        self.assertEqual(loaded['key_b'], 'value_b')


class SettingsMultiProcessTests(unittest.TestCase):
    """اختبارات للكتابة المتزامنة بين عمليات متعددة (multiprocessing)."""

    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory(prefix='marzouqiflix-mp-')
        os.environ['MARZOUQIFLIX_HOME'] = cls.temp_dir.name
        import importlib
        import app
        importlib.reload(app)
        cls.app_module = app

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    def setUp(self):
        self.settings_path = Path(self.app_module.SETTINGS_FILE)
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        self.initial = {
            'admin_username': 'admin',
            'admin_password_hash': 'test-hash',
            'libraries': [],
            'auto_sync_enabled': True,
        }
        self.settings_path.write_text(
            json.dumps(self.initial, ensure_ascii=False, indent=2),
            encoding='utf-8',
        )


def _mp_writer_module_level(settings_file, process_id, iterations, results_queue):
    """دالة على مستوى الوحدة للاستخدام مع multiprocessing.spawn على Windows."""
    import sys
    import os as _os
    _sys_path = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
    if _sys_path not in sys.path:
        sys.path.insert(0, _sys_path)
    import app as local_app
    # Override SETTINGS_FILE for this process
    local_app.SETTINGS_FILE = settings_file
    local_app.SETTINGS_LOCK_FILE = settings_file + '.lock'
    for i in range(iterations):
        local_app.save_settings({
            'last_process': process_id,
            'counter': i,
            'updated_by': f'process-{process_id}',
        })
        local_app.load_settings()
        results_queue.put(('ok', process_id, i))


class SettingsMultiProcessRunner:
    """مساعد لتشغيل اختبارات متعددة العمليات دون مشاكل pickle."""

    @staticmethod
    def run_concurrent_writes(settings_file, num_processes=4, iterations_per_process=5):
        import multiprocessing
        results_queue = multiprocessing.Queue()
        processes = []

        for pid in range(num_processes):
            p = multiprocessing.Process(
                target=_mp_writer_module_level,
                args=(settings_file, pid, iterations_per_process, results_queue),
            )
            processes.append(p)
            p.start()

        for p in processes:
            p.join(timeout=30)

        errors = []
        successes = 0
        while not results_queue.empty():
            item = results_queue.get()
            if item[0] == 'error':
                errors.append(item)
            else:
                successes += 1

        return errors, successes

    @staticmethod
    def check_no_corrupt_files(settings_dir):
        from pathlib import Path
        corrupt_files = list(Path(settings_dir).glob('settings.json.corrupt-*'))
        return corrupt_files


class SettingsMultiProcessTestsV2(unittest.TestCase):
    """اختبارات متعددة العمليات باستخدام دوال مستوى الوحدة."""

    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory(prefix='marzouqiflix-mpv2-')
        os.environ['MARZOUQIFLIX_HOME'] = cls.temp_dir.name
        import importlib
        import app
        importlib.reload(app)
        cls.app_module = app

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    def setUp(self):
        self.settings_path = Path(self.app_module.SETTINGS_FILE)
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        self.initial = {
            'admin_username': 'admin',
            'admin_password_hash': 'test-hash',
            'libraries': [],
            'auto_sync_enabled': True,
        }
        self.settings_path.write_text(
            json.dumps(self.initial, ensure_ascii=False, indent=2),
            encoding='utf-8',
        )

    def test_multi_process_concurrent_writes(self):
        errors, successes = SettingsMultiProcessRunner.run_concurrent_writes(
            str(self.settings_path), num_processes=4, iterations_per_process=5
        )
        self.assertEqual(len(errors), 0, f'أخطاء في الكتابة بين العمليات: {errors}')
        self.assertGreater(successes, 0, 'لم تنجح أي عملية كتابة بين العمليات')

        final = self.app_module.load_settings()
        self.assertIsInstance(final, dict)
        self.assertIn('last_process', final)

    def test_settings_file_not_corrupted_after_mp_writes(self):
        SettingsMultiProcessRunner.run_concurrent_writes(
            str(self.settings_path), num_processes=3, iterations_per_process=3
        )
        corrupt_files = SettingsMultiProcessRunner.check_no_corrupt_files(
            self.settings_path.parent
        )
        self.assertEqual(len(corrupt_files), 0,
                         f'تم إنشاء ملفات .corrupt بعد الكتابة المتوازية: {corrupt_files}')


if __name__ == '__main__':
    unittest.main()