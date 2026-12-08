"""Windows tray manager for the MarzouqiFlix Flask application."""
from __future__ import annotations

import os
import json
import shutil
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
import socket
from pathlib import Path

from PIL import Image
import pystray
from pystray import Menu, MenuItem
from werkzeug.serving import make_server

from runtime_paths import APP_HOME, ensure_user_directories
from local_time import yemen_now
from instance_lock import SingleInstanceLock
from windows_updater import (
    UpdateError,
    download_verified_bundle,
    fetch_latest_release,
    is_newer_version,
    launch_staged_updater,
    read_local_version,
    inventory_valid_previous_files,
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
        self._update_state_lock = threading.RLock()
        self._update_history: list[dict] = []
        self._update_state: dict = {
            "phase": "idle", "status": "idle", "release": None,
            "downloaded_bytes": 0, "total_bytes": 0, "percentage": 0.0,
            "speed_bytes_per_second": 0.0, "remaining_seconds": None,
            "error": None, "started_at": None, "updated_at": None,
            "completed_at": None, "current_version": read_local_version(APP_HOME),
            "latest_version": None,
        }
        self._update_state_path = APP_HOME / "logs" / "update-state.json"
        self._load_persistent_update_state()
        self._closing = threading.Event()
        self._auto_checker: threading.Thread | None = None

    @property
    def history_path(self) -> Path:
        return APP_HOME / "logs" / "update-history.txt"

    def _history(self, message: str, body: str = "") -> None:
        self.history_path.parent.mkdir(parents=True, exist_ok=True)
        stamp = yemen_now().isoformat(timespec="seconds")
        self._add_update_history(message)
        with self.history_path.open("a", encoding="utf-8") as handle:
            handle.write(f"[{stamp}] {message}\n")
            if body.strip():
                handle.write(body.strip() + "\n")
            handle.write("\n")

    def _update_timestamp(self) -> str:
        return yemen_now().isoformat(timespec="seconds")

    def _load_persistent_update_state(self) -> None:
        try:
            data = json.loads(self._update_state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                allowed = {key: data[key] for key in (
                    "phase", "status", "started_at", "updated_at", "completed_at",
                    "latest_version", "current_version", "target_version",
                    "error", "installation_started", "external_verification_required",
                ) if key in data}
                self._update_state.update(allowed)
        except (OSError, json.JSONDecodeError):
            pass

    def _persist_update_state(self) -> None:
        try:
            self._update_state_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {key: self._update_state.get(key) for key in (
                "phase", "status", "started_at", "updated_at", "completed_at",
                "latest_version", "current_version", "target_version",
                "error", "installation_started", "external_verification_required",
            )}
            self._update_state_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    def _completion_marker_path(self) -> Path:
        return APP_HOME / "logs" / "update-completion.json"

    def _read_completion_marker(self) -> dict | None:
        try:
            data = json.loads(self._completion_marker_path().read_text(encoding="utf-8"))
            return data if isinstance(data, dict) and data.get("status") == "success" else None
        except (OSError, json.JSONDecodeError):
            return None

    def _set_update_state(self, **changes) -> dict:
        with self._update_state_lock:
            self._update_state.update(changes)
            self._update_state["updated_at"] = self._update_timestamp()
            self._persist_update_state()
            return dict(self._update_state)

    def _safe_release(self, release: dict | None) -> dict | None:
        if not isinstance(release, dict):
            return None
        return {
            "tag": release.get("tag"), "version": release.get("version"),
            "name": release.get("name"), "body": release.get("body"),
            "published_at": release.get("published_at"),
        }

    def _add_update_history(self, message: str, level: str = "info", release: dict | None = None) -> None:
        entry = {
            "timestamp": self._update_timestamp(), "message": message,
            "level": level, "release": self._safe_release(release),
        }
        with self._update_state_lock:
            self._update_history.insert(0, entry)
            del self._update_history[50:]

    def get_update_status(self) -> dict:
        with self._update_state_lock:
            result = dict(self._update_state)
            result["history"] = list(self._update_history[:20])
            marker = self._read_completion_marker()
            current = read_local_version(APP_HOME)
            if marker:
                marker_version = str(marker.get("version") or "").removeprefix("v")
                if marker_version and marker_version == str(current).removeprefix("v"):
                    result["status"] = "completed"
                    result["phase"] = "install"
                    result["completed_at"] = marker.get("completed_at") or result.get("completed_at")
                    result["external_verification_required"] = False
                    result["completion_verified"] = True
                else:
                    result["completion_verified"] = False
                    result["external_verification_required"] = True
            else:
                result["completion_verified"] = False
                if result.get("status") in {"install_started", "restart_pending", "installing"}:
                    result["external_verification_required"] = True
                else:
                    result["external_verification_required"] = bool(result.get("installation_started"))
            previous = inventory_valid_previous_files(APP_HOME)
            result["rollback_available"] = bool(previous)
            result["rollback_files"] = previous
            result["current_version"] = current
        return result

    def get_update_history(self, limit: int = 50) -> list[dict]:
        with self._update_state_lock:
            return list(self._update_history[:max(0, min(int(limit), 50))])

    @property
    def update_settings_path(self) -> Path:
        return APP_HOME / "config" / "update_settings.json"

    def get_update_settings(self) -> dict:
        settings = {"auto_check_enabled": True, "check_interval_hours": 12}
        try:
            value = json.loads(self.update_settings_path.read_text(encoding="utf-8"))
            if isinstance(value, dict):
                settings.update(value)
        except (OSError, ValueError, TypeError):
            pass
        if not isinstance(settings.get("auto_check_enabled"), bool):
            settings["auto_check_enabled"] = True
        try:
            hours = int(settings.get("check_interval_hours", 12))
        except (TypeError, ValueError):
            hours = 12
        settings["check_interval_hours"] = max(1, min(hours, 168))
        return settings

    def set_update_settings(self, payload: dict) -> dict:
        current = self.get_update_settings()
        if "auto_check_enabled" in payload:
            current["auto_check_enabled"] = bool(payload["auto_check_enabled"])
        if "check_interval_hours" in payload:
            try:
                hours = int(payload["check_interval_hours"])
            except (TypeError, ValueError):
                raise ValueError("check_interval_hours must be an integer")
            current["check_interval_hours"] = max(1, min(hours, 168))
        self.update_settings_path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.update_settings_path.with_suffix(".json.tmp")
        temp.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, self.update_settings_path)
        return current

    def admin_check_updates(self) -> dict:
        self.check_updates()
        return self.get_update_status()

    def admin_confirm_update(self) -> dict:
        release = fetch_latest_release(APP_HOME, force=True)
        self._latest_release = release
        if release is None:
            self._set_update_state(phase="check", status="idle", release=None,
                                   latest_version=None, completed_at=self._update_timestamp())
        elif not is_newer_version(release.get("version", "0.0.0"), read_local_version(APP_HOME)):
            self._set_update_state(phase="check", status="up_to_date", release=self._safe_release(release),
                                   latest_version=release.get("version"), completed_at=self._update_timestamp())
        elif not release_has_bundle(release):
            self._set_update_state(phase="check", status="bundle_unavailable", release=self._safe_release(release),
                                   latest_version=release.get("version"), completed_at=self._update_timestamp())
        else:
            self._set_update_state(phase="check", status="update_available", release=self._safe_release(release),
                                   latest_version=release.get("version"), completed_at=self._update_timestamp())
        return self.get_update_status()

    def admin_start_update(self) -> dict:
        self.download_update()
        return self.get_update_status()

    def _notify(self, title: str, message: str) -> None:
        try:
            from winotify import Notification
            Notification(app_id="MarzouqiFlix", title=title, msg=message[:450], duration="short").show()
        except Exception:
            try:
                log = APP_HOME / "logs" / "manager.log"
                with log.open("a", encoding="utf-8") as handle:
                    handle.write(f"{yemen_now().isoformat(timespec='seconds')} NOTIFICATION {title}: {message}\n")
            except OSError:
                pass

    def _log_error(self, message: str) -> None:
        try:
            path = APP_HOME / "logs" / "manager.log"
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(f"[{yemen_now().isoformat(timespec='seconds')}] {message}\n")
        except OSError:
            pass

    def _resource(self, relative: str) -> Path:
        bundle_root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
        return bundle_root / relative

    def _make_servers(self):
        import app as flask_module
        self._flask_module = flask_module
        flask_module.tray_manager = self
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

    def _lan_ipv4_addresses(self) -> list[str]:
        addresses = set()
        try:
            probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                probe.connect(('192.0.2.1', 80))
                address = probe.getsockname()[0]
                if address and not address.startswith(('127.', '169.254.')):
                    addresses.add(address)
            finally:
                probe.close()
        except OSError:
            pass
        try:
            for address in socket.gethostbyname_ex(socket.gethostname())[2]:
                if address and not address.startswith(('127.', '169.254.')):
                    addresses.add(address)
        except OSError:
            pass
        return sorted(addresses)

    def _server_status_text(self) -> str:
        port = os.environ.get('PORT', '5000')
        if self._server_error:
            return f'حالة الخادم: متوقف — {self._server_error}'
        if self._server_thread and self._server_thread.is_alive():
            computer = f'رابط الكمبيوتر: http://127.0.0.1:{port}/'
            host = os.environ.get('MARZOUQIFLIX_HOST', '127.0.0.1').strip() or '127.0.0.1'
            if host in {'0.0.0.0', '::'}:
                phones = [f'رابط الهاتف: http://{address}:{port}/live' for address in self._lan_ipv4_addresses()]
                phone_text = '\\n'.join(phones) if phones else 'رابط الهاتف: لم يُكتشف عنوان IPv4 حاليًا'
            elif host not in {'127.0.0.1', 'localhost'}:
                phone_text = f'رابط الهاتف: http://{host}:{port}/live'
            else:
                phone_text = 'الوصول عبر الهاتف معطّل؛ اضبط MARZOUQIFLIX_HOST على شبكة موثوقة.'
            return f'حالة الخادم: يعمل\\n{computer}\\n{phone_text}'
        return f'حالة الخادم: متوقف\\nرابط الكمبيوتر: http://127.0.0.1:{port}/'

    def show_server_links(self, *_args) -> None:
        self._notify('MarzouqiFlix — حالة الخادم', self._server_status_text())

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
        if not automatic:
            self._set_update_state(phase="check", status="checking", error=None,
                                   started_at=self._update_timestamp(), completed_at=None)
        def work() -> None:
            try:
                release = fetch_latest_release(APP_HOME, force=not automatic)
                self._latest_release = release
                safe_release = self._safe_release(release)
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
                if release is None:
                    self._set_update_state(phase="check", status="idle", release=None,
                                           latest_version=None, completed_at=self._update_timestamp(), error=None)
                elif not is_newer_version(release["version"], read_local_version(APP_HOME)):
                    self._set_update_state(phase="check", status="up_to_date", release=safe_release,
                                           current_version=read_local_version(APP_HOME), latest_version=safe_release.get("version") if safe_release else None,
                                           completed_at=self._update_timestamp(), error=None)
                elif release_has_bundle(release):
                    self._set_update_state(phase="check", status="update_available", release=safe_release,
                                           current_version=read_local_version(APP_HOME), latest_version=safe_release.get("version") if safe_release else None,
                                           completed_at=self._update_timestamp(), error=None)
                else:
                    self._set_update_state(phase="check", status="bundle_unavailable", release=safe_release,
                                           completed_at=self._update_timestamp(), error=None)
                if self.icon:
                    self.icon.update_menu()
            except Exception as exc:
                self._log_error(f"فشل فحص التحديثات: {exc}")
                self._set_update_state(phase="check", status="error", error=str(exc),
                                       completed_at=self._update_timestamp())
                self._add_update_history("فشل فحص التحديثات", "error")
                if not automatic:
                    self._notify("فشل فحص التحديثات", str(exc))
            finally:
                self._update_lock.release()
        threading.Thread(target=work, name="MarzouqiFlix-Update-Check", daemon=True).start()

    def download_update(self, *_args) -> None:
        if not self._update_lock.acquire(blocking=False):
            self._set_update_state(status="error", phase="download", error="انتظر انتهاء فحص أو تنزيل التحديث الحالي.",
                                   completed_at=self._update_timestamp())
            self._notify("التحديث", "انتظر انتهاء فحص أو تنزيل التحديث الحالي.")
            return
        self._set_update_state(phase="download", status="queued", error=None,
                               downloaded_bytes=0, total_bytes=0, percentage=0.0,
                               speed_bytes_per_second=0.0, remaining_seconds=None,
                               started_at=self._update_timestamp(), completed_at=None)
        def work() -> None:
            try:
                release = self._latest_release
                if not release or not is_newer_version(release.get("version", "0.0.0"), read_local_version(APP_HOME)):
                    release = fetch_latest_release(APP_HOME, force=True)
                    self._latest_release = release
                if not release or not is_newer_version(release.get("version", "0.0.0"), read_local_version(APP_HOME)):
                    self._set_update_state(status="up_to_date", phase="check", release=self._safe_release(release),
                                           latest_version=(release or {}).get("version"), completed_at=self._update_timestamp())
                    self._notify("التحديث", "لا يوجد إصدار أحدث متاح حاليًا.")
                    return
                if not release_has_bundle(release):
                    self._set_update_state(status="bundle_unavailable", phase="check",
                                           release=self._safe_release(release), latest_version=release.get("version"),
                                           completed_at=self._update_timestamp())
                    self._notify("التحديث غير جاهز", "الإصدار منشور لكن حزمة Windows وملف التحقق غير متوفرين.")
                    return
                self._notify("جارٍ تنزيل التحديث", f"الإصدار {release['version']} — قد يستغرق التنزيل بعض الوقت.")
                self._set_update_state(phase="download", status="downloading", release=self._safe_release(release),
                                       error=None)

                def progress(downloaded, total, speed, remaining):
                    downloaded = max(0, int(downloaded))
                    total = max(0, int(total))
                    percentage = (downloaded * 100.0 / total) if total > 0 else 0.0
                    self._set_update_state(downloaded_bytes=downloaded, total_bytes=total,
                                           percentage=round(min(100.0, percentage), 2),
                                           speed_bytes_per_second=float(speed or 0.0),
                                           remaining_seconds=(int(remaining) if remaining is not None else None))

                bundle = download_verified_bundle(release, progress_callback=progress)
                self._set_update_state(phase="verify", status="verifying", percentage=100.0,
                                       downloaded_bytes=self._update_state["total_bytes"])
                self._set_update_state(phase="install", status="installing", percentage=100.0,
                                       downloaded_bytes=self._update_state["total_bytes"])
                if not self.stop_server(notify=False):
                    raise UpdateError("لم يتوقف الخادم بالكامل؛ أُجّل التحديث لحماية قاعدة البيانات.")
                launch_staged_updater(bundle, APP_HOME, os.getpid(), release["version"])
                self._history(f"بدأ تثبيت الإصدار {release['version']} بعد التحقق من SHA-256.", release.get("body", ""))
                self._set_update_state(phase="install", status="install_started", release=self._safe_release(release),
                                       target_version=str(release["version"]).removeprefix("v"),
                                       installation_started=True, external_verification_required=True,
                                       completed_at=None)
                self._notify("جارٍ تثبيت التحديث", "سيُغلق التطبيق ويُعاد تشغيله تلقائيًا بعد التثبيت.")
                self._closing.set()
                if self.icon:
                    self.icon.stop()
            except Exception as exc:
                self._log_error(f"فشل تنزيل/تثبيت التحديث: {exc}\n{traceback.format_exc()}")
                self._set_update_state(status="error", phase="error", error=str(exc),
                                       completed_at=self._update_timestamp())
                self._add_update_history("فشل التنزيل أو التثبيت", "error")
                self._notify("فشل التحديث", str(exc))
            finally:
                self._update_lock.release()
        threading.Thread(target=work, name="MarzouqiFlix-Update-Download", daemon=True).start()

    def _auto_update_loop(self) -> None:
        # Avoid a burst of API requests immediately after launch; then poll by configured interval.
        while not self._closing.wait(20):
            settings = self.get_update_settings()
            if settings.get("auto_check_enabled") is True:
                self.check_updates(automatic=True)
            break
        while not self._closing.wait(max(1, int(self.get_update_settings().get("check_interval_hours", 12))) * 60 * 60):
            settings = self.get_update_settings()
            if settings.get("auto_check_enabled") is True:
                self.check_updates(automatic=True)

    def open_schedule_settings(self, *_args) -> None:
        """Open a native dialog for managing the single per-user scheduled task."""
        if getattr(self, "_schedule_dialog_open", False):
            return
        self._schedule_dialog_open = True

        def show_dialog() -> None:
            try:
                import tkinter as tk
                from tkinter import messagebox, ttk
                import windows_task_scheduler as scheduler

                root = tk.Tk()
                root.title("جدولة تشغيل MarzouqiFlix")
                root.geometry("520x500")
                root.resizable(False, False)
                config = scheduler.load_settings(APP_HOME)
                enabled_var = tk.BooleanVar(value=bool(config.get("enabled")))
                time_var = tk.StringVar(value=config.get("time", "09:00"))
                day_vars = {day: tk.BooleanVar(value=day in config.get("days", [])) for day in scheduler.WEEKDAYS}
                frame = ttk.Frame(root, padding=18)
                frame.pack(fill="both", expand=True)
                ttk.Label(frame, text="جدولة التشغيل التلقائي", font=("Segoe UI", 14, "bold")).pack(anchor="e")
                ttk.Checkbutton(frame, text="تفعيل الجدولة", variable=enabled_var).pack(anchor="e", pady=(10, 6))
                ttk.Label(frame, text="موعد التشغيل").pack(anchor="e")
                modes = [("logon", "عند تسجيل الدخول"), ("startup", "عند بدء Windows"),
                         ("daily", "يومياً"), ("weekly", "أيام محددة من الأسبوع")]
                mode_box = ttk.Combobox(frame, state="readonly", values=[label for _, label in modes], justify="right")
                mode_box.pack(fill="x", pady=(4, 8))
                mode_box.current(next((i for i, (key, _label) in enumerate(modes) if key == config.get("mode")), 0))
                ttk.Label(frame, text="الوقت للنمط اليومي/الأسبوعي (24 ساعة، HH:MM)").pack(anchor="e")
                ttk.Entry(frame, textvariable=time_var, justify="right").pack(fill="x", pady=(4, 8))
                ttk.Label(frame, text="أيام الأسبوع (للنمط الأسبوعي)").pack(anchor="e")
                days_frame = ttk.Frame(frame)
                days_frame.pack(fill="x", pady=(4, 8))
                day_labels = {"monday": "الاثنين", "tuesday": "الثلاثاء", "wednesday": "الأربعاء",
                              "thursday": "الخميس", "friday": "الجمعة", "saturday": "السبت", "sunday": "الأحد"}
                for index, (day, _english) in enumerate(scheduler.WEEKDAYS.items()):
                    ttk.Checkbutton(days_frame, text=day_labels[day], variable=day_vars[day]).grid(
                        row=index // 4, column=index % 4, sticky="e", padx=4, pady=3)
                status_text = tk.StringVar()

                def update_status() -> None:
                    status = scheduler.get_status()
                    if not status.get("supported"):
                        status_text.set("حالة الجدولة: متاحة على Windows فقط.")
                        return
                    state = "مفعّلة" if status.get("exists") and status.get("enabled") else ("معطّلة" if status.get("exists") else "غير موجودة")
                    status_text.set(f"الحالة: {state} · التشغيل التالي: {status.get('next_run') or 'لا يوجد موعد قادم'}")

                ttk.Label(frame, textvariable=status_text, wraplength=480, justify="right").pack(anchor="e", pady=(8, 12))
                update_status()

                def selected_settings() -> dict:
                    selected = mode_box.current()
                    mode = modes[selected][0] if selected >= 0 else "logon"
                    return {"enabled": bool(enabled_var.get()), "mode": mode, "time": time_var.get().strip(),
                            "days": [day for day, variable in day_vars.items() if variable.get()]}

                def save() -> None:
                    current = selected_settings()
                    if getattr(sys, "frozen", False):
                        command, arguments = sys.executable, ""
                    else:
                        command, arguments = sys.executable, f'"{APP_HOME / "desktop_manager.py"}"'
                    result = scheduler.save_settings(current, app_home=APP_HOME, command=command,
                                                     arguments=arguments, working_directory=str(APP_HOME))
                    if not result.get("ok"):
                        messagebox.showerror("تعذر حفظ الجدولة", result.get("error", "خطأ غير معروف"), parent=root)
                        return
                    messagebox.showinfo("الجدولة", "تم تحديث المهمة الموحدة." if current["enabled"] else "تم تعطيل الجدولة.", parent=root)
                    update_status()

                def cancel_task() -> None:
                    if not messagebox.askyesno("إلغاء الجدولة", "حذف مهمة التشغيل المجدولة؟ لن تُحذف ملفات التطبيق أو البيانات.", parent=root):
                        return
                    result = scheduler.cancel_task(app_home=APP_HOME)
                    if not result.get("ok"):
                        messagebox.showerror("تعذر إلغاء الجدولة", result.get("error", "خطأ غير معروف"), parent=root)
                        return
                    enabled_var.set(False)
                    messagebox.showinfo("الجدولة", "أُلغيت المهمة المجدولة.", parent=root)
                    update_status()

                buttons = ttk.Frame(frame)
                buttons.pack(fill="x", side="bottom", pady=(8, 0))
                ttk.Button(buttons, text="إلغاء المهمة", command=cancel_task).pack(side="left")
                ttk.Button(buttons, text="حفظ / تحديث الجدول", command=save).pack(side="right")
                root.protocol("WM_DELETE_WINDOW", root.destroy)
                root.mainloop()
            except Exception as exc:
                self._notify("تعذر فتح إعداد الجدولة", str(exc))
            finally:
                self._schedule_dialog_open = False

        threading.Thread(target=show_dialog, name="MarzouqiFlix-Schedule-Dialog", daemon=True).start()

    def _menu(self) -> Menu:
        return Menu(
            MenuItem("🏠 فتح التطبيق", self.open_app, default=True),
            MenuItem('🌐 روابط الاتصال والخادم', self.show_server_links),
            Menu.SEPARATOR,
            MenuItem("🔄 فحص التحديثات", self.check_updates),
            MenuItem("⬇️ تحميل التحديث", self.download_update, enabled=lambda _item: self._has_update()),
            MenuItem("🔔 سجل التحديثات", self.open_update_history),
            MenuItem("⏰ جدولة التشغيل التلقائي…", self.open_schedule_settings),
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
    instance_lock = SingleInstanceLock()
    try:
        if not instance_lock.acquire():
            return 0
    except Exception as exc:
        log = APP_HOME / "logs" / "manager.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as handle:
            handle.write(f"تعذر إنشاء قفل النسخة الواحدة: {exc}\n")
        return 1
    try:
        TrayManager().run()
        return 0
    except Exception as exc:
        log = APP_HOME / "logs" / "manager.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as handle:
            handle.write(f"[{yemen_now().isoformat(timespec='seconds')}] FATAL {exc}\n")
            handle.write(traceback.format_exc() + "\n")
        return 1
    finally:
        instance_lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
