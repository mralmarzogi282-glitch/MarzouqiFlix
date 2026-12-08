"""GitHub Releases updater and isolated Windows installer for MarzouqiFlix."""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

import requests

from local_time import yemen_now
from runtime_paths import APP_HOME, ensure_user_directories

REPOSITORY = "mralmarzogi282-glitch/MarzouqiFlix"
RELEASES_API = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
BUNDLE_NAME = "MarzouqiFlix-Windows-x64.zip"
CHECKSUM_NAME = BUNDLE_NAME + ".sha256"
MAIN_EXE = "MarzouqiFlix.exe"
UPDATER_EXE = "MarzouqiFlix_Updater.exe"
VERSION_FILE = "VERSION.txt"
ALLOWED_BUNDLE_FILES = {MAIN_EXE, UPDATER_EXE, VERSION_FILE}
MAX_BUNDLE_SIZE = 1_500_000_000
MAX_MEMBER_SIZE = 700_000_000


class UpdateError(RuntimeError):
    pass


def _state_file(root: Path = APP_HOME) -> Path:
    return root / "config" / "update_state.json"


def _read_state(root: Path = APP_HOME) -> dict[str, Any]:
    try:
        value = json.loads(_state_file(root).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def inventory_valid_previous_files(root: Path) -> list[dict[str, Any]]:
    inventory = []
    for name in (MAIN_EXE, UPDATER_EXE, VERSION_FILE):
        path = root / (name + ".previous")
        if not path.is_file():
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        inventory.append({"name": path.name, "size": size})
    return inventory


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def read_local_version(root: Path = APP_HOME) -> str:
    try:
        value = (root / VERSION_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        value = "0.0.0"
    return value.removeprefix("v").strip() or "0.0.0"


def _version_tuple(value: str) -> tuple[int, ...]:
    normalized = value.strip().removeprefix("v")
    parts = normalized.split(".")
    if len(parts) not in (3, 4) or any(not part.isdigit() for part in parts):
        raise UpdateError(f"صيغة رقم الإصدار غير مدعومة: {value}")
    return tuple(int(part) for part in parts)


def is_newer_version(candidate: str, current: str) -> bool:
    return _version_tuple(candidate) > _version_tuple(current)


def fetch_latest_release(root: Path = APP_HOME, *, force: bool = False) -> dict[str, Any] | None:
    """Fetch the latest stable release, honoring GitHub ETags and a short cache."""
    state = _read_state(root)
    now = int(time.time())
    cached = state.get("release")
    checked_at = int(state.get("checked_at", 0) or 0)
    if not force and isinstance(cached, dict) and now - checked_at < 3600:
        return cached

    headers = {"Accept": "application/vnd.github+json", "User-Agent": "MarzouqiFlix-Updater"}
    if state.get("etag"):
        headers["If-None-Match"] = str(state["etag"])
    try:
        response = requests.get(RELEASES_API, headers=headers, timeout=(8, 25))
    except requests.RequestException as exc:
        raise UpdateError(f"تعذر الاتصال بـGitHub: {exc}") from exc

    if response.status_code == 304:
        state["checked_at"] = now
        _write_json_atomic(_state_file(root), state)
        return cached if isinstance(cached, dict) else None
    if response.status_code == 404:
        state.update({"checked_at": now, "release": None, "etag": response.headers.get("ETag")})
        _write_json_atomic(_state_file(root), state)
        return None
    if response.status_code == 403 and response.headers.get("X-RateLimit-Remaining") == "0":
        raise UpdateError("بلغ GitHub حد الطلبات المؤقت؛ سيُعاد الفحص لاحقًا.")
    if response.status_code != 200:
        raise UpdateError(f"أعاد GitHub حالة HTTP {response.status_code} أثناء فحص التحديثات.")
    try:
        payload = response.json()
    except ValueError as exc:
        raise UpdateError("تعذرت قراءة بيانات الإصدار من GitHub.") from exc
    if payload.get("draft") or payload.get("prerelease"):
        raise UpdateError("لم يُعثر على إصدار مستقر صالح.")
    tag = str(payload.get("tag_name") or "").strip()
    version = tag.removeprefix("v")
    _version_tuple(version)
    release = {
        "tag": tag,
        "version": version,
        "name": str(payload.get("name") or tag),
        "body": str(payload.get("body") or "لا توجد ملاحظات منشورة لهذا الإصدار."),
        "url": str(payload.get("html_url") or f"https://github.com/{REPOSITORY}/releases/tag/{tag}"),
        "published_at": str(payload.get("published_at") or ""),
        "assets": [
            {
                "name": str(asset.get("name") or ""),
                "url": str(asset.get("browser_download_url") or ""),
                "size": int(asset.get("size") or 0),
            }
            for asset in payload.get("assets", [])
            if isinstance(asset, dict)
        ],
    }
    state.update({"checked_at": now, "etag": response.headers.get("ETag"), "release": release})
    _write_json_atomic(_state_file(root), state)
    return release


def release_has_bundle(release: dict[str, Any]) -> bool:
    names = {item.get("name") for item in release.get("assets", []) if isinstance(item, dict)}
    return BUNDLE_NAME in names and CHECKSUM_NAME in names


def _asset_url(release: dict[str, Any], name: str) -> str:
    for asset in release.get("assets", []):
        if isinstance(asset, dict) and asset.get("name") == name:
            url = str(asset.get("url") or "")
            if url.startswith("https://github.com/") or url.startswith("https://release-assets.githubusercontent.com/"):
                return url
            raise UpdateError(f"رابط ملف الإصدار غير موثوق: {name}")
    raise UpdateError(f"ملف الإصدار المطلوب غير موجود: {name}")


def _download(url: str, destination: Path, *, max_bytes: int,
              progress_callback=None) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = destination.with_suffix(destination.suffix + ".part")
    size = 0
    started = time.monotonic()
    try:
        with requests.get(url, headers={"User-Agent": "MarzouqiFlix-Updater"}, stream=True, timeout=(10, 60)) as response:
            response.raise_for_status()
            declared = int(response.headers.get("Content-Length", "0") or 0)
            if declared > max_bytes:
                raise UpdateError("حجم ملف التحديث يتجاوز الحد الآمن.")
            total = declared if declared > 0 else max_bytes
            if progress_callback:
                progress_callback(0, total, 0.0, None)
            with temp.open("wb") as handle:
                for chunk in response.iter_content(chunk_size=1024 * 1024):
                    if not chunk:
                        continue
                    size += len(chunk)
                    if size > max_bytes:
                        raise UpdateError("حجم ملف التحديث تجاوز الحد الآمن أثناء التنزيل.")
                    handle.write(chunk)
                    elapsed = max(time.monotonic() - started, 0.001)
                    speed = size / elapsed
                    remaining = int(max(total - size, 0) / speed) if speed > 0 and declared > 0 else None
                    if progress_callback:
                        progress_callback(size, declared if declared > 0 else size, speed, remaining)
        os.replace(temp, destination)
    except requests.RequestException as exc:
        temp.unlink(missing_ok=True)
        raise UpdateError(f"فشل تنزيل ملف التحديث: {exc}") from exc
    except Exception:
        temp.unlink(missing_ok=True)
        raise


def download_verified_bundle(release: dict[str, Any], progress_callback=None) -> Path:
    work = Path(tempfile.mkdtemp(prefix="MarzouqiFlix-update-"))
    bundle = work / BUNDLE_NAME
    checksum = work / CHECKSUM_NAME

    bundle_asset = next((item for item in release.get("assets", []) if isinstance(item, dict) and item.get("name") == BUNDLE_NAME), {})
    checksum_asset = next((item for item in release.get("assets", []) if isinstance(item, dict) and item.get("name") == CHECKSUM_NAME), {})
    bundle_declared = max(int(bundle_asset.get("size") or 0), 1)
    checksum_declared = max(int(checksum_asset.get("size") or 0), 1)
    combined_total = bundle_declared + checksum_declared

    def bundle_progress(downloaded, total, speed, remaining):
        if progress_callback:
            combined_remaining = remaining
            if combined_remaining is not None:
                combined_remaining += int(checksum_declared / speed) if speed > 0 else 0
            progress_callback(downloaded, combined_total, speed, combined_remaining)

    def checksum_progress(downloaded, total, speed, remaining):
        if progress_callback:
            progress_callback(bundle_declared + downloaded, combined_total, speed, remaining)

    try:
        _download(_asset_url(release, BUNDLE_NAME), bundle, max_bytes=MAX_BUNDLE_SIZE,
                  progress_callback=bundle_progress)
        _download(_asset_url(release, CHECKSUM_NAME), checksum, max_bytes=16_384,
                  progress_callback=checksum_progress)
        line = checksum.read_text(encoding="utf-8", errors="replace").strip().split()
        if not line or not re.fullmatch(r"[a-fA-F0-9]{64}", line[0]):
            raise UpdateError("ملف التحقق SHA-256 للإصدار غير صالح.")
        hasher = hashlib.sha256()
        with bundle.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                hasher.update(chunk)
        digest = hasher.hexdigest()
        if digest.lower() != line[0].lower():
            raise UpdateError("فشل التحقق من سلامة الحزمة (SHA-256 لا يطابق). أُلغي التحديث.")
        _validate_bundle(bundle)
        bundled_version = _read_bundle_version(bundle)
        if bundled_version != str(release.get("version") or "").removeprefix("v"):
            raise UpdateError("رقم الإصدار داخل الحزمة لا يطابق إصدار GitHub؛ أُلغي التحديث.")
        return bundle
    except Exception:
        shutil.rmtree(work, ignore_errors=True)
        raise


def read_bundle_version(bundle: Path) -> str:
    _validate_bundle(bundle)
    return _read_bundle_version(bundle)


def _read_bundle_version(bundle: Path) -> str:
    try:
        with zipfile.ZipFile(bundle) as archive:
            version = archive.read(VERSION_FILE).decode("utf-8").strip().removeprefix("v")
        _version_tuple(version)
        return version
    except (OSError, UnicodeError, zipfile.BadZipFile, KeyError) as exc:
        raise UpdateError("تعذرت قراءة رقم الإصدار من الحزمة.") from exc


def _validate_bundle(bundle: Path) -> list[zipfile.ZipInfo]:
    try:
        archive = zipfile.ZipFile(bundle)
    except (OSError, zipfile.BadZipFile) as exc:
        raise UpdateError("ملف التحديث ليس أرشيف ZIP صالحًا.") from exc
    with archive:
        entries = archive.infolist()
        names: set[str] = set()
        for item in entries:
            name = item.filename
            if item.is_dir():
                continue
            if name != name.replace("\\", "/") or name.startswith("/") or ".." in Path(name).parts:
                raise UpdateError("تحتوي حزمة التحديث على مسار ملف غير آمن.")
            if name not in ALLOWED_BUNDLE_FILES or name in names:
                raise UpdateError(f"ملف غير متوقع في حزمة التحديث: {name}")
            if item.file_size > MAX_MEMBER_SIZE:
                raise UpdateError(f"حجم ملف داخل الحزمة أكبر من الحد المسموح: {name}")
            names.add(name)
        if names != ALLOWED_BUNDLE_FILES:
            raise UpdateError("الحزمة ناقصة؛ يلزم وجود البرنامج والمحدّث وVERSION.txt.")
        bad = archive.testzip()
        if bad:
            raise UpdateError(f"تعذر التحقق من ملف داخل حزمة التحديث: {bad}")
        return entries


def launch_staged_updater(bundle: Path, install_dir: Path, manager_pid: int,
                          expected_version: str) -> subprocess.Popen:
    entries = _validate_bundle(bundle)
    if _read_bundle_version(bundle) != expected_version.removeprefix("v"):
        raise UpdateError("رقم الإصدار في الحزمة لا يطابق الإصدار الذي أعلن عنه على GitHub.")

    stage = Path(tempfile.mkdtemp(prefix="MarzouqiFlix-installer-"))
    try:
        updater_path = stage / UPDATER_EXE
        with zipfile.ZipFile(bundle) as archive:
            info = next(item for item in entries if item.filename == UPDATER_EXE)
            with archive.open(info) as source, updater_path.open("wb") as target:
                shutil.copyfileobj(source, target)

        if os.name == "nt":
            updater_path.chmod(0o700)
            flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        else:
            flags = 0

        process = subprocess.Popen(
            [str(updater_path), "--install", "--archive", str(bundle), "--target-dir", str(install_dir),
             "--wait-pid", str(manager_pid), "--expected-version", expected_version.removeprefix("v")],
            cwd=str(stage), close_fds=True, creationflags=flags,
        )
        return process
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        if bundle.parent.name.startswith("MarzouqiFlix-update-"):
            shutil.rmtree(bundle.parent, ignore_errors=True)
        raise


def _log_update(root: Path, message: str) -> None:
    try:
        path = root / "logs" / "updater.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = yemen_now().isoformat(timespec="seconds")
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"{stamp} {message}\n")
    except OSError:
        pass


def _wait_for_process(pid: int, timeout_seconds: int = 180) -> None:
    if pid <= 0:
        return
    if os.name == "nt":
        from ctypes import wintypes

        synchronize = 0x00100000
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(synchronize, False, pid)
        if not handle:
            error_code = ctypes.get_last_error()
            if error_code == 87:  # ERROR_INVALID_PARAMETER: the PID has already exited.
                return
            raise UpdateError(f"تعذر فتح عملية البرنامج للتأكد من إغلاقها (Win32={error_code}).")
        try:
            result = kernel32.WaitForSingleObject(handle, timeout_seconds * 1000)
            if result == 0x00000102:
                raise UpdateError("لم يُغلق التطبيق القديم خلال المهلة؛ لم تُستبدل الملفات.")
            if result != 0:
                error_code = ctypes.get_last_error()
                raise UpdateError(f"تعذر التأكد من إغلاق التطبيق قبل التحديث (Win32={error_code}).")
        finally:
            kernel32.CloseHandle(handle)
        return
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except OSError:
            return
        time.sleep(0.25)
    raise UpdateError("لم تُغلق العملية القديمة خلال المهلة.")


def _show_error(message: str) -> None:
    if os.name == "nt":
        try:
            from ctypes import wintypes
            message_box = ctypes.windll.user32.MessageBoxW
            message_box.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
            message_box.restype = ctypes.c_int
            message_box(None, message, "MarzouqiFlix — فشل التحديث", 0x10)
            return
        except Exception:
            pass
    print(message, file=sys.stderr)


def apply_update(bundle: Path, install_dir: Path, wait_pid: int, expected_version: str | None = None) -> None:
    install_dir = install_dir.resolve()
    names = {item.filename for item in _validate_bundle(bundle) if not item.is_dir()}
    stage = Path(tempfile.mkdtemp(prefix="MarzouqiFlix-stage-"))
    replaced: list[tuple[Path, Path | None]] = []
    try:
        with zipfile.ZipFile(bundle) as archive:
            for name in names:
                target = stage / name
                with archive.open(name) as source, target.open("wb") as output:
                    shutil.copyfileobj(source, output)
        version = (stage / VERSION_FILE).read_text(encoding="utf-8").strip()
        _version_tuple(version)
        if expected_version and version != expected_version.removeprefix("v"):
            raise UpdateError("رقم الإصدار داخل الحزمة لا يطابق الإصدار المتوقع؛ لم تُستبدل الملفات.")
        _wait_for_process(wait_pid)
        install_dir.mkdir(parents=True, exist_ok=True)
        (install_dir / "logs").mkdir(parents=True, exist_ok=True)
        for name in (MAIN_EXE, UPDATER_EXE, VERSION_FILE):
            source = stage / name
            target = install_dir / name
            if not source.is_file():
                raise UpdateError(f"ملف التحديث مفقود: {name}")
            temp_target = target.with_name(target.name + ".new")
            backup_target = target.with_name(target.name + ".previous")
            shutil.copy2(source, temp_target)
            old = None
            if target.exists():
                if backup_target.exists():
                    backup_target.unlink()
                os.replace(target, backup_target)
                old = backup_target
            try:
                os.replace(temp_target, target)
            except Exception:
                if old and old.exists():
                    os.replace(old, target)
                raise
            replaced.append((target, old))
        _log_update(install_dir, f"SUCCESS installed version {version}; user data folders were not modified")
        executable = install_dir / MAIN_EXE
        if not executable.is_file():
            raise UpdateError("اكتمل نسخ الملفات لكن تعذر العثور على التطبيق لتشغيله مجددًا.")
        flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200) if os.name == "nt" else 0
        subprocess.Popen([str(executable)], cwd=str(install_dir), close_fds=True, creationflags=flags)
        for _target, old in replaced:
            if old and old.exists():
                try:
                    old.unlink()
                except OSError:
                    pass
    except Exception as exc:
        for target, old in reversed(replaced):
            try:
                if old and old.exists():
                    target.unlink(missing_ok=True)
                    os.replace(old, target)
            except OSError:
                pass
        _log_update(install_dir, f"ERROR update failed: {exc}")
        raise
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        if bundle.parent.name.startswith("MarzouqiFlix-update-"):
            shutil.rmtree(bundle.parent, ignore_errors=True)


def _write_completion_marker(install_dir: Path, version: str) -> None:
    marker = install_dir / "logs" / "update-completion.json"
    _write_json_atomic(marker, {
        "status": "success",
        "version": version.removeprefix("v"),
        "completed_at": yemen_now().isoformat(timespec="seconds"),
    })


def _main() -> int:
    parser = argparse.ArgumentParser(description="MarzouqiFlix Windows updater")
    parser.add_argument("--install", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--target-dir", type=Path, required=True)
    parser.add_argument("--wait-pid", type=int, default=0)
    parser.add_argument("--expected-version", required=True)
    args = parser.parse_args()
    try:
        apply_update(args.archive, args.target_dir, args.wait_pid, args.expected_version)
        _write_completion_marker(args.target_dir, args.expected_version)
        return 0
    except Exception as exc:
        _log_update(args.target_dir, f"ERROR {exc}")
        _show_error(str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(_main())
