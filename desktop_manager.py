"""Windows tray manager for the MarzouqiFlix Flask application."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from datetime import datetime
from pathlib import Path

from PIL import Image
import pystray
from pystray import Menu, MenuItem
from werkzeug.serving import make_server

from runtime_paths import APP_HOME, ensure_user_directories
from windows_updater import (
    UpdateError,
    download_verified_bundle,
    fetch_latest_release,
    is_newer_version,
    launch_staged_updater,
    read_local_version,
    release_has_bundle,
)

CHECK_INTERVAL_SECONDS = 12 * 60 * 60


class TrayManager:
    def __init__(self) -> None:
        ensure_user_directories()
        os.environ["MARZOUQIFLIX_HOME"] = str(APP_HOME)
        os.chdir(APP_HOME)
        self.icon: pystray.Icon | None = None
        self._server_lock = threading.RLock()
        self._server_thread: threading.Thread | None = None
        self._server_stop = threading.Event()
        self._server_ready = threading.Event()
        self._server_error: str | None = None
        self._flask_module = None
        self._servers = []
        self._serve_threads: list[threading.Thread] = []
        self._update_lock = threading.Lock()
        self._latest_release: dict | None = None
        self._closing = threading.Event()
        self._auto_checker: threading.Thread | None = None

    @property
    def history_path(self) -> Path:
        return APP_HOME / "logs" / "update-history.txt"

    def _history(self, message: str, body: str = "") -> None:
        self.history_path.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().astimezone().isoformat(timespec="seconds")
        with self.history_path.open("a", encoding="utf-8") as handle:
            handle.write(f"[{stamp}] {message}\n")
            if body.strip():
                handle.write(body.strip() + "\n")
            handle.write("\n")

    def _notify(self, title: str, message: str) -> None:
        try:
            from winotify import Notification
            Notification(app_id="MarzouqiFlix", title=title, msg=message[:450], duration="short").show()
        except Exception:
            try:
                log = APP_HOME / "logs" / "manager.log"
                with log.open("a", encoding="utf-8") as handle:
                    handle.write(f"{datetime.now().isoformat(timespec='seconds')} NOTIFICATION {title}: {message}\n")
            except OSError:
                pass

    def _log_error(self, message: str) -> None:
        try:
            path = APP_HOME / "logs" / "manager.log"
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(f"[{datetime.now().astimezone().isoformat(timespec='seconds')}] {message}\n")
        except OSError:
            pass

    def _resource(self, relative: str) -> Path:
        bundle_root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
        return bundle_root / relative

    def _make_servers(self):
        import app as flask_module
        self._flask_module = flask_module
        port = int(os.environ.get("PORT", "5000"))
        host = os.environ.get("MARZOUQIFLIX_HOST", "127.0.0.1").strip() or "127.0.0.1"
        http_server = make_server(host, port, flask_module.app, threaded=True)
        servers = [("HTTP", http_server)]
        try:
            if str(os.environ.get("DISABLE_HTTPS", "")).strip() != "1":
                cert = Path(os.environ.get("TLS_CERT_FILE") or APP_HOME / "certs" / "lounge.crt").expanduser()
                key = Path(os.environ.get("TLS_KEY_FILE") or APP_HOME / "certs" / "lounge.key").expanduser()
                if not cert.is_absolute():
                    cert = APP_HOME / cert
                if not key.is_absolute():
                    key = APP_HOME / key
                if cert.is_file() and key.is_file():
                    https_port = int(os.environ.get("HTTPS_PORT", "5443"))
                    if https_port == port:
                        raise ValueError("يجب أن يختلف HTTPS_PORT عن PORT.")
                    try:
                        https_server = make_server(host, https_port, flask_module.app, threaded=True,
                                                   ssl_context=(str(cert), str(key)))
                        servers.append(("HTTPS", https_server))
                    except Exception as exc:
                        self._log_error(f"HTTPS غير متاح، سيبقى HTTP فعالًا: {exc}")
        except Exception:
            for _scheme, server in reversed(servers):
                try:
                    server.server_close()
                except Exception:
                    pass
            raise
        return flask_module, servers

    def _serve(self) -> None:
        try:
            flask_module, servers = self._make_servers()
            self._servers = servers
            self._serve_threads = []
            for scheme, server in servers:
                thread = threading.Thread(target=server.serve_forever,
                                          name=f"MarzouqiFlix-{scheme}", daemon=True)
                thread.start()
                self._serve_threads.append(thread)
            flask_module._keep_windows_server_awake()
            flask_module.start_auto_sync_scheduler()
            self._server_ready.set()
            self._server_stop.wait()
        except Exception as exc:
            self._server_error = f"تعذر تشغيل الخادم: {exc}"
            self._log_error(self._server_error + "\n" + traceback.format_exc())
            self._server_ready.set()
        finally:
            if self._servers:
                for _scheme, server in reversed(self._servers):
                    try:
                        server.shutdown()
                    except Exception:
                        pass
                for _scheme, server in reversed(self._servers):
                    try:
                        server.server_close()
                    except Exception:
                        pass
                for thread in self._serve_threads:
                    if thread is not threading.current_thread():
                        thread.join(timeout=10)
            if self._flask_module is not None:
                try:
                    self._flask_module.stop_auto_sync_scheduler(timeout=45)
                    self._flask_module._release_windows_server_awake()
                except Exception:
                    self._log_error("تعذر إيقاف مهام الخلفية بالكامل.\n" + traceback.format_exc())
            self._servers = []
            self._serve_threads = []

    def start_server(self, *_args) -> None:
        with self._server_lock:
            if self._server_thread and self._server_thread.is_alive():
                self._notify("MarzouqiFlix", "الخادم يعمل بالفعل.")
                return
            self._server_stop.clear()
            self._server_ready.clear()
            self._server_error = None
            self._server_thread = threading.Thread(target=self._serve, name="MarzouqiFlix-Server", daemon=True)
            self._server_thread.start()
        if not self._server_ready.wait(60):
            self._notify("MarzouqiFlix", "استغرق بدء الخادم وقتًا أطول من المتوقع؛ راجع logs/manager.log.")
            return
        if self._server_error:
            self._notify("تعذر تشغيل MarzouqiFlix", self._server_error)
            return
        port = os.environ.get("PORT", "5000")
        self._notify("MarzouqiFlix", f"الخادم يعمل في الخلفية: http://127.0.0.1:{port}")

    def stop_server(self, *_args, notify: bool = True) -> bool:
        with self._server_lock:
            thread = self._server_thread
            if not thread or not thread.is_alive():
                if notify:
                    self._notify("MarzouqiFlix", "الخادم متوقف بالفعل.")
                return True
            self._server_stop.set()
        if thread is not threading.current_thread():
            thread.join(timeout=70)
        stopped = not thread.is_alive()
        if notify:
            if not stopped:
                self._notify("إيقاف غير مكتمل", "ما زال الخادم يغلق طلبًا قائمًا؛ راجع logs/manager.log قبل بدء تحديث.")
            else:
                self._notify("MarzouqiFlix", "تم إيقاف الخادم ومهام الخلفية.")
        return stopped

    def restart_server(self, *_args) -> None:
        def restart() -> None:
            if not self.stop_server(notify=False):
                self._notify("إعادة التشغيل مؤجلة", "لم يتوقف الخادم بالكامل؛ لن أبدأ نسخة ثانية.")
                return
            time.sleep(0.5)
            self.start_server()
        threading.Thread(target=restart, name="MarzouqiFlix-Restart", daemon=True).start()

    def open_app(self, *_args) -> None:
        port = os.environ.get("PORT", "5000")
        webbrowser.open(f"http://127.0.0.1:{port}/")

    def open_update_history(self, *_args) -> None:
        self.history_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.history_path.exists():
            self.history_path.write_text("سجل تحديثات MarzouqiFlix\n\nلم تُسجل تحديثات بعد.\n", encoding="utf-8")
        try:
            os.startfile(str(self.history_path))
        except AttributeError:
            webbrowser.open(self.history_path.as_uri())
        except OSError as exc:
            self._notify("سجل التحديثات", f"تعذر فتح السجل: {exc}")

    def _has_update(self) -> bool:
        release = self._latest_release
        if not release:
            return False
        try:
            return (release_has_bundle(release)
                    and is_newer_version(release["version"], read_local_version(APP_HOME)))
        except (KeyError, UpdateError):
            return False

    def check_updates(self, *_args, automatic: bool = False) -> None:
        if not self._update_lock.acquire(blocking=False):
            if not automatic:
                self._notify("فحص التحديثات", "هناك فحص جارٍ بالفعل.")
            return
        def work() -> None:
            try:
                release = fetch_latest_release(APP_HOME, force=not automatic)
                self._latest_release = release
                if release is None:
                    message = "لم يُنشر إصدار مستقر على GitHub بعد."
                    self._history("لم يُعثر على إصدار منشور.")
                    if not automatic:
                        self._notify("فحص التحديثات", message)
                elif is_newer_version(release["version"], read_local_version(APP_HOME)):
                    if release_has_bundle(release):
                        details = release.get("body", "")
                        self._history(f"إصدار جديد متاح: {release['version']}", details)
                        self._notify(f"يتوفر تحديث {release['version']}", details or "افتح سجل التحديثات لعرض التفاصيل.")
                    else:
                        self._history(f"تم تجاهل الإصدار {release['version']} لغياب حزمة Windows وملف SHA-256 المطلوبين.")
                        if not automatic:
                            self._notify("لا توجد حزمة تحديث متوافقة", f"الإصدار {release['version']} لا يحتوي على أصول Windows المطلوبة؛ لم يتم تنزيله.")
                else:
                    self._history(f"فحص ناجح؛ الإصدار الحالي {read_local_version(APP_HOME)} هو الأحدث.")
                    if not automatic:
                        self._notify("فحص التحديثات", "أنت تستخدم أحدث إصدار مستقر.")
                if self.icon:
                    self.icon.update_menu()
            except Exception as exc:
                self._log_error(f"فشل فحص التحديثات: {exc}")
                if not automatic:
                    self._notify("فشل فحص التحديثات", str(exc))
            finally:
                self._update_lock.release()
        threading.Thread(target=work, name="MarzouqiFlix-Update-Check", daemon=True).start()

    def download_update(self, *_args) -> None:
        if not self._update_lock.acquire(blocking=False):
            self._notify("التحديث", "انتظر انتهاء فحص أو تنزيل التحديث الحالي.")
            return
        def work() -> None:
            try:
                release = self._latest_release
                if not release or not is_newer_version(release.get("version", "0.0.0"), read_local_version(APP_HOME)):
                    release = fetch_latest_release(APP_HOME, force=True)
                    self._latest_release = release
                if not release or not is_newer_version(release.get("version", "0.0.0"), read_local_version(APP_HOME)):
                    self._notify("التحديث", "لا يوجد إصدار أحدث متاح حاليًا.")
                    return
                if not release_has_bundle(release):
                    self._notify("التحديث غير جاهز", "الإصدار منشور لكن حزمة Windows وملف التحقق غير متوفرين.")
                    return
                self._notify("جارٍ تنزيل التحديث", f"الإصدار {release['version']} — قد يستغرق التنزيل بعض الوقت.")
                bundle = download_verified_bundle(release)
                if not self.stop_server(notify=False):
                    raise UpdateError("لم يتوقف الخادم بالكامل؛ أُجّل التحديث لحماية قاعدة البيانات.")
                launch_staged_updater(bundle, APP_HOME, os.getpid(), release["version"])
                self._history(f"بدأ تثبيت الإصدار {release['version']} بعد التحقق من SHA-256.", release.get("body", ""))
                self._notify("جارٍ تثبيت التحديث", "سيُغلق التطبيق ويُعاد تشغيله تلقائيًا بعد التثبيت.")
                self._closing.set()
                if self.icon:
                    self.icon.stop()
            except Exception as exc:
                self._log_error(f"فشل تنزيل/تثبيت التحديث: {exc}\n{traceback.format_exc()}")
                self._notify("فشل التحديث", str(exc))
            finally:
                self._update_lock.release()
        threading.Thread(target=work, name="MarzouqiFlix-Update-Download", daemon=True).start()

    def _auto_update_loop(self) -> None:
        # Avoid a burst of API requests immediately after launch; then poll every 12 hours.
        while not self._closing.wait(20):
            self.check_updates(automatic=True)
            break
        while not self._closing.wait(CHECK_INTERVAL_SECONDS):
            self.check_updates(automatic=True)

    def _menu(self) -> Menu:
        return Menu(
            MenuItem("🏠 فتح التطبيق", self.open_app, default=True),
            Menu.SEPARATOR,
            MenuItem("🔄 فحص التحديثات", self.check_updates),
            MenuItem("⬇️ تحميل التحديث", self.download_update, enabled=lambda _item: self._has_update()),
            MenuItem("🔔 سجل التحديثات", self.open_update_history),
            Menu.SEPARATOR,
            MenuItem("🔁 إعادة تشغيل الخادم", self.restart_server),
            MenuItem("⏹️ إيقاف الخادم", lambda icon, item: self.stop_server()),
            MenuItem("▶️ تشغيل الخادم", lambda icon, item: self.start_server()),
            Menu.SEPARATOR,
            MenuItem("❌ خروج", self.exit_manager),
        )

    def exit_manager(self, *_args) -> None:
        if not self.stop_server(notify=False):
            self._notify("تعذر الخروج", "ما زال الخادم يغلق طلبًا قائمًا. انتظر ثم حاول مرة أخرى.")
            return
        self._closing.set()
        if self.icon:
            self.icon.stop()

    def run(self) -> None:
        if os.name != "nt":
            raise RuntimeError("مدير شريط المهام مخصص لـWindows.")
        icon_path = self._resource("static/img/app-icon-192.png")
        with Image.open(icon_path) as opened:
            tray_image = opened.convert("RGBA").copy()
        self.icon = pystray.Icon("MarzouqiFlix", tray_image, "MarzouqiFlix", menu=self._menu())
        self.start_server()
        self._auto_checker = threading.Thread(target=self._auto_update_loop, name="MarzouqiFlix-Auto-Updates", daemon=True)
        self._auto_checker.start()
        try:
            self.icon.run()
        finally:
            self._closing.set()
            self.stop_server(notify=False)


def main() -> int:
    try:
        TrayManager().run()
        return 0
    except Exception as exc:
        log = APP_HOME / "logs" / "manager.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as handle:
            handle.write(f"[{datetime.now().astimezone().isoformat(timespec='seconds')}] FATAL {exc}\n")
            handle.write(traceback.format_exc() + "\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
