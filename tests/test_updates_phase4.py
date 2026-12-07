import gc
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TEMP_HOME = tempfile.TemporaryDirectory(prefix='MarzouqiFlix-updates-test-', ignore_cleanup_errors=True)
os.environ['MARZOUQIFLIX_HOME'] = _TEMP_HOME.name
os.environ['MARZOUQIFLIX_DB_PATH'] = str(Path(_TEMP_HOME.name) / 'data' / 'library.db')
os.environ['DISABLE_HTTPS'] = '1'

import app as app_module
import desktop_manager


class FakeTray:
    def get_update_status(self):
        return {'phase': 'idle', 'status': 'idle', 'release': None, 'downloaded_bytes': 0,
                'total_bytes': 0, 'percentage': 0.0, 'speed_bytes_per_second': 0.0,
                'remaining_seconds': None, 'error': None, 'started_at': None,
                'updated_at': None, 'completed_at': None, 'history': []}
    def get_update_history(self, limit=50):
        return [{'timestamp': '2026-01-01T00:00:00', 'message': 'test', 'level': 'info'}][:limit]
    def get_update_settings(self):
        return {'auto_check_enabled': True, 'check_interval_hours': 12}
    def set_update_settings(self, payload):
        return {'auto_check_enabled': bool(payload.get('auto_check_enabled', True)),
                'check_interval_hours': int(payload.get('check_interval_hours', 12))}
    def admin_check_updates(self):
        return self.get_update_status()
    def admin_confirm_update(self):
        return {'phase': 'check', 'status': 'update_available', 'release': {'version': '1.2.0'},
                'latest_version': '1.2.0', 'current_version': '1.1.0'}
    def admin_start_update(self):
        return self.get_update_status()


class UpdatesAdminRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app_module.app.config.update(TESTING=True)

    def setUp(self):
        app_module.tray_manager = FakeTray()
        self.client = app_module.app.test_client()

    def tearDown(self):
        app_module.tray_manager = None

    def login(self):
        with self.client.session_transaction() as session:
            session['logged_in'] = True
            session['username'] = 'admin'
            session['_csrf_token'] = 'test-csrf-token'

    def test_status_history_routes_require_admin_auth(self):
        for path in ('/api/admin/updates/status', '/api/admin/updates/history',
                     '/api/admin/updates/settings'):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 401)
        for path in ('/api/admin/updates/check', '/api/admin/updates/confirm', '/api/admin/updates/start'):
            response = self.client.post(path, json={})
            self.assertEqual(response.status_code, 401)

    def test_status_history_settings_routes_and_secret_free_output(self):
        self.login()
        status = self.client.get('/api/admin/updates/status')
        self.assertEqual(status.status_code, 200)
        payload = status.get_json()
        self.assertIn('percentage', payload)
        for forbidden in ('password', 'password_hash', 'token', 'root', 'absolute_path'):
            self.assertNotIn(forbidden, payload)

        history = self.client.get('/api/admin/updates/history')
        self.assertEqual(history.status_code, 200)
        self.assertEqual(history.get_json()['history'][0]['message'], 'test')

        settings = self.client.get('/api/admin/updates/settings')
        self.assertEqual(settings.status_code, 200)
        updated = self.client.post('/api/admin/updates/settings', json={
            'auto_check_enabled': False, 'check_interval_hours': 24,
        }, headers={'X-CSRFToken': 'test-csrf-token'})
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.get_json()['check_interval_hours'], 24)

    def test_check_confirm_and_start_routes(self):
        self.login()
        headers = {'X-CSRFToken': 'test-csrf-token'}
        self.assertEqual(self.client.post('/api/admin/updates/check', json={}, headers=headers).status_code, 200)
        missing_confirmation = self.client.post('/api/admin/updates/start', json={}, headers=headers)
        self.assertEqual(missing_confirmation.status_code, 400)
        confirmed = self.client.post('/api/admin/updates/confirm', json={}, headers=headers)
        self.assertEqual(confirmed.status_code, 200)
        confirmation = confirmed.get_json()
        started = self.client.post('/api/admin/updates/start', json={
            'confirmed': True,
            'expected_version': confirmation['expected_version'],
            'confirmation_token': confirmation['confirmation_token'],
        }, headers=headers)
        self.assertEqual(started.status_code, 200)

    def test_start_rejects_wrong_confirmation_or_version(self):
        self.login()
        headers = {'X-CSRFToken': 'test-csrf-token'}
        confirmed = self.client.post('/api/admin/updates/confirm', json={}, headers=headers)
        confirmation = confirmed.get_json()
        wrong_version = self.client.post('/api/admin/updates/start', json={
            'confirmed': True,
            'expected_version': '9.9.9',
            'confirmation_token': confirmation['confirmation_token'],
        }, headers=headers)
        self.assertEqual(wrong_version.status_code, 409)
        wrong_token = self.client.post('/api/admin/updates/start', json={
            'confirmed': True,
            'expected_version': confirmation['expected_version'],
            'confirmation_token': 'wrong-token',
        }, headers=headers)
        self.assertEqual(wrong_token.status_code, 403)


    def test_expired_confirmation_token_is_rejected(self):
        self.login()
        headers = {'X-CSRFToken': 'test-csrf-token'}
        confirmed = self.client.post('/api/admin/updates/confirm', json={}, headers=headers)
        confirmation = confirmed.get_json()
        token = confirmation['confirmation_token']
        app_module.UPDATE_CONFIRMATIONS[token]['expires_at'] = 0
        response = self.client.post('/api/admin/updates/start', json={
            'confirmed': True,
            'expected_version': confirmation['expected_version'],
            'confirmation_token': token,
        }, headers=headers)
        self.assertEqual(response.status_code, 410)

    def test_confirm_server_error_is_isolated(self):
        self.login()
        headers = {'X-CSRFToken': 'test-csrf-token'}
        app_module.tray_manager.admin_confirm_update = mock.Mock(side_effect=RuntimeError('forced failure'))
        response = self.client.post('/api/admin/updates/confirm', json={}, headers=headers)
        self.assertEqual(response.status_code, 500)

    def test_start_server_error_is_isolated(self):
        self.login()
        headers = {'X-CSRFToken': 'test-csrf-token'}
        confirmed = self.client.post('/api/admin/updates/confirm', json={}, headers=headers)
        confirmation = confirmed.get_json()
        app_module.tray_manager.admin_start_update = mock.Mock(side_effect=RuntimeError('forced failure'))
        response = self.client.post('/api/admin/updates/start', json={
            'confirmed': True,
            'expected_version': confirmation['expected_version'],
            'confirmation_token': confirmation['confirmation_token'],
        }, headers=headers)
        self.assertEqual(response.status_code, 500)


class TrayBridgeTests(unittest.TestCase):
    def test_make_servers_bridges_tray_as_flask_module_attribute(self):
        tray = desktop_manager.TrayManager()
        class FakeServer:
            def serve_forever(self): pass
            def server_close(self): pass
            def shutdown(self): pass
        with mock.patch.object(desktop_manager, 'make_server', return_value=FakeServer()), \
             mock.patch.dict(os.environ, {'DISABLE_HTTPS': '1', 'PORT': '5501'}):
            flask_module, servers = tray._make_servers()
        self.assertIs(flask_module.tray_manager, tray)
        for _scheme, server in servers:
            server.server_close()


class LocalNetworkAccessTests(unittest.TestCase):
    def test_tray_defaults_to_loopback_host(self):
        tray = desktop_manager.TrayManager()
        class FakeServer:
            def serve_forever(self): pass
            def server_close(self): pass
            def shutdown(self): pass
        with mock.patch.object(desktop_manager, 'make_server', return_value=FakeServer()) as make_server, \
             mock.patch.dict(os.environ, {'DISABLE_HTTPS': '1', 'PORT': '5502'}, clear=False):
            os.environ.pop('MARZOUQIFLIX_HOST', None)
            _flask_module, servers = tray._make_servers()
        host = make_server.call_args.args[0]
        self.assertEqual(host, '127.0.0.1')
        for _scheme, server in servers:
            server.server_close()

    def test_tray_can_keep_localhost_only(self):
        tray = desktop_manager.TrayManager()
        class FakeServer:
            def serve_forever(self): pass
            def server_close(self): pass
            def shutdown(self): pass
        with mock.patch.object(desktop_manager, 'make_server', return_value=FakeServer()) as make_server, \
             mock.patch.dict(os.environ, {'DISABLE_HTTPS': '1', 'PORT': '5503', 'MARZOUQIFLIX_HOST': '127.0.0.1'}, clear=False):
            _flask_module, servers = tray._make_servers()
        self.assertEqual(make_server.call_args.args[0], '127.0.0.1')
        for _scheme, server in servers:
            server.server_close()

    def test_lan_status_uses_current_ipv4_and_localhost(self):
        tray = desktop_manager.TrayManager()
        tray._server_error = None
        tray._server_thread = mock.Mock()
        tray._server_thread.is_alive.return_value = True
        with mock.patch.object(tray, '_lan_ipv4_addresses', return_value=['10.7.168.168']), \
             mock.patch.dict(os.environ, {'MARZOUQIFLIX_HOST': '0.0.0.0'}, clear=False):
            status = tray._server_status_text()
        self.assertIn('رابط الكمبيوتر: http://127.0.0.1:5000/', status)
        self.assertIn('رابط الهاتف: http://10.7.168.168:5000/live', status)
        self.assertIn('حالة الخادم: يعمل', status)

    def test_loopback_status_does_not_claim_phone_access(self):
        tray = desktop_manager.TrayManager()
        tray._server_error = None
        tray._server_thread = mock.Mock()
        tray._server_thread.is_alive.return_value = True
        with mock.patch.dict(os.environ, {'MARZOUQIFLIX_HOST': '127.0.0.1'}, clear=False):
            status = tray._server_status_text()
        self.assertIn('الوصول عبر الهاتف معطّل', status)
        self.assertNotIn('رابط الهاتف: http://', status)


def tearDownModule():
    for handler in list(getattr(app_module, '_log_handlers', [])):
        handler.close()
    for handler in list(logging.getLogger().handlers):
        if getattr(handler, 'baseFilename', None) and str(handler.baseFilename).startswith(_TEMP_HOME.name):
            handler.close()
            logging.getLogger().removeHandler(handler)
    for handler in list(app_module.logger.handlers):
        if getattr(handler, 'baseFilename', None) and str(handler.baseFilename).startswith(_TEMP_HOME.name):
            handler.close()
            app_module.logger.removeHandler(handler)
    gc.collect()


if __name__ == '__main__':
    unittest.main()
