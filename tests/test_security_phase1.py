import gc
import logging
import re
import unittest
from unittest import mock

import app as app_module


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


class SecurityPhase1Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = app_module.app
        cls.app.config.update(TESTING=True)

    def setUp(self):
        app_module.LOGIN_ATTEMPTS.clear()
        self.client = self.app.test_client()

    def test_persistent_secret_key_configuration(self):
        secret_file = app_module.SECRET_FILE
        if app_module.SECRET_ENV:
            self.assertGreaterEqual(len(app_module.app.secret_key), 32)
        else:
            self.assertTrue(secret_file.is_file())
            self.assertGreaterEqual(len(secret_file.read_text(encoding="ascii").strip()), 32)

    def test_security_headers_on_get(self):
        response = self.client.get("/login")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(response.headers.get("X-Frame-Options"), "DENY")
        self.assertIn("Content-Security-Policy", response.headers)

    def test_login_requires_csrf_and_throttles_failures(self):
        get_response = self.client.get("/login")
        match = re.search(rb'name="_csrf_token" value="([^"]+)"', get_response.data)
        self.assertIsNotNone(match)
        token = match.group(1).decode("ascii")

        missing = self.client.post("/login", data={"username": "not-a-real-user", "password": "wrong"}, environ_overrides={"HTTP_ORIGIN": "http://localhost"})
        self.assertEqual(missing.status_code, 403)

        for _ in range(5):
            response = self.client.post("/login", data={"username": "not-a-real-user", "password": "wrong", "_csrf_token": token}, environ_overrides={"HTTP_ORIGIN": "http://localhost"})
            self.assertIn(response.status_code, (200, 429))

        locked = self.client.post("/login", data={"username": "not-a-real-user", "password": "wrong", "_csrf_token": token}, environ_overrides={"HTTP_ORIGIN": "http://localhost"})
        self.assertEqual(locked.status_code, 429)

    def test_admin_mutation_requires_csrf(self):
        with self.client.session_transaction() as session:
            session["logged_in"] = True
            session["username"] = "admin"
            session["_csrf_token"] = "test-token"
        response = self.client.post("/api/admin/theme", json={"app_theme": "midnight"})
        self.assertEqual(response.status_code, 403)

    def test_hls_start_does_not_require_admin_for_viewing(self):
        with self.client.session_transaction() as session:
            session["_csrf_token"] = "test-token"
        headers = {"X-CSRFToken": "test-token"}
        with (
            mock.patch.object(app_module.hls_service, "get_source_path", return_value="/tmp/sample.mkv"),
            mock.patch.object(app_module.hls_service, "get_hls_status", return_value={"status": "missing"}),
            mock.patch.object(app_module, "_ffmpeg_available", return_value=False),
        ):
            started = self.client.post("/api/content/1/hls/start", headers=headers)
        self.assertEqual(started.status_code, 503)
        self.assertEqual(started.get_json()["code"], "local_transcoder_unavailable")




if __name__ == "__main__":
    unittest.main()
