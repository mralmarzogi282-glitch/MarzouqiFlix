# app.py - النسخة الكاملة مع إضافة تصنيفات الأنواع (genre_class)
from flask import Flask, request, jsonify, render_template, session, redirect, send_from_directory, send_file, g
from werkzeug.serving import make_server
import os
import atexit
import ctypes
import json
import sys
import time
import hashlib
import glob
import base64
import subprocess
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from runtime_paths import (APP_HOME, ensure_user_directories, get_database_path, get_settings_path, get_backup_directory, get_hls_root, resolve_app_path)
from local_time import to_yemen, yemen_now, yemen_tzinfo

ensure_user_directories()


def force_utf8_stdio():
    """Ensure the process can print Arabic text even on Windows hosts with a non-UTF-8 console."""
    os.environ.setdefault('PYTHONIOENCODING', 'utf-8')
    os.environ.setdefault('PYTHONUTF8', '1')
    try:
        if hasattr(sys.stdout, 'reconfigure'):
            sys.stdout.reconfigure(encoding='utf-8', errors='replace', line_buffering=True)
        if hasattr(sys.stderr, 'reconfigure'):
            sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass


force_utf8_stdio()
import sqlite3
import threading
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor, as_completed
import time
import uuid
import secrets
import hmac
import mimetypes
from urllib.parse import quote, unquote, urlsplit, urlencode
from urllib.request import Request as URLRequest, urlopen
from urllib.error import HTTPError, URLError
import math
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from sports_news_service import get_sports_news
import re
import socket
from typing import List, Dict, Any, Optional
import logging
from logging.handlers import RotatingFileHandler
try:
    from dotenv import load_dotenv
    load_dotenv(APP_HOME / '.env')
except ImportError:
    pass
import sportapi_service
from central_error_service import log_error, read_errors
mimetypes.add_type('video/x-flv', '.flv')
mimetypes.add_type('video/mp2t', '.ts')
mimetypes.add_type('video/mp4', '.m4v')
mimetypes.add_type('video/x-msvideo', '.avi')
mimetypes.add_type('video/x-matroska', '.mkv')
try:
    from pywebpush import webpush, WebPushException
except ImportError:
    webpush = None
    WebPushException = Exception
from library_service import (
    AUDIO_EXTENSIONS, BOOK_EXTENSIONS, IMAGE_EXTENSIONS, VIDEO_EXTENSIONS,
    get_library_media_path, import_legacy_libraries, init_library_schema,
    is_within_root, normalize_existing_root, scan_library,
)
from tmdb_service import TMDBClient, TMDBError, IMAGE_BASE
from backup_database import (
    BACKUP_LOCK, check_database_integrity, create_database_backup, restore_database_backup,
    recover_unfinished_restore,
)
import hls_service

app = Flask(__name__)

# Persistent session signing key; environment override is optional.
SECRET_ENV = os.environ.get('FLASK_SECRET_KEY', '').strip()
SECRET_FILE = APP_HOME / 'config' / 'flask-secret.key'
if SECRET_ENV:
    app.secret_key = SECRET_ENV
else:
    SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
    try:
        if SECRET_FILE.exists():
            app.secret_key = SECRET_FILE.read_text(encoding='ascii').strip() or None
        else:
            app.secret_key = secrets.token_urlsafe(48)
            fd = os.open(str(SECRET_FILE), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w', encoding='ascii') as key_file:
                key_file.write(app.secret_key + '\n')
    except OSError:
        app.secret_key = secrets.token_urlsafe(48)
if not app.secret_key:
    app.secret_key = secrets.token_urlsafe(48)

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=(os.environ.get('FLASK_COOKIE_SECURE', '').strip().lower() in {'1','true','yes','on'}),
    SESSION_COOKIE_NAME='marzouqiflix_session',
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
)

LOGIN_ATTEMPT_LOCK = threading.RLock()
LOGIN_ATTEMPTS = {}
LOGIN_MAX_FAILURES = 5
LOGIN_LOCKOUT_SECONDS = 15 * 60

def _client_key():
    # X-Forwarded-For is client-controlled unless a trusted proxy is configured.
    ip = request.remote_addr or 'unknown'
    username = str(request.form.get('username') or '').strip().lower()
    return f'{ip}|{username}'

def _csrf_token():
    token = session.get('_csrf_token')
    if not token:
        token = secrets.token_urlsafe(32)
        session['_csrf_token'] = token
    return token

@app.context_processor
def inject_csrf_token():
    return {'csrf_token': _csrf_token()}

@app.before_request
def _apply_request_security():
    secure_cookie = bool(app.config.get('SESSION_COOKIE_SECURE') or request.is_secure or os.environ.get('FLASK_COOKIE_SECURE', '').strip().lower() in {'1','true','yes','on'})
    app.config['SESSION_COOKIE_SECURE'] = secure_cookie
    if request.method in {'POST','PUT','PATCH','DELETE'}:
        supplied = request.headers.get('X-CSRFToken') or request.form.get('_csrf_token')
        if session.get('logged_in') and supplied != _csrf_token():
            return jsonify({'error': 'Invalid CSRF token; reload the page and try again.'}), 403
        if not session.get('logged_in'):
            origin = request.headers.get('Origin')
            if origin:
                if urlsplit(origin).scheme not in {'http','https'} or origin.rstrip('/') != request.host_url.rstrip('/'):
                    return jsonify({'error': 'CSRF request origin validation failed.'}), 403
            if request.endpoint == 'login' and supplied != _csrf_token():
                return jsonify({'error': 'Invalid CSRF token; reload the page and try again.'}), 403

@app.after_request
def _security_headers(response):
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'DENY')
    response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    response.headers.setdefault('Permissions-Policy', 'camera=(), microphone=(), geolocation=()')
    response.headers.setdefault('Cross-Origin-Opener-Policy', 'same-origin')
    response.headers.setdefault('Content-Security-Policy', "default-src 'self' https: data: blob:; script-src 'self' 'unsafe-inline' https:; style-src 'self' 'unsafe-inline' https:; img-src 'self' data: blob: https:; media-src 'self' data: blob: https:; connect-src 'self' https: ws: wss:")
    if request.is_secure:
        response.headers.setdefault('Strict-Transport-Security', 'max-age=31536000; includeSubDomains')
    if request.path.startswith('/admin') or request.path.startswith('/api/admin'):
        response.headers.setdefault('Cache-Control', 'no-store, no-cache, must-revalidate, private')
    return response

@app.context_processor
def inject_branding_assets():
    logo_path = APP_HOME / 'data' / 'branding' / 'logo.png'
    if not logo_path.is_file():
        logo_path = Path(app.static_folder) / 'img' / 'logo.png'
    try:
        logo_version = os.stat(logo_path).st_mtime_ns
    except OSError:
        logo_version = 0
    return {'site_logo_url': f'/static/img/logo.png?v={logo_version}'}


@app.before_request
def _serve_persistent_branding():
    """Overlay uploaded logo/icons from writable user data on bundled static assets."""
    match = re.fullmatch(r'/static/img/(logo\.png|app-icon-(?:96|144|180|192|384|512)\.png)', request.path)
    if not match:
        return None
    custom_path = APP_HOME / 'data' / 'branding' / match.group(1)
    if custom_path.is_file():
        return send_file(custom_path, mimetype='image/png', conditional=True, max_age=0)
    return None

# Restore maintenance briefly rejects new requests and waits for requests already
# using SQLite to finish before atomically replacing the database file.
DB_RESTORE_CONDITION = threading.Condition(threading.RLock())
DB_ACTIVE_REQUESTS = 0
DB_RESTORE_IN_PROGRESS = False
DB_RESTORE_STATUS = {'status': 'idle'}
DB_RESTORE_CONFIRMATIONS = {}
UPDATE_CONFIRMATIONS = {}
UPDATE_CONFIRMATION_TTL_SECONDS = 300
DB_RESTORE_AUTO_SYNC_ENABLED = None
DB_RESTORE_CLEANUP_DONE = False
DB_BACKUP_STATUS_LOCK = threading.Lock()
DB_BACKUP_STATUS = {'status': 'idle', 'last_path': None, 'last_error': None}
DB_SCHEDULED_BACKUP_LAST_ATTEMPT = 0.0


@app.before_request
def _guard_database_restore_maintenance():
    global DB_ACTIVE_REQUESTS
    endpoint = request.endpoint
    if endpoint in {'admin_database_restore_api', 'admin_database_restore_status_api'}:
        g.database_request_tracked = False
        if endpoint == 'admin_database_restore_status_api':
            return None
    with DB_RESTORE_CONDITION:
        if DB_RESTORE_IN_PROGRESS and endpoint != 'admin_database_restore_status_api':
            return jsonify({'error': 'تجري استعادة قاعدة البيانات؛ أعد المحاولة بعد اكتمالها.'}), 503
        if endpoint not in {'admin_database_restore_api', 'admin_database_restore_status_api'}:
            DB_ACTIVE_REQUESTS += 1
            g.database_request_tracked = True
    return None


@app.teardown_request
def _release_database_request_tracker(_error=None):
    global DB_ACTIVE_REQUESTS
    if getattr(g, 'database_request_tracked', False):
        with DB_RESTORE_CONDITION:
            DB_ACTIVE_REQUESTS = max(0, DB_ACTIVE_REQUESTS - 1)
            DB_RESTORE_CONDITION.notify_all()


# === Smart Playback: FFprobe discovery (metadata only; no conversion) ===
FFPROBE_TIMEOUT_SECONDS = 20


def _find_ffprobe() -> str | None:
    """Find FFprobe in the app bundle; never rely on a machine-wide install."""
    executable = 'ffprobe.exe' if os.name == 'nt' else 'ffprobe'
    candidates = [
        os.environ.get('MARZOUQIFLIX_FFPROBE_PATH'),
        str(APP_HOME / 'tools' / 'ffmpeg' / 'bin' / executable),
        str(APP_HOME / 'ffprobe.exe'),
    ]
    if getattr(sys, 'frozen', False):
        bundle_root = Path(sys._MEIPASS)
        candidates.extend([
            str(bundle_root / 'tools' / 'ffmpeg' / 'bin' / executable),
            str(bundle_root / 'ffprobe.exe'),
        ])
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return candidate
    return None


def _parse_ffprobe_rate(value: str | None) -> float | None:
    """Convert FFprobe rational frame rates such as 24000/1001 to float."""
    if not value or value in {'0/0', 'N/A'}:
        return None
    try:
        numerator, denominator = str(value).split('/', 1)
        denominator_value = float(denominator)
        if denominator_value == 0:
            return None
        return round(float(numerator) / denominator_value, 3)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _probe_playback_metadata(media_path: str, ffprobe_path: str | None = None) -> dict:
    """Return bounded, sanitized media metadata from FFprobe."""
    executable = ffprobe_path or _find_ffprobe()
    if not executable:
        raise FileNotFoundError('FFprobe is not available.')

    command = [
        executable, '-v', 'error', '-show_format', '-show_streams',
        '-of', 'json', '-i', media_path,
    ]
    try:
        completed = subprocess.run(
            command, shell=False, capture_output=True, text=True,
            encoding='utf-8', errors='replace',
            timeout=FFPROBE_TIMEOUT_SECONDS, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError('FFprobe inspection timed out.') from exc
    except OSError as exc:
        raise RuntimeError('FFprobe could not be started.') from exc

    if completed.returncode != 0:
        raise ValueError('FFprobe could not read this media file.')
    try:
        payload = json.loads(completed.stdout or '{}')
    except (TypeError, ValueError) as exc:
        raise ValueError('FFprobe returned invalid metadata.') from exc

    fmt = payload.get('format') if isinstance(payload.get('format'), dict) else {}
    streams = payload.get('streams') if isinstance(payload.get('streams'), list) else []
    video_streams = [item for item in streams if isinstance(item, dict) and item.get('codec_type') == 'video']
    audio_streams = [item for item in streams if isinstance(item, dict) and item.get('codec_type') == 'audio']
    subtitle_streams = [item for item in streams if isinstance(item, dict) and item.get('codec_type') == 'subtitle']

    def track_summary(stream: dict) -> dict:
        tags = stream.get('tags') if isinstance(stream.get('tags'), dict) else {}
        return {
            'index': stream.get('index'),
            'codec': stream.get('codec_name'),
            'language': tags.get('language'),
            'title': tags.get('title'),
            'channels': stream.get('channels'),
            'sample_rate': stream.get('sample_rate'),
        }

    primary_video = video_streams[0] if video_streams else {}
    duration_seconds = None
    try:
        duration_value = float(fmt.get('duration'))
        if duration_value >= 0 and duration_value < 10**12:
            duration_seconds = round(duration_value, 3)
    except (TypeError, ValueError, OverflowError):
        pass

    return {
        'format_name': fmt.get('format_name'),
        'duration_seconds': duration_seconds,
        'size_bytes': int(fmt['size']) if str(fmt.get('size') or '').isdigit() else None,
        'video': {
            'codec': primary_video.get('codec_name'),
            'width': primary_video.get('width'),
            'height': primary_video.get('height'),
            'frame_rate': _parse_ffprobe_rate(primary_video.get('avg_frame_rate') or primary_video.get('r_frame_rate')),
            'streams': [track_summary(item) for item in video_streams],
        } if video_streams else None,
        'audio': [track_summary(item) for item in audio_streams],
        'subtitles': [track_summary(item) for item in subtitle_streams],
    }


def _classify_smart_playback(metadata: dict) -> str:
    """Conservative server-side candidate only; browser capability must be checked client-side."""
    format_names = set(str(metadata.get('format_name') or '').lower().split(','))
    video = metadata.get('video') or {}
    video_codec = str(video.get('codec') or '').lower()
    audio_codecs = {str(item.get('codec') or '').lower() for item in metadata.get('audio', [])}
    if not video_codec:
        return 'hls_transcode_candidate'

    mp4_like = bool(format_names & {'mov', 'mp4', 'm4a', '3gp', '3g2', 'mj2'})
    webm_like = 'webm' in format_names
    direct_video = (
        (mp4_like and video_codec == 'h264')
        or (webm_like and video_codec in {'vp8', 'vp9'})
    )
    direct_audio = not audio_codecs or (
        (mp4_like and audio_codecs <= {'aac', 'mp3'})
        or (webm_like and audio_codecs <= {'opus', 'vorbis'})
    )
    if direct_video and direct_audio:
        return 'direct_play_candidate'
    if video_codec in {'h264', 'hevc', 'mpeg4', 'vp8', 'vp9', 'av1'}:
        return 'hls_remux_candidate'
    return 'hls_transcode_candidate'


# === إعدادات التسجيل ===
_log_handlers = [RotatingFileHandler(str(APP_HOME / 'logs' / 'app.log'), maxBytes=5 * 1024 * 1024,
                                    backupCount=3, encoding='utf-8')]
if sys.stdout is not None and sys.stderr is not None:
    _log_handlers.append(logging.StreamHandler())
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=_log_handlers
)
logger = logging.getLogger(__name__)

# === الإعدادات ===
SETTINGS_FILE = str(get_settings_path())
SETTINGS_LOCK_FILE = SETTINGS_FILE + '.lock'
SETTINGS_LOCK = threading.RLock()

if os.name == 'nt':
    import msvcrt  # type: ignore[import-not-found]
else:
    msvcrt = None  # type: ignore[assignment]

PUSH_SUBSCRIPTIONS_FILE = str(APP_HOME / 'data' / 'push-subscriptions.json')
PUSH_SUBSCRIPTIONS_LOCK = threading.RLock()
INITIAL_ADMIN_USERNAME = os.environ.get('ADMIN_USERNAME', 'admin').strip() or 'admin'
APP_THEME_CHOICES = {
    'midnight': 'الليل الذهبي',
    'ocean': 'المحيط الأزرق',
    'emerald': 'الزمرد الأخضر',
    'violet': 'المجرة البنفسجية',
    'pearl': 'اللؤلؤ الفاتح',
}
def get_app_theme_id(settings):
    theme_id = settings.get('app_theme') if isinstance(settings, dict) else None
    return theme_id if isinstance(theme_id, str) and theme_id in APP_THEME_CHOICES else 'midnight'

INITIAL_ADMIN_PASSWORD = os.environ.get('ADMIN_PASSWORD')

_settings_lock_handle = None
_SETTINGS_LOCK_TIMEOUT = 10.0


def acquire_settings_lock():
    """Acquire a reentrant, cross-process lock guarding settings.json.

    The threading.RLock serializes threads inside this process and supports
    nested acquisition (reentrant). The msvcrt/fcntl lock serializes separate
    processes. The OS releases the file lock automatically if a process dies,
    so no manual cleanup of the lock file is required.
    """
    global _settings_lock_handle
    SETTINGS_LOCK.acquire()
    lock_dir = os.path.dirname(SETTINGS_LOCK_FILE) or '.'
    os.makedirs(lock_dir, exist_ok=True)
    handle = None
    if msvcrt is not None:
        handle = open(SETTINGS_LOCK_FILE, 'a+b')
        deadline = time.monotonic() + _SETTINGS_LOCK_TIMEOUT
        while True:
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    handle.close()
                    SETTINGS_LOCK.release()
                    raise RuntimeError(
                        f'تعذر الحصول على قفل الإعدادات خلال {_SETTINGS_LOCK_TIMEOUT} ثانية (PID={os.getpid()}).'
                    )
                time.sleep(0.05)
    _settings_lock_handle = handle


def release_settings_lock():
    """Release the cross-process and in-process settings locks."""
    global _settings_lock_handle
    handle = _settings_lock_handle
    _settings_lock_handle = None
    if handle is not None:
        try:
            handle.seek(0)
            if msvcrt is not None:
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            logger.exception('تعذر تحرير قفل ملف الإعدادات (PID=%s).', os.getpid())
        finally:
            try:
                handle.close()
            except OSError:
                pass
    try:
        SETTINGS_LOCK.release()
    except RuntimeError:
        pass


# === تحويل الوسائط إلى HLS (لدعم الصيغ غير المدعومة أصلاً في المتصفح) ===
HLS_CONVERT_ROOT = APP_HOME / 'data' / 'hls_convert'
HLS_CONVERT_ROOT.mkdir(parents=True, exist_ok=True)

_CONVERSION_JOBS: dict[str, dict] = {}
_CONVERSION_JOBS_LOCK = threading.RLock()
_CONVERSION_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix='hls-convert')
_HLS_START_RATE_LOCK = threading.Lock()
_HLS_START_ATTEMPTS: dict[str, list[float]] = {}
_HLS_START_RATE_WINDOW = 60.0
_HLS_START_RATE_LIMIT = 3


def _hls_start_retry_after(client_ip: str | None = None) -> int | None:
    """Limit expensive anonymous playback conversions without requiring admin access."""
    key = client_ip or 'unknown'
    now = time.monotonic()
    with _HLS_START_RATE_LOCK:
        for existing_key, attempts in list(_HLS_START_ATTEMPTS.items()):
            kept = [stamp for stamp in attempts if now - stamp < _HLS_START_RATE_WINDOW]
            if kept:
                _HLS_START_ATTEMPTS[existing_key] = kept
            else:
                _HLS_START_ATTEMPTS.pop(existing_key, None)
        attempts = _HLS_START_ATTEMPTS.setdefault(key, [])
        if len(attempts) >= _HLS_START_RATE_LIMIT:
            return max(1, int(_HLS_START_RATE_WINDOW - (now - attempts[0])))
        attempts.append(now)
    return None


def _find_ffmpeg() -> str | None:
    executable = 'ffmpeg.exe' if os.name == 'nt' else 'ffmpeg'
    candidates = [
        os.environ.get('MARZOUQIFLIX_FFMPEG_PATH'),
        str(APP_HOME / 'tools' / 'ffmpeg' / 'bin' / executable),
        str(APP_HOME / 'ffmpeg.exe'),
    ]
    if getattr(sys, 'frozen', False):
        candidates.insert(0, str(Path(sys._MEIPASS) / 'tools' / 'ffmpeg' / 'bin' / executable))
        candidates.append(str(Path(sys._MEIPASS) / 'ffmpeg.exe'))
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    return None


def _ffmpeg_available() -> bool:
    return _find_ffmpeg() is not None and _find_ffprobe() is not None


def _conversion_job_payload(job_id: str) -> dict:
    with _CONVERSION_JOBS_LOCK:
        job = _CONVERSION_JOBS.get(job_id)
        if not job:
            return {'status': 'unavailable', 'job_id': job_id}
        return {
            'status': job['status'],
            'job_id': job_id,
            'content_id': job['content_id'],
            'error': job.get('error'),
            'manifest_url': job.get('manifest_url'),
            'started_at': job.get('started_at'),
            'updated_at': job.get('updated_at'),
            'progress': job.get('progress'),
            'completion': job.get('completion'),
        }


def _run_hls_conversion(job_id: str, content_id: int) -> None:
    cancel_event = None
    try:
        from tools.transcode_hls import TranscodeError, transcode
        with _CONVERSION_JOBS_LOCK:
            job = _CONVERSION_JOBS.get(job_id)
            if not job:
                return
            cancel_event = job['cancel_event']
            job['status'] = 'running'
            job['updated_at'] = datetime.now(timezone.utc).isoformat()
        if cancel_event.is_set():
            raise TranscodeError('Conversion canceled')
        result = transcode(content_id, str(DB_PATH), cancel_event)
        with _CONVERSION_JOBS_LOCK:
            job = _CONVERSION_JOBS[job_id]
            job['status'] = 'ready'
            job['manifest_url'] = result.get('manifest_url')
            job['done'] = True
            job['done_at'] = datetime.now(timezone.utc).isoformat()
            job['updated_at'] = job['done_at']
    except (Exception, BaseException) as exc:
        if isinstance(exc, BaseException) and not isinstance(exc, Exception):
            raise
        canceled = bool(cancel_event and cancel_event.is_set())
        with _CONVERSION_JOBS_LOCK:
            job = _CONVERSION_JOBS[job_id]
            job['status'] = 'canceled' if canceled else 'failed'
            job['error'] = None if canceled else str(exc)
            job['done'] = True
            job['done_at'] = datetime.now(timezone.utc).isoformat()
            job['updated_at'] = job['done_at']
        if not canceled:
            log_error(APP_HOME / 'logs', 'hls_convert', exc)


def _cleanup_old_conversions(max_age_hours: int = 6):
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
    with _CONVERSION_JOBS_LOCK:
        for job_id in list(_CONVERSION_JOBS.keys()):
            job = _CONVERSION_JOBS[job_id]
            if job.get('done') and job.get('done_at'):
                try:
                    done_dt = datetime.fromisoformat(job['done_at'])
                except Exception:
                    continue
                if done_dt < cutoff:
                    _CONVERSION_JOBS.pop(job_id, None)


def _create_initial_settings():
    (APP_HOME / 'data').mkdir(parents=True, exist_ok=True)
    credentials_path = APP_HOME / 'data' / 'admin-initial-credentials.txt'
    password = INITIAL_ADMIN_PASSWORD
    if not password:
        if credentials_path.exists():
            with credentials_path.open('r', encoding='utf-8') as f:
                password = f.read().strip()
        else:
            password = secrets.token_urlsafe(24)
            fd = os.open(str(credentials_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                f.write(password + '\n')
            logger.info('تم إنشاء كلمة مرور أولية للمشرف؛ راجع data/admin-initial-credentials.txt وغيّرها بعد تسجيل الدخول.')
    initial = {
        'admin_username': INITIAL_ADMIN_USERNAME,
        'admin_password_hash': generate_password_hash(password, method='pbkdf2:sha256'),
        'libraries': [],
        'api_key': '',
        'auto_sync_enabled': True,
        'database_backup_enabled': True,
        'database_backup_interval_hours': 24,
        'database_backup_keep_count': 30,
        'database_backup_on_new_content': True,
    }
    # يُفترض أنناalready نحمل القفل عند استدعاء هذه الدالة من _read_settings_file_locked.
    _write_settings_locked(initial)
    return initial


def _read_settings_file_locked():
    if not os.path.exists(SETTINGS_FILE):
        return _create_initial_settings()
    last_exc = None
    for attempt in range(2):
        try:
            with open(SETTINGS_FILE, 'r', encoding='utf-8-sig') as f:
                settings = json.load(f)
            if not isinstance(settings, dict):
                raise ValueError('The settings JSON root must be an object.')
            return settings
        except (json.JSONDecodeError, UnicodeError, ValueError) as exc:
            last_exc = exc
            logger.error(
                'محاولة %s لقراءة %s فشلت (PID=%s، Thread=%s): %s',
                attempt + 1, SETTINGS_FILE, os.getpid(), threading.get_ident(), exc,
            )
            if attempt == 0:
                time.sleep(0.1)
                continue
    # فشل القراءة بشكل مؤكد بعد إعادة المحاولة: لا ننقل الملف إلى .corrupt
    # ولا نستبدله بإعدادات افتراضية حتى لا نفقد بيانات المستخدم.
    logger.critical(
        'تعذر قراءة ملف الإعدادات %s بعد إعادة المحاولة (PID=%s، Thread=%s). '
        'لن يتم استبدال الملف تلقائياً للحفاظ على البيانات.',
        SETTINGS_FILE, os.getpid(), threading.get_ident(),
    )
    raise RuntimeError(
        f'تعذر قراءة {SETTINGS_FILE}؛ الملف محفوظ كما هو ولم يُستبدل.'
    ) from last_exc


def load_settings():
    acquire_settings_lock()
    try:
        return _read_settings_file_locked()
    finally:
        release_settings_lock()


def save_settings(s):
    if not isinstance(s, dict):
        raise TypeError('Settings must be a JSON object')
    acquire_settings_lock()
    try:
        if os.path.exists(SETTINGS_FILE):
            merged = _read_settings_file_locked()
        else:
            merged = {}
        merged.update(s)
        _write_settings_locked(merged)
        return dict(merged)
    finally:
        release_settings_lock()


def update_settings(updates=None, remove_keys=None):
    """Atomically merge updates and removals while preserving unknown/custom keys."""
    updates = updates if isinstance(updates, dict) else {}
    removals = set(remove_keys or ())
    acquire_settings_lock()
    try:
        merged = _read_settings_file_locked()
        merged.update(updates)
        for key in removals:
            merged.pop(key, None)
        _write_settings_locked(merged)
        return dict(merged)
    finally:
        release_settings_lock()


def _write_settings_locked(s):
    """يُفترض أن يُستدعى فقط من داخل acquire_settings_lock()."""
    settings_dir = os.path.dirname(SETTINGS_FILE) or str(APP_HOME / 'data')
    os.makedirs(settings_dir, exist_ok=True)
    temporary_path = f'{SETTINGS_FILE}.{os.getpid()}.{threading.get_ident()}.tmp'
    try:
        with open(temporary_path, 'w', encoding='utf-8') as f:
            json.dump(s, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary_path, SETTINGS_FILE)
    finally:
        if os.path.exists(temporary_path):
            try:
                os.remove(temporary_path)
            except OSError:
                pass
    if os.name != 'nt':
        try:
            os.chmod(SETTINGS_FILE, 0o600)
        except OSError:
            pass



LIVE_DEFAULT_CHANNELS = [{
    'id': 1,
    'title': 'قناة المسيرة',
    'category': 'أخبار',
    'logo': '',
    'url': 'https://live.cdnbridge.tv/Almasirah/Almasirah_all/playlist.m3u8',
}]
# All Yemen-local calendar and display values use bundled Asia/Aden timezone data.
FOOTBALL_DATA_URL = os.environ.get('FOOTBALL_DATA_API_URL', 'https://api.football-data.org/v4/matches').strip()
FOOTBALL_DATA_BASE_URL = re.sub(r'/matches/?$', '', FOOTBALL_DATA_URL).rstrip('/')
FOOTBALLDATA_IO_BASE_URL = 'https://footballdata.io/api/v1'
_FOOTBALLDATA_IO_CACHE = {}
_FOOTBALLDATA_IO_CACHE_LOCK = threading.RLock()
_FOOTBALLDATA_IO_MATCH_CACHE = {'at': 0.0, 'matches': [], 'updated_at': None, 'last_error': None}
_FOOTBALLDATA_IO_MATCH_CACHE_LOCK = threading.Lock()
_FOOTBALLDATA_IO_FIXTURE_TTL = 60 * 60
FOOTBALL_COMPETITIONS = {
    'PL': 'الدوري الإنجليزي الممتاز', 'PD': 'الدوري الإسباني', 'BL1': 'الدوري الألماني',
    'SA': 'الدوري الإيطالي', 'FL1': 'الدوري الفرنسي', 'CL': 'دوري أبطال أوروبا',
    'UCL': 'دوري المؤتمر الأوروبي',
    'DED': 'الدوري الهولندي', 'PPL': 'الدوري البرتغالي', 'BSA': 'الدوري البرازيلي',
    'ELC': 'دوري البطولة الإنجليزية',
}
_FOOTBALL_CACHE = {'at': 0.0, 'matches': []}
_FOOTBALL_CACHE_LOCK = threading.Lock()
_OPENFOOTBALL_CACHE = {'at': 0.0, 'matches': [], 'updated_at': None}
_OPENFOOTBALL_CACHE_LOCK = threading.Lock()
SOCCER_API_BASE = os.environ.get('SOCCER_API_BASE', 'https://worldcup26.ir/get/soccer').strip().rstrip('/')
_SOCCER_API_CACHE = {}
_SOCCER_API_CACHE_LOCK = threading.RLock()
_SOCCER_API_CACHE_TTL = 5
_SOCCER_API_TIMEOUT = 8
_SOCCER_SLUG_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,59}$')
_SOCCER_ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,80}$')
_OPENFOOTBALL_TTL = 6 * 60 * 60
OPENFOOTBALL_DATASETS = {
    'en.1': 'الدوري الإنجليزي الممتاز',
    'en.2': 'دوري البطولة الإنجليزية',
    'de.1': 'الدوري الألماني',
    'de.2': 'دوري الدرجة الثانية الألماني',
    'es.1': 'الدوري الإسباني',
    'es.2': 'دوري الدرجة الثانية الإسباني',
    'it.1': 'الدوري الإيطالي',
    'it.2': 'دوري الدرجة الثانية الإيطالي',
    'fr.1': 'الدوري الفرنسي',
    'fr.2': 'دوري الدرجة الثانية الفرنسي',
}
_FOOTBALL_TABLE_CACHE = {}
_FOOTBALL_TABLE_LOCK = threading.Lock()
_API_FOOTBALL_CACHE = {'at': 0.0, 'matches': [], 'updated_at': None, 'season': None}
_API_FOOTBALL_CACHE_LOCK = threading.Lock()
_API_FOOTBALL_LEAGUES_CACHE = {'at': 0.0, 'season': None, 'ids': None}
_API_FOOTBALL_FIXTURES_TTL = 3600
_API_FOOTBALL_LEAGUES_TTL = 43200

RSSSF_ARCHIVE_CACHE_FILE = str(APP_HOME / 'data' / 'rsssf_archive_cache.json')
RSSSF_ARCHIVE_CACHE_LOCK = threading.RLock()
RSSSF_ARCHIVE_TTL = 7 * 24 * 60 * 60


def _rsssf_get(url):
    req = URLRequest(url, headers={
        'User-Agent': 'MarzouqiFlix/1.0 RSSSF Archive Reader',
        'Accept': 'text/plain, */*',
    })
    with urlopen(req, timeout=25) as response:
        raw = response.read()
    return raw.decode('utf-8', errors='replace')


def _rsssf_list_github_dir(repo_name, subpath=''):
    url = f'https://api.github.com/repos/rsssf/{repo_name}/contents/{subpath}' if subpath else f'https://api.github.com/repos/rsssf/{repo_name}/contents'
    try:
        payload = json.loads(_rsssf_get(url))
    except (TypeError, ValueError, URLError, HTTPError):
        return []
    return payload if isinstance(payload, list) else []


def _rsssf_collect_text_files(repo_name, root_path, max_files=120):
    """Walk nested RSSSF folders; GitHub Contents returns only one level per call."""
    pending = [root_path]
    files = []
    visited = set()
    while pending and len(files) < max_files:
        current = pending.pop(0)
        if current in visited:
            continue
        visited.add(current)
        for item in _rsssf_list_github_dir(repo_name, current):
            if not isinstance(item, dict):
                continue
            item_type = str(item.get('type') or '')
            item_path = str(item.get('path') or '')
            if item_type == 'dir':
                pending.append(item_path)
            elif item_type == 'file' and item_path.lower().endswith(('.txt', '.csv')):
                files.append(item)
                if len(files) >= max_files:
                    break
    return files


def _rsssf_normalize_date(value):
    value = str(value or '').strip()
    if not value:
        return ''
    match = re.match(r'^(\d{1,2})\s*[-/]\s*(\d{1,2})\s*[-/]\s*(\d{2,4})$', value.replace('.', '-'))
    if not match:
        return ''
    day, month, year = match.groups()
    year = year if len(year) == 4 else f'20{year}' if len(year) == 2 else year
    try:
        return datetime(int(year), int(month), int(day)).date().isoformat()
    except ValueError:
        return ''


def _rsssf_parse_match_line(line, competition='مباراة', season=''):
    cleaned = ' '.join(line.strip().split())
    if not cleaned:
        return None
    if cleaned.startswith('== ') or cleaned.startswith('Group ') or cleaned.startswith('FIRST PHASE'):
        return None
    match = re.match(
        r'^(?P<date>\d{1,2}\s*[-/]\s*\d{1,2}\s*[-/]\s*\d{2,4})\s+(?P<venue>.+?)\s+(?P<home>.+?)\s+(?P<score>\d+\s*[-:]\s*\d+)\s+(?P<away>.+)$',
        cleaned,
    )
    if not match:
        return None
    date_text = _rsssf_normalize_date(match.group('date'))
    if not date_text:
        return None
    home = match.group('home').strip()
    away = match.group('away').strip()
    score = match.group('score').strip()
    score_match = re.search(r'(?P<home>\d+)\s*[-:]\s*(?P<away>\d+)', score)
    if not score_match:
        return None
    return {
        'type': 'match',
        'date': date_text,
        'competition': competition,
        'season': season,
        'home': home,
        'away': away,
        'home_score': int(score_match.group('home')),
        'away_score': int(score_match.group('away')),
        'round': '',
        'source': 'RSSSF',
        'source_url': 'https://github.com/rsssf',
    }


def _rsssf_parse_table_line(line, competition='مباراة', season=''):
    cleaned = ' '.join(line.strip().split())
    if not cleaned or cleaned.startswith('Group ') or cleaned.startswith('== '):
        return None
    match = re.match(r'^(?:\d+\.|\d+\s+)?(?P<team>[A-Za-zÀ-ÿ0-9& .\'-]+?)\s+\d+\s+\d+\s+\d+\s+\d+\s+\d+\s*[-–]\s*\d+\s+\d+$', cleaned)
    if not match:
        return None
    team = match.group('team').strip().strip('.')
    if not team or team.lower() in {'group', 'round', 'match'}:
        return None
    return {
        'type': 'table',
        'team': team,
        'competition': competition,
        'season': season,
        'source': 'RSSSF',
        'source_url': 'https://github.com/rsssf',
    }


def _rsssf_parse_worldcup_text(text, competition='مباراة', season=''):
    """Parse RSSSF World Cup detail pages: date/venue, competition, two team-score lines."""
    lines = text.replace('\r\n', '\n').split('\n')
    title = next((line.split(':', 1)[1].strip() for line in lines if line.strip().lower().startswith('title:')), '')
    title_year = re.search(r'\b(19|20)\d{2}\b', title)
    parsed_season = season or (title_year.group(0) if title_year else '')
    current_round = ''
    records = []
    date_line = re.compile(r'^(\d{2}/\d{2}/\d{4}),\s*(.*)$')
    team_line = re.compile(r'^\s*([A-Za-zÀ-ÿ0-9][A-Za-zÀ-ÿ0-9 .&\'()\-]+?)\s+(\d+)(?:\s|$)')
    i = 0
    while i < len(lines):
        line = ' '.join(lines[i].strip().split())
        round_match = re.match(r'^===\s*(.+?)(?:\s+‹.*)?$', line)
        if round_match:
            current_round = round_match.group(1).strip()
        date_match = date_line.match(line)
        if date_match:
            date_value = _rsssf_normalize_date(date_match.group(1))
            venue = date_match.group(2).strip()
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            # Skip the competition label (usually "World Cup").
            if j < len(lines) and not date_line.match(lines[j].strip()):
                j += 1
            teams = []
            while j < len(lines) and len(teams) < 2:
                team_match = team_line.match(' '.join(lines[j].strip().split()))
                if team_match:
                    team = team_match.group(1).strip()
                    score = int(team_match.group(2))
                    scorer_text = ' '.join(lines[j].strip().split())[team_match.end():].strip()
                    teams.append((team, score, scorer_text))
                j += 1
            if date_value and len(teams) == 2:
                records.append({
                    'type': 'match', 'date': date_value,
                    'competition': competition or title or 'كأس العالم',
                    'season': parsed_season, 'round': current_round,
                    'home': teams[0][0], 'away': teams[1][0],
                    'home_score': teams[0][1], 'away_score': teams[1][1],
                    'scorers': [teams[0][2], teams[1][2]],
                    'venue': venue, 'source': 'RSSSF',
                    'source_url': 'https://github.com/rsssf',
                })
                i = j
                continue
        i += 1
    return records


def _rsssf_parse_football_txt(text, competition='مباراة', season=''):
    """Parse RSSSF Football.TXT blocks such as `_ Aug 14 _` followed by scores."""
    lines = text.replace('\r\n', '\n').split('\n')
    heading = next((line.strip() for line in lines if line.strip().startswith('=')), '')
    title_match = re.search(r'\|\s*(.+?)(?:\s+(\d{4}(?:[/-]\d{2,4})?))?\s*$', heading)
    parsed_competition = competition
    parsed_season = season
    if title_match:
        parsed_competition = competition or title_match.group(1).strip()
        parsed_season = parsed_season or (title_match.group(2) or '')
    current_date_text = ''
    records = []
    score_line = re.compile(r'^\s*(?P<home>.+?)\s+(?P<home_score>\d+)\s*[-–:]\s*(?P<away_score>\d+)\s+(?P<away>.+?)\s*$')
    for raw_line in lines:
        line = ' '.join(raw_line.strip().split())
        if not line or line.startswith(('=', '==', '<!--', '-->')):
            continue
        date_match = re.match(r'^_\s*(.+?)\s*_\s*$', line)
        if date_match:
            current_date_text = date_match.group(1).strip()
            continue
        match = score_line.match(line)
        if not match or line.startswith(('Round ', 'Group ', 'FIRST PHASE')):
            continue
        home = match.group('home').strip()
        away = match.group('away').strip()
        if len(home) > 90 or len(away) > 90 or not current_date_text:
            continue
        records.append({
            'type': 'match', 'date': '', 'date_text': current_date_text,
            'competition': parsed_competition, 'season': parsed_season,
            'home': home, 'away': away,
            'home_score': int(match.group('home_score')),
            'away_score': int(match.group('away_score')), 'round': '',
            'source': 'RSSSF', 'source_url': 'https://github.com/rsssf',
        })
    return records


def _rsssf_parse_text_file(text, competition='مباراة', season=''):
    world_records = _rsssf_parse_worldcup_text(text, competition, season)
    if world_records:
        return world_records
    football_records = _rsssf_parse_football_txt(text, competition, season)
    if football_records:
        return football_records
    records = []
    for line in text.splitlines():
        line = line.rstrip()
        if not line.strip():
            continue
        parsed = _rsssf_parse_match_line(line, competition, season)
        if parsed:
            records.append(parsed)
            continue
        parsed = _rsssf_parse_table_line(line, competition, season)
        if parsed:
            records.append(parsed)
    return records


def _rsssf_load_archive_data(force=False):
    archive_path = RSSSF_ARCHIVE_CACHE_FILE
    if not force and os.path.exists(archive_path):
        try:
            with open(archive_path, 'r', encoding='utf-8') as handle:
                payload = json.load(handle)
            if isinstance(payload, dict) and payload.get('updated_at'):
                age = time.time() - payload.get('cached_at', 0)
                if age < RSSSF_ARCHIVE_TTL:
                    return payload.get('records') or []
        except (OSError, ValueError, TypeError):
            pass

    candidates = [
        ('clubs', 'england', 'الدوري الإنجليزي', 'England'),
        ('clubs', 'spain', 'الدوري الإسباني', 'Spain'),
        ('clubs', 'germany', 'الدوري الألماني', 'Germany'),
        ('clubs', 'italy', 'الدوري الإيطالي', 'Italy'),
        ('clubs', 'brazil', 'الدوري البرازيلي', 'Brazil'),
        ('world', 'worldcup/pages', 'كأس العالم', 'World'),
        ('tables', 'tables', 'جدول كأس العالم', 'World'),
    ]
    records = []
    seen = set()

    for repo_name, folder, competition_name, country_name in candidates:
        try:
            items = _rsssf_collect_text_files(repo_name, folder, max_files=120 if repo_name == 'clubs' else 180)
        except Exception:
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            item_name = str(item.get('name') or '').strip()
            item_type = str(item.get('type') or '').strip()
            item_path = str(item.get('path') or '').strip()
            if item_type != 'dir' and not (item_type == 'file' and item_name.lower().endswith(('.txt', '.csv'))):
                continue
            if item_type == 'dir':
                try:
                    season_items = _rsssf_list_github_dir(repo_name, item_path)
                except Exception:
                    continue
                for file_item in season_items:
                    if not isinstance(file_item, dict):
                        continue
                    file_name = str(file_item.get('name') or '').strip()
                    if file_name.endswith('.txt'):
                        try:
                            text = _rsssf_get(str(file_item.get('download_url') or ''))
                        except Exception:
                            continue
                        season_label = item_name
                        for parsed in _rsssf_parse_text_file(text, competition_name, season_label):
                            key = (
                                parsed.get('type'), parsed.get('competition'), parsed.get('season'),
                                parsed.get('date'), parsed.get('home'), parsed.get('away'), parsed.get('team')
                            )
                            if key in seen:
                                continue
                            seen.add(key)
                            parsed.update({
                                'country': country_name,
                                'source_name': 'RSSSF',
                                'source_url': str(item.get('html_url') or item.get('download_url') or f'https://github.com/rsssf/{repo_name}'),
                                'origin_path': item_path,
                            })
                            records.append(parsed)
            elif item_type == 'file' and item_name.endswith('.txt'):
                try:
                    text = _rsssf_get(str(item.get('download_url') or ''))
                except Exception:
                    continue
                for parsed in _rsssf_parse_text_file(text, competition_name, ''):
                    key = (
                        parsed.get('type'), parsed.get('competition'), parsed.get('season'),
                        parsed.get('date'), parsed.get('home'), parsed.get('away'), parsed.get('team')
                    )
                    if key in seen:
                        continue
                    seen.add(key)
                    parsed.update({
                        'country': country_name,
                        'source_name': 'RSSSF',
                        'source_url': str(item.get('html_url') or item.get('download_url') or f'https://github.com/rsssf/{repo_name}'),
                        'origin_path': item_path,
                    })
                    records.append(parsed)

    filtered = []
    for row in records:
        if row.get('type') == 'match' and (row.get('date') or row.get('date_text')) and row.get('home') and row.get('away'):
            filtered.append(row)
        elif row.get('type') == 'table' and row.get('team'):
            filtered.append(row)

    payload = {'records': filtered, 'updated_at': yemen_now().isoformat(), 'cached_at': time.time()}
    os.makedirs(os.path.dirname(archive_path), exist_ok=True)
    with open(archive_path, 'w', encoding='utf-8') as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    return filtered


def football_data_key(settings=None):
    """Load the optional football API credential without ever returning it to public clients."""
    key = str(os.environ.get('FOOTBALL_DATA_API_KEY') or '').strip()
    if not key:
        settings = settings if isinstance(settings, dict) else load_settings()
        key = str(settings.get('football_data_api_key') or '').strip()
    if not key:
        key_path = APP_HOME / 'data' / 'football-api-key.txt'
        try:
            with key_path.open('r', encoding='utf-8') as handle:
                key = handle.read().strip()
        except OSError:
            pass
    return key


def footballdata_io_key(settings=None):
    """Load the Footballdata.io Bearer token from its dedicated private setting."""
    key = str(os.environ.get('FOOTBALLDATA_IO_API_KEY') or '').strip()
    if not key:
        settings = settings if isinstance(settings, dict) else load_settings()
        key = str(settings.get('footballdata_io_api_key') or '').strip()
    return key


def _footballdata_io_request(path, params=None, settings=None, force=False, ttl=None):
    path = str(path or '').strip('/')
    if not re.fullmatch(r'[A-Za-z0-9/_-]+', path):
        return {'success': False, 'error': {'code': 'invalid_endpoint', 'message': 'مسار Footballdata.io غير صالح.'}}, 400
    key = footballdata_io_key(settings)
    if not key:
        return {'success': False, 'error': {'code': 'missing_api_key', 'message': 'لم يُضبط مفتاح Footballdata.io.'}}, 503
    query = urlencode(params or {}, doseq=True)
    url = f'{FOOTBALLDATA_IO_BASE_URL}/{path}' + (f'?{query}' if query else '')
    cache_key = url
    if ttl is None:
        if path == 'leagues' or path.endswith('/standings') or path.endswith('/teams'):
            cache_ttl = 6 * 60 * 60
        else:
            cache_ttl = _FOOTBALLDATA_IO_FIXTURE_TTL
    else:
        cache_ttl = max(0, ttl)
    now = time.monotonic()
    with _FOOTBALLDATA_IO_CACHE_LOCK:
        cached = _FOOTBALLDATA_IO_CACHE.get(cache_key)
        if not force and cached and now - cached['at'] < cache_ttl:
            return cached['payload'], 200
    try:
        req = URLRequest(url, headers={
            'Authorization': f'Bearer {key}', 'Accept': 'application/json',
            'User-Agent': 'MarzouqiFlix/1.0',
        })
        with urlopen(req, timeout=12) as response:
            raw = response.read(4_000_001)
            if len(raw) > 4_000_000:
                return {'success': False, 'error': {'code': 'response_too_large', 'message': 'استجابة Footballdata.io أكبر من الحد المسموح.'}}, 502
            payload = json.loads(raw.decode('utf-8'))
            status_code = int(getattr(response, 'status', 200) or 200)
    except HTTPError as error:
        logger.warning('Footballdata.io HTTP error status=%s endpoint=%s', error.code, path)
        if cached:
            return cached['payload'], 200
        code = 'invalid_api_key' if error.code in (401, 403) else 'upstream_error'
        message = 'مفتاح Footballdata.io غير صالح أو غير مفعّل.' if code == 'invalid_api_key' else 'تعذر جلب البيانات من Footballdata.io حالياً.'
        return {'success': False, 'error': {'code': code, 'message': message}}, error.code
    except (URLError, TimeoutError, OSError, json.JSONDecodeError, UnicodeDecodeError) as error:
        logger.warning('Footballdata.io unavailable endpoint=%s error=%s', path, type(error).__name__)
        if cached:
            return cached['payload'], 200
        return {'success': False, 'error': {'code': 'upstream_unavailable', 'message': 'تعذر الاتصال بمصدر Footballdata.io.'}}, 502
    if status_code < 200 or status_code >= 300 or not isinstance(payload, dict):
        return {'success': False, 'error': {'code': 'invalid_response', 'message': 'أعاد Footballdata.io استجابة غير صالحة.'}}, 502
    if payload.get('success') is False:
        return payload, 502
    if cache_ttl:
        with _FOOTBALLDATA_IO_CACHE_LOCK:
            _FOOTBALLDATA_IO_CACHE[cache_key] = {'at': time.monotonic(), 'payload': payload}
            if len(_FOOTBALLDATA_IO_CACHE) > 256:
                for old_key, entry in list(_FOOTBALLDATA_IO_CACHE.items()):
                    if time.monotonic() - entry.get('at', 0) > 24 * 60 * 60:
                        _FOOTBALLDATA_IO_CACHE.pop(old_key, None)
                while len(_FOOTBALLDATA_IO_CACHE) > 256:
                    _FOOTBALLDATA_IO_CACHE.pop(next(iter(_FOOTBALLDATA_IO_CACHE)))
    return payload, 200


def api_football_key(settings=None):
    """Load the optional API-Football key without returning it to clients."""
    key = str(os.environ.get('API_FOOTBALL_KEY') or '').strip()
    if not key:
        settings = settings if isinstance(settings, dict) else load_settings()
        key = str(settings.get('api_football_key') or '').strip()
        football_data_value = str(settings.get('football_data_api_key') or '').strip()
        # A Football-Data token is not valid for API-Football. Treating the same
        # value as both credentials caused misleading "Missing application key"
        # requests and could make one provider failure affect the other.
        if key and football_data_value and key == football_data_value:
            return ''
    return key


def _arabic_club(name):
    clubs = {
        'FC Barcelona': 'برشلونة', 'Real Madrid CF': 'ريال مدريد', 'Club Atlético de Madrid': 'أتلتيكو مدريد',
        'Sevilla FC': 'إشبيلية', 'Valencia CF': 'فالنسيا', 'Villarreal CF': 'فياريال',
        'Athletic Club': 'أتلتيك بلباو', 'Real Betis Balompié': 'ريال بيتيس',
        'Real Sociedad de Fútbol': 'ريال سوسيداد', 'CA Osasuna': 'أوساسونا',
        'Manchester City FC': 'مانشستر سيتي', 'Manchester United FC': 'مانشستر يونايتد',
        'Liverpool FC': 'ليفربول', 'Arsenal FC': 'أرسنال', 'Chelsea FC': 'تشيلسي',
        'Tottenham Hotspur FC': 'توتنهام', 'Newcastle United FC': 'نيوكاسل يونايتد',
        'West Ham United FC': 'وست هام يونايتد', 'Aston Villa FC': 'أستون فيلا', 'Everton FC': 'إيفرتون',
        'Fulham FC': 'فولهام', 'Brighton & Hove Albion FC': 'برايتون', 'Crystal Palace FC': 'كريستال بالاس',
        'AFC Bournemouth': 'بورنموث', 'Brentford FC': 'برينتفورد', 'Nottingham Forest FC': 'نوتنغهام فورست',
        'FC Bayern München': 'بايرن ميونخ', 'Borussia Dortmund': 'بوروسيا دورتموند',
        'Bayer 04 Leverkusen': 'باير ليفركوزن', 'RB Leipzig': 'لايبزيغ', 'VfB Stuttgart': 'شتوتغارت',
        'Juventus FC': 'يوفنتوس', 'AC Milan': 'ميلان', 'FC Internazionale Milano': 'إنتر ميلان',
        'AS Roma': 'روما', 'SS Lazio': 'لاتسيو', 'SSC Napoli': 'نابولي', 'Atalanta BC': 'أتالانتا',
        'Paris Saint-Germain FC': 'باريس سان جيرمان', 'Olympique de Marseille': 'مارسيليا',
        'Olympique Lyonnais': 'ليون', 'AS Monaco FC': 'موناكو', 'Lille OSC': 'ليل',
        'AFC Ajax': 'أياكس', 'PSV': 'آيندهوفن', 'Feyenoord Rotterdam': 'فينورد',
        'Arsenal': 'أرسنال', 'Manchester City': 'مانشستر سيتي', 'Manchester United': 'مانشستر يونايتد',
        'Liverpool': 'ليفربول', 'Chelsea': 'تشيلسي', 'Tottenham Hotspur': 'توتنهام', 'Newcastle United': 'نيوكاسل يونايتد',
        'Barcelona': 'برشلونة', 'Real Madrid': 'ريال مدريد', 'Atlético Madrid': 'أتلتيكو مدريد',
        'Athletic Club Bilbao': 'أتلتيك بلباو', 'RCD Espanyol': 'إسبانيول', 'Deportivo Alavés': 'ديبورتيفو ألافيس',
        'Deportivo La Coruña': 'ديبورتيفو لاكورونيا', 'Real Betis': 'ريال بيتيس', 'Real Sociedad': 'ريال سوسيداد',
        'Al Hilal': 'الهلال', 'Al-Hilal SFC': 'الهلال', 'Al Nassr': 'النصر', 'Al-Nassr': 'النصر',
        'Al Ahli': 'الأهلي', 'Al-Ahli Saudi FC': 'الأهلي', 'Al Ittihad': 'الاتحاد', 'Al-Ittihad Club': 'الاتحاد',
        'Al Shabab': 'الشباب', 'Al-Shabab FC': 'الشباب', 'Al Ettifaq': 'الاتفاق', 'Al-Ettifaq FC': 'الاتفاق',
        'Al Taawoun': 'التعاون', 'Al-Taawoun FC': 'التعاون', 'Al Qadsiah': 'القادسية', 'Al-Qadsiah FC': 'القادسية',
        'Al Riyadh': 'الرياض', 'Al-Riyadh SC': 'الرياض', 'Al Fateh': 'الفتح', 'Al-Fateh SC': 'الفتح',
        'Al Fayha': 'الفيحاء', 'Al-Fayha FC': 'الفيحاء', 'Al Hazem': 'الحزم', 'Al-Hazem FC': 'الحزم',
        'Al Khaleej': 'الخليج', 'Al-Khaleej Club': 'الخليج', 'Al Kholood': 'الخلود', 'Al-Kholood Club': 'الخلود',
        'Abha': 'أبها', 'Abha Club': 'أبها', 'Damac': 'ضمك', 'Damac FC': 'ضمك', 'Neom SC': 'نيوم',
        'Al Diriyah': 'الدرعية', 'Al Diriyah Club': 'الدرعية', 'Al Faisaly': 'الفيصلي',
        'Al Ahly': 'الأهلي', 'Al Ahly SC': 'الأهلي', 'Zamalek SC': 'الزمالك', 'Ismaily SC': 'الإسماعيلي',
    }
    value = str(name or '').strip()
    if value in clubs:
        return clubs[value]
    if re.search(r'[\u0600-\u06ff]', value) and not re.search(r'[A-Za-z]', value):
        return value
    value = re.sub(r'\b(?:association football club|football club|club|AFC|CFC|FC|CF|SC|AC|FK|SAD)\b', ' ', value, flags=re.I)
    value = re.sub(r'\s+', ' ', value).strip()
    transliterations = (
        ('sch', 'ش'), ('sh', 'ش'), ('ch', 'تش'), ('th', 'ث'), ('ph', 'ف'),
        ('gh', 'غ'), ('kh', 'خ'), ('ck', 'ك'), ('qu', 'ك'), ('oo', 'و'),
        ('ee', 'ي'), ('ou', 'و'), ('ow', 'او'), ('ai', 'اي'), ('ay', 'اي'),
        ('ea', 'يا'), ('ei', 'اي'), ('ie', 'ي'), ('zh', 'ج'),
    )
    letters = {'a':'ا','b':'ب','c':'ك','d':'د','e':'ي','f':'ف','g':'ج','h':'ه','i':'ي','j':'ج','k':'ك','l':'ل','m':'م','n':'ن','o':'و','p':'ب','q':'ك','r':'ر','s':'س','t':'ت','u':'و','v':'ڤ','w':'و','x':'كس','y':'ي','z':'ز','ü':'و','ö':'و','ä':'ا','á':'ا','à':'ا','â':'ا','ã':'ا','é':'ي','è':'ي','ê':'ي','í':'ي','ì':'ي','î':'ي','ó':'و','ò':'و','ô':'و','õ':'و','ú':'و','ù':'و','û':'و','ñ':'ني','ø':'و','ç':'تش','ı':'ي','ş':'ش','ğ':'غ','ł':'ل','ć':'تش','ř':'ر','ž':'ج'}
    output, index = [], 0
    lower = value.lower()
    while index < len(lower):
        pair = next(((latin, arabic) for latin, arabic in transliterations if lower.startswith(latin, index)), None)
        if pair:
            output.append(pair[1]); index += len(pair[0]); continue
        char = lower[index]
        output.append(letters.get(char, char if char.isspace() or char.isdigit() or '\u0600' <= char <= '\u06ff' else ''))
        index += 1
    return re.sub(r'\s+', ' ', ''.join(output)).strip() or 'الفريق'


sportapi_service.set_team_localizer(_arabic_club)


def _arabic_competition(name):
    competitions = {
        'Premier League': 'الدوري الإنجليزي الممتاز', 'Primera Division': 'الدوري الإسباني',
        'Argentine Liga Profesional de Fútbol': 'الدوري الأرجنتيني للمحترفين',
        'Austrian Bundesliga': 'الدوري النمساوي الممتاز', 'Belgian Pro League': 'الدوري البلجيكي الممتاز',
        'Brazilian Serie A': 'الدوري البرازيلي', 'English Premier League': 'الدوري الإنجليزي الممتاز',
        'English FA Cup': 'كأس الاتحاد الإنجليزي', 'English FA Community Shield': 'درع الاتحاد الإنجليزي',
        'English Carabao Cup': 'كأس رابطة الأندية الإنجليزية', 'English League Championship': 'دوري البطولة الإنجليزية',
        'English League One': 'الدوري الإنجليزي الدرجة الأولى', 'English League Two': 'الدوري الإنجليزي الدرجة الثانية',
        'English National League': 'الدوري الوطني الإنجليزي', 'English EFL Trophy': 'كأس رابطة الأندية الإنجليزية',
        'English Women\'s Super League': 'الدوري الإنجليزي الممتاز للسيدات',
        'English Women\'s FA Cup': 'كأس الاتحاد الإنجليزي للسيدات',
        'English Women\'s FA Community Shield': 'درع الاتحاد الإنجليزي للسيدات',
        'French Ligue 1': 'الدوري الفرنسي', 'German Bundesliga': 'الدوري الألماني',
        'Italian Serie A': 'الدوري الإيطالي', 'Japanese J.League': 'الدوري الياباني',
        'Mexican Liga BBVA MX': 'الدوري المكسيكي', 'Dutch Eredivisie': 'الدوري الهولندي',
        'Portuguese Primeira Liga': 'الدوري البرتغالي', 'Scottish Premiership': 'الدوري الاسكتلندي الممتاز',
        'Trofeo Joan Gamper': 'كأس خوان غامبر', 'Spanish Supercopa': 'كأس السوبر الإسباني',
        'Spanish Copa de la Reina': 'كأس ملكة إسبانيا', 'Spanish Copa del Rey': 'كأس ملك إسبانيا',
        'Spanish LALIGA': 'الدوري الإسباني', 'Spanish LALIGA 2': 'الدوري الإسباني الدرجة الثانية',
        'Spanish Liga F': 'الدوري الإسباني للسيدات', 'Turkish Super Lig': 'الدوري التركي الممتاز',
        'MLS': 'الدوري الأمريكي لكرة القدم', 'Premier League Asia Trophy': 'كأس الدوري الإنجليزي الآسيوية',
        'La Liga': 'الدوري الإسباني', 'Serie A': 'الدوري الإيطالي', 'Bundesliga': 'الدوري الألماني',
        'Ligue 1': 'الدوري الفرنسي', 'UEFA Champions League': 'دوري أبطال أوروبا',
        'Championship': 'دوري البطولة الإنجليزية', 'Eredivisie': 'الدوري الهولندي',
        '2. Bundesliga': 'دوري الدرجة الثانية الألماني', 'Segunda División': 'دوري الدرجة الثانية الإسباني',
        'Serie B': 'الدوري الإيطالي الدرجة الثانية', 'Ligue 2': 'الدوري الفرنسي الدرجة الثانية',
        'Saudi Pro League': 'الدوري السعودي', 'Saudi League': 'الدوري السعودي',
        'Saudi Professional League': 'الدوري السعودي', 'Egyptian Premier League': 'الدوري المصري للمحترفين',
        'Egyptian Pro League': 'الدوري المصري للمحترفين',
        'UEFA Conference League': 'دوري المؤتمر الأوروبي', 'UEFA Europa Conference League': 'دوري المؤتمر الأوروبي',
        'UEFA Nations League': 'دوري الأمم الأوروبية', 'UEFA Nations League A': 'دوري الأمم الأوروبية - المستوى الأول',
        'UEFA Nations League B': 'دوري الأمم الأوروبية - المستوى الثاني',
        'UEFA Nations League C': 'دوري الأمم الأوروبية - المستوى الثالث',
        'Campeonato Brasileiro Série A': 'الدوري البرازيلي', 'FA Cup': 'كأس الاتحاد الإنجليزي',
        'Copa del Rey': 'كأس ملك إسبانيا', 'UEFA Europa League': 'الدوري الأوروبي',
        "CAF Women's Champions League": 'دوري أبطال إفريقيا للسيدات',
        'CAF Women Champions League': 'دوري أبطال إفريقيا للسيدات',
        'Africa Cup of Nations Qualification': 'تصفيات كأس الأمم الإفريقية 2027 - دور المجموعات',
        'Africa Cup of Nations Qualifiers': 'تصفيات كأس الأمم الإفريقية 2027 - دور المجموعات',
        'World Cup': 'كأس العالم', 'FIFA World Cup': 'كأس العالم',
    }
    value = str(name or '').strip()
    return competitions.get(value, _arabic_club(value))


_SOCCER_STATUS_TRANSLATIONS = {
    'STATUS_SCHEDULED': 'قادمة', 'STATUS_IN_PROGRESS': 'مباشر',
    'STATUS_HALFTIME': 'استراحة', 'STATUS_FINAL': 'انتهت',
    'STATUS_FULL_TIME': 'انتهت', 'STATUS_POSTPONED': 'مؤجلة',
    'STATUS_CANCELED': 'ملغاة', 'STATUS_CANCELLED': 'ملغاة',
    'STATUS_DELAYED': 'متأخرة', 'STATUS_SUSPENDED': 'موقوفة',
}


def _soccer_proxy_get(path, params=None, force=False, ttl=None):
    """Read normalized data from the configured Soccer API; never fetches provider feeds directly."""
    base = SOCCER_API_BASE
    parts = urlsplit(base)
    if parts.scheme not in {'http', 'https'} or not parts.netloc or parts.username or parts.password:
        return {'error': 'عنوان خدمة Soccer API غير صالح. راجع SOCCER_API_BASE.'}, 503
    query = urlencode(params or {}, doseq=True)
    url = f"{base}/{str(path).lstrip('/')}" + (f"?{query}" if query else '')
    now = time.monotonic()
    cache_ttl = _SOCCER_API_CACHE_TTL if ttl is None else max(0, ttl)
    with _SOCCER_API_CACHE_LOCK:
        cached = _SOCCER_API_CACHE.get(url)
        if not force and cached and now - cached['at'] < cache_ttl:
            return cached['payload'], 200
    try:
        req = URLRequest(url, headers={'Accept': 'application/json', 'User-Agent': 'MarzouqiFlix/1.0'})
        with urlopen(req, timeout=_SOCCER_API_TIMEOUT) as response:
            raw = response.read(4_000_001)
            if len(raw) > 4_000_000:
                return {'error': 'استجابة خدمة البطولات أكبر من الحد المسموح.'}, 502
            payload = json.loads(raw.decode('utf-8'))
            if not isinstance(payload, (dict, list)):
                return {'error': 'أعاد مصدر البطولات صيغة بيانات غير صالحة.'}, 502
            status_code = int(getattr(response, 'status', 200) or 200)
    except HTTPError as error:
        if error.code == 429:
            return {'error': 'مصدر البطولات يطلب تقليل معدل التحديث. أعد المحاولة بعد قليل.', 'provider_status': 429}, 429
        if error.code in {400, 404}:
            return {'error': 'لم يعثر مصدر البطولات على هذا الطلب أو الرمز.', 'provider_status': error.code}, error.code
        logger.warning('Soccer API upstream HTTP error (%s)', error.code)
        return {'error': 'تعذر جلب البيانات من مصدر البطولات حالياً.', 'provider_status': error.code}, 502
    except (URLError, TimeoutError, OSError, json.JSONDecodeError, UnicodeDecodeError) as error:
        logger.warning('Soccer API upstream unavailable (%s)', type(error).__name__)
        return {'error': 'تعذر الاتصال بمصدر بيانات البطولات. تحقق من SOCCER_API_BASE ثم أعد المحاولة.'}, 502
    if status_code < 200 or status_code >= 300:
        return {'error': 'مصدر البطولات لم يُكمل الطلب.', 'provider_status': status_code}, 502
    if cache_ttl:
        with _SOCCER_API_CACHE_LOCK:
            _SOCCER_API_CACHE[url] = {'at': now, 'payload': payload}
            if len(_SOCCER_API_CACHE) > 512:
                for key, value in list(_SOCCER_API_CACHE.items()):
                    if now - value['at'] > 60:
                        _SOCCER_API_CACHE.pop(key, None)
                while len(_SOCCER_API_CACHE) > 512:
                    _SOCCER_API_CACHE.pop(next(iter(_SOCCER_API_CACHE)))
    return payload, 200


def _soccer_json_response(payload, status=200):
    response = jsonify(payload)
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Vary'] = 'Accept'
    return response, status


def _soccer_leagues_from_payload(payload):
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = payload.get('leagues') or payload.get('items')
        if rows is None:
            data = payload.get('data') or payload.get('competitions') or []
            if isinstance(data, dict):
                rows = data.get('leagues') or data.get('items') or data.get('competitions') or []
            else:
                rows = data
    else:
        rows = []
    flattened = []
    for item in rows if isinstance(rows, list) else []:
        if not isinstance(item, dict):
            continue
        children = item.get('leagues') or item.get('competitions')
        if isinstance(children, list):
            for child in children:
                if isinstance(child, dict):
                    child = dict(child)
                    child.setdefault('country', item.get('country') or item.get('name') or '')
                    child.setdefault('country_code', item.get('country_code') or item.get('code') or '')
                    child.setdefault('geo', item.get('geo') or item.get('region') or '')
                    flattened.append(child)
        else:
            flattened.append(item)
    rows = flattened
    output = []
    country_names = {
        'Argentina': 'الأرجنتين', 'Austria': 'النمسا', 'Belgium': 'بلجيكا', 'Brazil': 'البرازيل',
        'England': 'إنجلترا', 'France': 'فرنسا', 'Germany': 'ألمانيا', 'Italy': 'إيطاليا',
        'Japan': 'اليابان', 'Mexico': 'المكسيك', 'Netherlands': 'هولندا', 'Portugal': 'البرتغال',
        'Saudi Arabia': 'السعودية', 'Scotland': 'اسكتلندا', 'Spain': 'إسبانيا', 'Turkey': 'تركيا',
        'United States': 'الولايات المتحدة', 'Egypt': 'مصر', 'Morocco': 'المغرب', 'Tunisia': 'تونس',
        'Algeria': 'الجزائر', 'United Arab Emirates': 'الإمارات', 'Qatar': 'قطر', 'Iraq': 'العراق',
        'Europe': 'أوروبا', 'International': 'دولية', 'World': 'العالم',
    }
    for item in rows:
        if not isinstance(item, dict):
            continue
        league = dict(item)
        raw_name = str(league.get('name') or league.get('title') or league.get('slug') or '').strip()
        coverage = league.get('coverage') if isinstance(league.get('coverage'), dict) else {}
        league['nameAr'] = _arabic_competition(raw_name)
        country = str(league.get('country') or '').strip()
        league['countryAr'] = country_names.get(country, country or 'دولة غير محددة')
        league['hasCoverage'] = bool(coverage.get('hasData') or any(int(coverage.get(key) or 0) > 0 for key in ('matches', 'clubs', 'dedicatedClubs', 'standingsGroups') if str(coverage.get(key) or '0').isdigit()))
        league['slug'] = str(league.get('slug') or '').strip()
        output.append(league)
    output.sort(key=lambda item: (str(item.get('country') or '').casefold(), str(item.get('nameAr') or item.get('name') or '').casefold()))
    return output


def _soccer_localize_club(club):
    localized = dict(club)
    raw_name = localized.get('displayName') or localized.get('name') or localized.get('shortDisplayName') or ''
    if raw_name:
        arabic_name = _arabic_club(raw_name)
        localized['nameAr'] = arabic_name
        localized['displayNameAr'] = arabic_name
    return localized


def _soccer_localize_team_data(payload):
    if isinstance(payload, list):
        return [_soccer_localize_team_data(item) for item in payload]
    if not isinstance(payload, dict):
        return payload
    localized = {}
    for key, value in payload.items():
        if key == 'team' and isinstance(value, dict):
            localized[key] = _soccer_localize_club(value)
        elif key == 'clubs' and isinstance(value, list):
            localized[key] = [_soccer_localize_club(item) if isinstance(item, dict) else item for item in value]
        else:
            localized[key] = _soccer_localize_team_data(value)
    if localized.get('name') and any(key in localized for key in ('children', 'standings', 'entries')):
        localized['nameAr'] = _arabic_competition(localized['name'])
    return localized


def _footballdata_io_rows(payload, *keys):
    data = payload.get('data') if isinstance(payload, dict) else None
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        for key in keys:
            rows = data.get(key)
            if isinstance(rows, list):
                return [item for item in rows if isinstance(item, dict)]
    return []


def _footballdata_io_season_label(value):
    text = str(value or '').strip()
    if re.fullmatch(r'\d{8}', text):
        return f'{text[:4]}-{text[-2:]}'
    return text


def _footballdata_io_league_kind(name, country):
    text = f'{name or ""} {country or ""}'.casefold()
    if str(country or '').casefold() in {'europe', 'international', 'world'} or any(
        marker in text for marker in ('uefa', 'world cup', 'nations league', 'international')
    ):
        return 'international'
    return 'club'


def _footballdata_io_leagues(settings=None, force=False):
    payload, status = _footballdata_io_request('leagues', settings=settings, force=force, ttl=6 * 60 * 60)
    if status != 200:
        return [], {}, status
    meta = payload.get('meta') if isinstance(payload.get('meta'), dict) else {}
    output = []
    for row in _footballdata_io_rows(payload, 'leagues', 'items'):
        raw_id = row.get('league_id') or row.get('id')
        if not str(raw_id or '').isdigit():
            continue
        league_id = int(raw_id)
        name = str(row.get('competition_name') or row.get('league_name') or row.get('name') or '').strip()
        country = str(row.get('country') or '').strip()
        if not name:
            continue
        latest = row.get('latest_season')
        country_ar = {
            'England': 'إنجلترا', 'Spain': 'إسبانيا', 'Europe': 'أوروبا',
            'International': 'دولية', 'Saudi Arabia': 'السعودية', 'Egypt': 'مصر',
        }.get(country, country or 'دولة غير محددة')
        output.append({
            'id': str(league_id), 'league_id': league_id, 'slug': f'fdio-{league_id}',
            'name': name, 'nameAr': _arabic_competition(name), 'country': country, 'countryAr': country_ar,
            'logo': row.get('league_image') or row.get('image') or '',
            'season': _footballdata_io_season_label(latest),
            'seasonsAvailable': row.get('seasons_available'),
            'kind': _footballdata_io_league_kind(name, country),
            'hasCoverage': True, 'provider': 'footballdata.io',
            'coverage': {'hasData': True, 'matches': None, 'clubs': None, 'standingsGroups': None},
        })
    return output, meta, 200


def _footballdata_io_normalize_match(raw, league_fallback=None):
    if not isinstance(raw, dict):
        return None
    date_value = raw.get('date_unix')
    match_dt = None
    try:
        stamp = float(date_value)
        if stamp > 100_000_000_000:
            stamp /= 1000
        match_dt = datetime.fromtimestamp(stamp, timezone.utc)
    except (TypeError, ValueError, OSError, OverflowError):
        pass
    if match_dt is None:
        date_text = str(raw.get('match_date') or '').strip()
        try:
            match_dt = datetime.fromisoformat(date_text.replace('Z', '+00:00'))
            if match_dt.tzinfo is None:
                match_dt = match_dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    local_dt = to_yemen(match_dt)
    home_team = raw.get('home_team') if isinstance(raw.get('home_team'), dict) else {}
    away_team = raw.get('away_team') if isinstance(raw.get('away_team'), dict) else {}
    league = raw.get('league') if isinstance(raw.get('league'), dict) else {}
    league_name = str(league.get('competition_name') or league.get('league_name') or league.get('name') or league_fallback or 'بطولة').strip()
    status_raw = str(raw.get('status') or '').strip().casefold().replace(' ', '_')
    live_statuses = {'live', 'in_progress', 'in-progress', 'inplay', 'in_play', 'playing', '1h', '2h', 'halftime', 'half_time', 'ht'}
    final_statuses = {'complete', 'completed', 'finished', 'full_time', 'full-time', 'ft', 'final'}
    if status_raw in live_statuses:
        status_label = 'استراحة' if status_raw in {'halftime', 'half_time', 'ht'} else 'مباشر'
    elif status_raw in final_statuses:
        status_label = 'انتهت'
    elif status_raw in {'postponed', 'cancelled', 'canceled', 'abandoned', 'suspended'}:
        status_label = _SOCCER_STATUS_TRANSLATIONS.get(f'STATUS_{status_raw.upper()}', 'مؤجلة')
    else:
        status_label = 'قادمة'
    score = raw.get('score') if isinstance(raw.get('score'), dict) else {}
    score_visible = status_label in {'مباشر', 'استراحة', 'انتهت'}
    return {
        'id': str(raw.get('match_id') or raw.get('id') or ''),
        'day': local_dt.date().isoformat(), 'utcDate': match_dt.astimezone(timezone.utc).isoformat(),
        'kickoff': local_dt.strftime('%H:%M'), 'league': _arabic_competition(league_name),
        'home': _arabic_club(home_team.get('team_name') or home_team.get('name') or 'الفريق الأول'),
        'homeLogo': home_team.get('team_logo') or home_team.get('logo') or '',
        'away': _arabic_club(away_team.get('team_name') or away_team.get('name') or 'الفريق الثاني'),
        'awayLogo': away_team.get('team_logo') or away_team.get('logo') or '',
        'homeScore': score.get('home') if score_visible else None,
        'awayScore': score.get('away') if score_visible else None,
        'status': status_label, 'minute': raw.get('minute'),
        'data_source': 'footballdata.io', 'providerLeagueId': league.get('league_id'),
    }


def _footballdata_io_matches(settings=None, force=False):
    if not footballdata_io_key(settings):
        return None
    today = yemen_now().date()
    params = {'from': today.isoformat(), 'to': (today + timedelta(days=14)).isoformat(), 'limit': 100}
    payload, status = _footballdata_io_request(
        'fixtures/upcoming', params, settings=settings, force=force, ttl=_FOOTBALLDATA_IO_FIXTURE_TTL
    )
    catalog, _, _ = _footballdata_io_leagues(settings)
    league_names = {item.get('league_id'): item.get('name') for item in catalog}
    with _FOOTBALLDATA_IO_MATCH_CACHE_LOCK:
        if status == 200:
            matches = [item for item in (
                _footballdata_io_normalize_match(
                    row,
                    league_names.get((row.get('league') or {}).get('league_id'))
                    if isinstance(row.get('league'), dict) else None,
                )
                for row in _footballdata_io_rows(payload, 'matches', 'fixtures', 'events')
            ) if item]
            matches.sort(key=lambda item: (item.get('day') or '', item.get('utcDate') or ''))
            _FOOTBALLDATA_IO_MATCH_CACHE.update({
                'at': time.monotonic(), 'matches': matches,
                'updated_at': yemen_now().isoformat(), 'last_error': None,
            })
            return list(matches)
        _FOOTBALLDATA_IO_MATCH_CACHE['last_error'] = (payload.get('error') or {}).get('message', 'تعذر جلب بيانات Footballdata.io.')
        if _FOOTBALLDATA_IO_MATCH_CACHE.get('matches'):
            return list(_FOOTBALLDATA_IO_MATCH_CACHE['matches'])
    return None


def _footballdata_io_slug_id(slug):
    match = re.fullmatch(r'fdio-(\d{1,12})', str(slug or ''))
    return int(match.group(1)) if match else None


def _footballdata_io_fixture_payload(slug, params, settings=None, force=False):
    league_id = _footballdata_io_slug_id(slug)
    if league_id is None:
        return {'error': 'معرّف بطولة Footballdata.io غير صالح.'}, 400
    catalog, _, _ = _footballdata_io_leagues(settings)
    league_fallback = next((item.get('name') for item in catalog if item.get('league_id') == league_id), None)
    upstream = {}
    for name in ('from', 'to'):
        value = params.get(name)
        if value:
            upstream[name] = f'{value[:4]}-{value[4:6]}-{value[6:]}'
    if params.get('status') and params.get('status') != 'all':
        upstream['status'] = params['status']
    upstream['page'] = params.get('page', 1)
    upstream['limit'] = min(int(params.get('limit') or 100), 100)
    payload, status = _footballdata_io_request(
        f'leagues/{league_id}/matches', upstream, settings=settings, force=force,
        ttl=_FOOTBALLDATA_IO_FIXTURE_TTL,
    )
    if status != 200:
        return payload, status
    rows = [item for item in (
        _footballdata_io_normalize_match(row, league_fallback)
        for row in _footballdata_io_rows(payload, 'matches', 'fixtures', 'events')
    ) if item]
    rows.sort(key=lambda item: (item.get('day') or '', item.get('utcDate') or ''))
    return {'events': rows, 'matches': rows, 'meta': payload.get('meta', {}), 'source': 'footballdata.io'}, 200


def _footballdata_io_standings_payload(slug, settings=None, force=False):
    league_id = _footballdata_io_slug_id(slug)
    if league_id is None:
        return {'error': 'معرّف بطولة Footballdata.io غير صالح.'}, 400
    payload, status = _footballdata_io_request(
        f'leagues/{league_id}/standings', {}, settings=settings, force=force, ttl=6 * 60 * 60
    )
    if status != 200:
        return payload, status
    data = payload.get('data') if isinstance(payload.get('data'), dict) else {}
    league = data.get('league') if isinstance(data.get('league'), dict) else {}
    catalog, _, _ = _footballdata_io_leagues(settings)
    league_name = next((item.get('name') for item in catalog if item.get('league_id') == league_id), None)
    league_name = str(league_name or league.get('competition_name') or league.get('name') or 'الترتيب العام')
    entries = []
    standings = data.get('standings') if isinstance(data.get('standings'), list) else []
    for row in standings:
        if not isinstance(row, dict):
            continue
        team = row.get('team') if isinstance(row.get('team'), dict) else {}
        record = row.get('record') if isinstance(row.get('record'), dict) else {}
        goals = row.get('goals') if isinstance(row.get('goals'), dict) else {}
        normalized_team = {
            'id': team.get('team_id'), 'name': team.get('team_name') or team.get('full_name'),
            'displayName': team.get('team_name_clean') or team.get('team_name') or team.get('full_name'),
            'logo': team.get('team_logo') or '',
        }
        stats = [
            {'name': 'gamesPlayed', 'value': record.get('matches_played')},
            {'name': 'wins', 'value': record.get('wins')}, {'name': 'ties', 'value': record.get('draws')},
            {'name': 'losses', 'value': record.get('losses')}, {'name': 'goalsFor', 'value': goals.get('for')},
            {'name': 'goalsAgainst', 'value': goals.get('against')}, {'name': 'goalDifference', 'value': goals.get('difference')},
            {'name': 'points', 'value': record.get('points')},
        ]
        entries.append({'rank': row.get('position'), 'team': normalized_team, 'stats': stats})
    result = {'name': league_name, 'children': [{'name': league_name, 'standings': {'entries': entries}}], 'meta': payload.get('meta', {})}
    return _soccer_localize_team_data(result), 200


def _footballdata_io_teams_payload(slug, settings=None, force=False):
    league_id = _footballdata_io_slug_id(slug)
    if league_id is None:
        return {'error': 'معرّف بطولة Footballdata.io غير صالح.'}, 400
    payload, status = _footballdata_io_request(
        f'leagues/{league_id}/teams', {'page': 1, 'limit': 100}, settings=settings, force=force, ttl=6 * 60 * 60
    )
    if status != 200:
        return payload, status
    data = payload.get('data') if isinstance(payload.get('data'), dict) else {}
    clubs = []
    for team in data.get('teams', []) if isinstance(data.get('teams'), list) else []:
        if not isinstance(team, dict):
            continue
        clubs.append({
            'id': team.get('team_id'), 'name': team.get('team_name') or team.get('full_name'),
            'displayName': team.get('team_name_clean') or team.get('team_name') or team.get('full_name'),
            'logo': team.get('team_logo') or '',
        })
    return {'clubs': [_soccer_localize_club(item) for item in clubs], 'meta': payload.get('meta', {}), 'source': 'footballdata.io'}, 200


def _soccer_fixture_date(value):
    text = str(value or '').strip()
    if re.fullmatch(r'\d{8}', text):
        return text
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', text):
        try:
            datetime.strptime(text, '%Y-%m-%d')
        except ValueError:
            return None
        return text.replace('-', '')
    return None


def _soccer_event_to_live_match(event, league):
    if not isinstance(event, dict):
        return None
    competitions = event.get('competitions') if isinstance(event.get('competitions'), list) else []
    competition = competitions[0] if competitions and isinstance(competitions[0], dict) else {}
    competitors = competition.get('competitors') if isinstance(competition.get('competitors'), list) else event.get('competitors', [])
    home = next((row for row in competitors if isinstance(row, dict) and str(row.get('homeAway') or '').lower() == 'home'), {})
    away = next((row for row in competitors if isinstance(row, dict) and str(row.get('homeAway') or '').lower() == 'away'), {})
    def team_name(row, fallback):
        team = row.get('team') if isinstance(row.get('team'), dict) else {}
        return str(team.get('displayName') or team.get('name') or row.get('name') or row.get('displayName') or fallback).strip()
    date_text = str(competition.get('date') or event.get('date') or event.get('utcDate') or '').strip()
    stamp = None
    if date_text:
        try:
            stamp = datetime.fromisoformat(date_text.replace('Z', '+00:00'))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            stamp = to_yemen(stamp)
        except (ValueError, TypeError):
            stamp = None
    status_data = competition.get('status') if isinstance(competition.get('status'), dict) else event.get('status', {})
    status_data = status_data if isinstance(status_data, dict) else {}
    status_type = status_data.get('type') if isinstance(status_data.get('type'), dict) else {}
    state = str(status_type.get('state') or '').lower()
    status_code = str(status_type.get('name') or '').upper()
    if state == 'in' or 'IN_PROGRESS' in status_code or 'HALFTIME' in status_code:
        match_status = 'استراحة' if 'HALFTIME' in status_code else 'مباشر'
    elif state == 'post' or status_type.get('completed') or status_code in {'STATUS_FINAL', 'STATUS_FULL_TIME'}:
        match_status = 'انتهت'
    else:
        match_status = _SOCCER_STATUS_TRANSLATIONS.get(status_code, 'قادمة')
    def score_for(row):
        value = row.get('score') if isinstance(row, dict) else None
        try:
            return int(value) if value not in (None, '') else None
        except (TypeError, ValueError):
            return None
    completed_or_live = match_status in {'مباشر', 'استراحة', 'انتهت'}
    clock = str(status_data.get('displayClock') or '').strip()
    minute_match = re.search(r'\d+', clock)
    venue_data = competition.get('venue') if isinstance(competition.get('venue'), dict) else event.get('venue', {})
    venue = str((venue_data or {}).get('displayName') or (venue_data or {}).get('fullName') or '').strip() if isinstance(venue_data, dict) else ''
    home_team = home.get('team') if isinstance(home.get('team'), dict) else {}
    away_team = away.get('team') if isinstance(away.get('team'), dict) else {}
    return {
        'id': str(event.get('id') or event.get('uid') or ''),
        'league': _arabic_competition(league),
        'home': _arabic_club(team_name(home, 'الفريق الأول')),
        'away': _arabic_club(team_name(away, 'الفريق الثاني')),
        'homeLogo': str(home_team.get('logo') or ''),
        'awayLogo': str(away_team.get('logo') or ''),
        'day': stamp.date().isoformat() if stamp else '',
        'kickoff': stamp.strftime('%H:%M') if stamp else '',
        'utcDate': date_text,
        'homeScore': score_for(home) if completed_or_live else None,
        'awayScore': score_for(away) if completed_or_live else None,
        'status': match_status,
        'minute': minute_match.group(0) if minute_match and match_status == 'مباشر' else None,
        'venue': venue,
        'stage': str(competition.get('name') or event.get('shortName') or ''),
        'data_source': 'worldcup26',
    }


def _soccer_fixtures_payload(slug, params, force=False):
    payload, status = _soccer_proxy_get(f'{slug}/fixtures', params, force=force)
    if status != 200:
        return payload, status
    if not isinstance(payload, dict):
        return {'error': 'صيغة جدول المباريات غير صالحة من المصدر.'}, 502
    league_info = payload.get('league') if isinstance(payload.get('league'), dict) else {}
    league_name = str(league_info.get('name') or slug)
    events = payload.get('events') if isinstance(payload.get('events'), list) else []
    matches = [item for event in events if (item := _soccer_event_to_live_match(event, league_name))]
    result = dict(payload)
    result['matches'] = matches
    result['source'] = 'worldcup26'
    result['fetched_at'] = yemen_now().isoformat()
    return result, 200

def _match_quality(match):
    if not isinstance(match, dict):
        return 0
    score = 0
    if str(match.get('data_source') or '').strip() in {'api-football', 'football-data.org'}:
        score += 2
    if match.get('homeScore') is not None and match.get('awayScore') is not None:
        score += 3
    elif match.get('status') and str(match.get('status') or '').strip() not in {'', 'قادمة'}:
        score += 1
    if match.get('minute') not in (None, ''):
        score += 2
    if match.get('utcDate'):
        score += 1
    if match.get('venue'):
        score += 1
    return score


def _match_identity(match):
    if not isinstance(match, dict):
        return ('invalid', uuid.uuid4().hex)
    raw_id = match.get('id')
    if raw_id not in (None, ''):
        return ('id', str(raw_id))
    try:
        date = str(match.get('day') or match.get('utcDate') or '').split('T', 1)[0]
    except Exception:
        date = ''
    home = str(match.get('home') or '').strip().casefold()
    away = str(match.get('away') or '').strip().casefold()
    league = str(match.get('league') or '').strip().casefold()
    return ('fixture', date, league, home, away)


def _merge_match_items(existing, incoming):
    if not isinstance(existing, dict):
        return incoming
    if not isinstance(incoming, dict):
        return existing
    preferred = incoming if _match_quality(incoming) >= _match_quality(existing) else existing
    for field in ['id', 'day', 'kickoff', 'league', 'home', 'away', 'homeScore', 'awayScore', 'status', 'minute', 'venue', 'stage', 'referee', 'utcDate', 'data_source']:
        if field not in preferred:
            preferred[field] = existing.get(field) or incoming.get(field)
        current_value = preferred.get(field)
        if field in {'homeScore', 'awayScore', 'minute'}:
            if current_value in (None, ''):
                preferred[field] = existing.get(field) if incoming.get(field) in (None, '') else incoming.get(field)
        elif current_value in (None, '', []):
            preferred[field] = existing.get(field) if incoming.get(field) in (None, '', []) else incoming.get(field)
    if incoming.get('data_source') and not preferred.get('data_source'):
        preferred['data_source'] = incoming.get('data_source')
    return preferred


def _football_matches(settings):
    key = football_data_key(settings)
    if not key:
        return None
    now = time.monotonic()
    with _FOOTBALL_CACHE_LOCK:
        cached = _FOOTBALL_CACHE.get('matches') or []
        if cached and now - _FOOTBALL_CACHE.get('at', 0.0) < 30:
            return list(cached)
        today = yemen_now().date()
        start_date = today - timedelta(days=7)
        end_date = today + timedelta(days=14)
        windows = []
        current = start_date
        while current <= end_date:
            batch_end = min(current + timedelta(days=9), end_date)
            windows.append((current, batch_end))
            current = batch_end + timedelta(days=1)
        seen = {}
        for date_from, date_to in windows:
            query = urlencode({'dateFrom': date_from.isoformat(), 'dateTo': date_to.isoformat()})
            separator = '&' if '?' in FOOTBALL_DATA_URL else '?'
            request_url = f'{FOOTBALL_DATA_URL}{separator}{query}'
            req = URLRequest(request_url, headers={
                'X-Auth-Token': key, 'Accept': 'application/json', 'User-Agent': 'MarzouqiFlix/1.0',
            })
            try:
                with urlopen(req, timeout=12) as response:
                    raw = response.read(10 * 1024 * 1024)
                payload = json.loads(raw.decode('utf-8'))
            except HTTPError as error:
                body = ''
                try:
                    body = error.read(1200).decode('utf-8', errors='replace').replace('\r\n', ' ')
                except Exception:
                    pass
                logger.error(
                    'Football-Data matches HTTP error: status=%s reason=%s url=%s dateFrom=%s dateTo=%s body=%s',
                    error.code, error.reason, request_url, date_from.isoformat(), date_to.isoformat(), body[:1200],
                )
                if error.code in (429, 403):
                    retry_after = 0
                    try:
                        retry_after = int((error.headers or {}).get('Retry-After', 0) or 0)
                    except (TypeError, ValueError):
                        retry_after = 0
                    if retry_after > 0:
                        time.sleep(min(retry_after, 30))
                if cached:
                    return list(cached)
                return None
            except URLError as error:
                logger.error(
                    'Football-Data matches network error: reason=%s url=%s dateFrom=%s dateTo=%s',
                    error.reason, request_url, date_from.isoformat(), date_to.isoformat(),
                )
                if cached:
                    return list(cached)
                return None
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as error:
                logger.error(
                    'Football-Data matches invalid JSON: error=%s url=%s dateFrom=%s dateTo=%s',
                    error, request_url, date_from.isoformat(), date_to.isoformat(),
                )
                if cached:
                    return list(cached)
                return None
            except Exception as error:
                logger.exception(
                    'Football-Data matches unexpected error: type=%s url=%s dateFrom=%s dateTo=%s',
                    type(error).__name__, request_url, date_from.isoformat(), date_to.isoformat(),
                )
                if cached:
                    return list(cached)
                return None
            if not isinstance(payload, dict):
                continue
            status_names = {
                'IN_PLAY': 'مباشر', 'PAUSED': 'استراحة', 'FINISHED': 'انتهت',
                'POSTPONED': 'مؤجلة', 'SUSPENDED': 'متوقفة', 'CANCELLED': 'ملغاة',
                'AWARDED': 'حُسمت', 'TIMED': 'قادمة', 'SCHEDULED': 'قادمة',
            }
            for index, match in enumerate(payload.get('matches') or []):
                if not isinstance(match, dict):
                    continue
                try:
                    utc = datetime.fromisoformat(str(match.get('utcDate') or '').replace('Z', '+00:00'))
                    local = to_yemen(utc)
                except (TypeError, ValueError):
                    local = yemen_now()
                score = match.get('score') if isinstance(match.get('score'), dict) else {}
                goals = score.get('fullTime') if isinstance(score.get('fullTime'), dict) else (score.get('halfTime') if isinstance(score.get('halfTime'), dict) else {})
                home_score, away_score = goals.get('home'), goals.get('away')
                minute_value = match.get('minute') if isinstance(match.get('minute'), dict) else match.get('minute')
                minute = minute_value.get('elapsed') if isinstance(minute_value, dict) else minute_value
                competition = (match.get('competition') or {}).get('name') if isinstance(match.get('competition'), dict) else 'مباراة'
                referees = match.get('referees') or []
                referee = (referees[0] or {}).get('name') if referees and isinstance(referees[0], dict) else ''
                stage = match.get('stage') or ''
                venue = match.get('venue') or ''
                item = {
                    'id': f"football-data-{match.get('id', index)}",
                    'day': local.date().isoformat(),
                    'kickoff': local.strftime('%I:%M %p').replace('AM', 'ص').replace('PM', 'م'),
                    'league': _arabic_competition(competition),
                    'home': _arabic_club((match.get('homeTeam') or {}).get('name') or (match.get('homeTeam') or {}).get('shortName')),
                    'away': _arabic_club((match.get('awayTeam') or {}).get('name') or (match.get('awayTeam') or {}).get('shortName')),
                    'homeScore': home_score,
                    'awayScore': away_score,
                    'status': status_names.get(str(match.get('status') or '').upper(), 'قادمة'),
                    'minute': minute,
                    'venue': _arabic_club(venue) if venue else '',
                    'stage': _arabic_club(stage) if stage else '',
                    'referee': _arabic_club(referee) if referee else '',
                    'utcDate': match.get('utcDate') or '',
                    'data_source': 'football-data.org',
                    'accent': ['pink', 'cyan', 'violet', 'gold', 'blue'][index % 5],
                }
                key_name = _match_identity(item)
                if key_name in seen:
                    seen[key_name] = _merge_match_items(seen[key_name], item)
                else:
                    seen[key_name] = item
        if not seen:
            if cached:
                return list(cached)
            return None
        output = list(seen.values())
        output.sort(key=lambda item: (str(item.get('day') or ''), str(item.get('utcDate') or item.get('kickoff') or ''), str(item.get('league') or '')))
        refreshed_at = yemen_now().isoformat()
        _FOOTBALL_CACHE.update({'at': now, 'matches': output, 'updated_at': refreshed_at, 'last_error': None})
        return list(output)


def _openfootball_matches():
    """Load free public-domain fixtures/results from OpenFootball JSON datasets.

    OpenFootball is a fixtures/results source, not a live-score provider. Missing
    league files are skipped so one unavailable dataset cannot break the others.
    """
    now = time.monotonic()
    with _OPENFOOTBALL_CACHE_LOCK:
        cached = _OPENFOOTBALL_CACHE
        if now - cached['at'] < _OPENFOOTBALL_TTL:
            return list(cached['matches'])

        today = yemen_now().date()
        season = f"{today.year}-{str(today.year + 1)[-2:]}"
        output = []
        seen = set()
        for code, league_label in OPENFOOTBALL_DATASETS.items():
            url = f'https://raw.githubusercontent.com/openfootball/football.json/master/{season}/{code}.json'
            req = URLRequest(url, headers={
                'Accept': 'application/json',
                'User-Agent': 'MarzouqiFlix/1.0 (OpenFootball public dataset)',
            })
            try:
                with urlopen(req, timeout=8) as response:
                    payload = json.loads(response.read().decode('utf-8'))
            except HTTPError as error:
                if error.code != 404:
                    logger.info('OpenFootball dataset unavailable: %s HTTP %s', code, error.code)
                continue
            except (URLError, TimeoutError, json.JSONDecodeError, UnicodeError) as error:
                logger.info('OpenFootball dataset unavailable: %s (%s)', code, type(error).__name__)
                continue

            for index, match in enumerate(payload.get('matches') or []):
                if not isinstance(match, dict):
                    continue
                home = str(match.get('team1') or '').strip()
                away = str(match.get('team2') or '').strip()
                raw_date = str(match.get('date') or '').strip()
                if not home or not away:
                    continue
                try:
                    match_date = datetime.strptime(raw_date[:10], '%Y-%m-%d').date()
                except ValueError:
                    continue
                if match_date < today - timedelta(days=7) or match_date > today + timedelta(days=21):
                    continue
                score = match.get('score') if isinstance(match.get('score'), dict) else {}
                full_time = score.get('ft') if isinstance(score, dict) else None
                has_score = isinstance(full_time, (list, tuple)) and len(full_time) == 2
                home_score = away_score = None
                if has_score:
                    try:
                        home_score, away_score = int(full_time[0]), int(full_time[1])
                    except (TypeError, ValueError):
                        has_score = False
                        home_score = away_score = None
                identity = (match_date.isoformat(), home.casefold(), away.casefold())
                if identity in seen:
                    continue
                seen.add(identity)
                output.append({
                    'id': f"openfootball-{code}-{match_date.isoformat()}-{index}",
                    'day': match_date.isoformat(),
                    'kickoff': '',
                    'league': league_label,
                    'home': _arabic_club(home),
                    'away': _arabic_club(away),
                    'homeScore': home_score,
                    'awayScore': away_score,
                    'status': 'انتهت' if has_score else 'قادمة',
                    'minute': None,
                    'venue': '',
                    'stage': _arabic_club(match.get('round') or '') if match.get('round') else '',
                    'referee': '',
                    'utcDate': raw_date,
                    'data_source': 'OpenFootball',
                    'accent': ['pink', 'cyan', 'violet', 'gold', 'blue'][len(output) % 5],
                })

        output.sort(key=lambda item: (item['day'], item['league'], item['home']))
        refreshed_at = yemen_now().isoformat()
        _OPENFOOTBALL_CACHE.update({'at': now, 'matches': output, 'updated_at': refreshed_at})
        return list(output)


def _api_football_request(endpoint, params, api_key):
    query = urlencode(params)
    url = f'https://v3.football.api-sports.io/{endpoint}?{query}'
    req = URLRequest(url, headers={
        'x-apisports-key': api_key,
        'Accept': 'application/json',
        'User-Agent': 'MarzouqiFlix/1.0',
    })
    try:
        with urlopen(req, timeout=15) as response:
            raw = response.read(12 * 1024 * 1024 + 1)
    except HTTPError:
        raise
    except URLError as error:
        raise ValueError(f'API-Football network error: {error.reason}') from error
    if len(raw) > 12 * 1024 * 1024:
        raise ValueError('API-Football response exceeded the size limit')
    try:
        payload = json.loads(raw.decode('utf-8'))
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError(f'API-Football invalid JSON: {error}') from error
    if not isinstance(payload, dict):
        raise ValueError('API-Football response format is invalid')
    errors = payload.get('errors')
    if errors:
        raise ValueError(f'API-Football returned an error: {errors}')
    rows = payload.get('response')
    if rows is None:
        raise ValueError('API-Football response missing the response key')
    if not isinstance(rows, list):
        raise ValueError('API-Football response format is invalid')
    return rows


def _api_football_league_id(country, season, api_key):
    rows = _api_football_request('leagues', {'country': country, 'season': season}, api_key)
    expected_names = {
        'Egypt': ('egyptian premier league', 'premier league', 'egypt premier league'),
        'Saudi Arabia': ('saudi pro league', 'saudi professional league', 'roshn saudi league'),
        'Spain': ('la liga', 'primera division', 'primera división'),
    }
    candidates = expected_names.get(country, ())
    for item in rows:
        if not isinstance(item, dict):
            continue
        league = item.get('league') or {}
        country_data = item.get('country') or {}
        if not isinstance(league, dict) or not isinstance(country_data, dict):
            continue
        name = str(league.get('name') or '').strip().casefold()
        country_name = str(country_data.get('name') or '').strip().casefold()
        if country_name and country_name != country.casefold():
            continue
        if any(token in name for token in candidates):
            try:
                return int(league['id'])
            except (KeyError, TypeError, ValueError):
                continue
    raise ValueError(f'API-Football league not found: {country}')


def _api_football_conference_league_id(season, api_key):
    """Find the current UEFA Conference League ID from API-Football, never hard-code IDs."""
    rows = _api_football_request('leagues', {'search': 'Conference League', 'season': season}, api_key)
    accepted_names = {'uefa conference league', 'uefa europa conference league'}
    for item in rows:
        if not isinstance(item, dict):
            continue
        league = item.get('league') or {}
        if not isinstance(league, dict):
            continue
        if str(league.get('name') or '').strip().casefold() not in accepted_names:
            continue
        try:
            return int(league['id'])
        except (KeyError, TypeError, ValueError):
            continue
    raise ValueError(f'API-Football league not found: UEFA Conference League {season}')


def _api_football_matches(settings):
    """Fetch the current-season fixtures for available leagues without failing the whole feed when one league is unavailable."""
    api_key = api_football_key(settings)
    if not api_key:
        return None
    current_date = yemen_now().date()
    season = current_date.year if current_date.month >= 8 else current_date.year - 1
    now = time.monotonic()
    with _API_FOOTBALL_CACHE_LOCK:
        cached_matches = _API_FOOTBALL_CACHE.get('matches') or []
        if (_API_FOOTBALL_CACHE.get('season') == season and cached_matches
                and now - _API_FOOTBALL_CACHE.get('at', 0.0) < _API_FOOTBALL_FIXTURES_TTL):
            return list(cached_matches)
        try:
            league_cache = _API_FOOTBALL_LEAGUES_CACHE
            if (league_cache.get('season') == season and league_cache.get('ids')
                    and {'Egypt', 'Saudi Arabia', 'Spain', 'UEFA Conference League'}.issubset(league_cache['ids'])
                    and now - league_cache.get('at', 0.0) < _API_FOOTBALL_LEAGUES_TTL):
                league_ids = dict(league_cache['ids'])
            else:
                league_ids = {}
                for country in ('Egypt', 'Saudi Arabia', 'Spain'):
                    try:
                        league_ids[country] = _api_football_league_id(country, season, api_key)
                    except Exception as error:
                        logger.warning('API-Football league unavailable for %s season %s: %s', country, season, error)
                try:
                    league_ids['UEFA Conference League'] = _api_football_conference_league_id(season, api_key)
                except Exception as error:
                    logger.warning('API-Football Conference League unavailable for season %s: %s', season, error)
                _API_FOOTBALL_LEAGUES_CACHE.update({'at': now, 'season': season, 'ids': league_ids})
            if not league_ids:
                if cached_matches:
                    return list(cached_matches)
                return None

            raw_by_country = {}
            for country, league_id in league_ids.items():
                try:
                    raw_by_country[country] = _api_football_request(
                        'fixtures', {'league': league_id, 'season': season}, api_key
                    )
                except Exception as error:
                    logger.exception('API-Football fixtures fetch failed for %s league_id=%s season=%s', country, league_id, season)
            if not raw_by_country:
                if cached_matches:
                    return list(cached_matches)
                return None

            status_names = {
                '1H': 'مباشر', '2H': 'مباشر', 'LIVE': 'مباشر', 'ET': 'مباشر', 'P': 'مباشر',
                'HT': 'استراحة', 'FT': 'انتهت', 'AET': 'انتهت', 'PEN': 'انتهت',
                'PST': 'مؤجلة', 'SUSP': 'متوقفة', 'INT': 'متوقفة', 'CANC': 'ملغاة',
                'ABD': 'متوقفة', 'AWD': 'انتهت', 'WO': 'انتهت', 'NS': 'قادمة', 'TBD': 'قادمة',
            }
            league_labels = {
                'Egypt': 'الدوري المصري للمحترفين',
                'Saudi Arabia': 'الدوري السعودي للمحترفين',
                'Spain': 'الدوري الإسباني',
                'UEFA Conference League': 'دوري المؤتمر الأوروبي',
            }
            seen = {}
            for country, rows in raw_by_country.items():
                league_label = league_labels.get(country, _arabic_competition(country))
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    fixture = row.get('fixture') or {}
                    teams = row.get('teams') or {}
                    home = teams.get('home') or {}
                    away = teams.get('away') or {}
                    if not isinstance(fixture, dict):
                        continue
                    try:
                        fixture_id = int(fixture.get('id'))
                        kickoff = to_yemen(datetime.fromisoformat(str(fixture.get('date') or '').replace('Z', '+00:00')))
                    except (TypeError, ValueError):
                        continue
                    home_name = str(home.get('name') or '').strip()
                    away_name = str(away.get('name') or '').strip()
                    if not home_name or not away_name:
                        continue
                    status = fixture.get('status') if isinstance(fixture.get('status'), dict) else {}
                    scores = row.get('goals') if isinstance(row.get('goals'), dict) else {}
                    elapsed = status.get('elapsed')
                    home_score = scores.get('home') if isinstance(scores.get('home'), (int, float)) and not isinstance(scores.get('home'), bool) else None
                    away_score = scores.get('away') if isinstance(scores.get('away'), (int, float)) and not isinstance(scores.get('away'), bool) else None
                    item = {
                        'id': f"apifootball-{fixture_id}",
                        'day': kickoff.date().isoformat(),
                        'kickoff': kickoff.strftime('%I:%M %p').replace('AM', 'ص').replace('PM', 'م'),
                        'league': league_label,
                        'home': _arabic_club(home_name),
                        'away': _arabic_club(away_name),
                        'homeScore': home_score,
                        'awayScore': away_score,
                        'status': status_names.get(str(status.get('short') or '').upper(), 'قادمة'),
                        'minute': elapsed,
                        'venue': _arabic_club(str((fixture.get('venue') or {}).get('name') or '').strip()),
                        'stage': _arabic_club(str((row.get('league') or {}).get('round') or '').strip()),
                        'referee': _arabic_club(str(fixture.get('referee') or '').strip()),
                        'utcDate': fixture.get('date') or '',
                        'data_source': 'api-football',
                        'accent': ['pink', 'cyan', 'violet', 'gold', 'blue'][len(seen) % 5],
                    }
                    identity = _match_identity(item)
                    seen[identity] = _merge_match_items(seen.get(identity), item)
            output = list(seen.values())
            output.sort(key=lambda item: (str(item.get('day') or ''), str(item.get('utcDate') or item.get('kickoff') or ''), str(item.get('league') or '')))
            refreshed_at = yemen_now().isoformat()
            _API_FOOTBALL_CACHE.update({
                'at': time.monotonic(), 'matches': output, 'updated_at': refreshed_at, 'season': season, 'last_error': None,
            })
            return list(output)
        except Exception:
            logger.exception('API-Football schedule unavailable')
            if cached_matches:
                return list(cached_matches)
            return None


def _source_status_snapshot(source_name, cache, cache_lock, default_status='unavailable'):
    if not cache:
        return {'status': default_status, 'updated_at': None, 'error': None}
    with cache_lock:
        rows = cache.get('matches') or []
        updated_at = cache.get('updated_at')
        last_error = cache.get('last_error')
        if rows:
            return {'status': 'ok', 'updated_at': updated_at, 'error': last_error, 'match_count': len(rows)}
        return {'status': 'error' if last_error else default_status, 'updated_at': updated_at, 'error': last_error, 'match_count': 0}


def _build_live_matches_payload(settings, force=False):
    manual = settings.get('live_matches', [])
    manual = manual if isinstance(manual, list) else []
    manual = [{
        **item,
        'league': _arabic_competition(item.get('league') or 'مباراة'),
        'home': _arabic_club(item.get('home') or 'الفريق الأول'),
        'away': _arabic_club(item.get('away') or 'الفريق الثاني'),
        'venue': _arabic_club(item.get('venue')) if item.get('venue') else '',
        'stage': _arabic_club(item.get('stage')) if item.get('stage') else '',
        'referee': _arabic_club(item.get('referee')) if item.get('referee') else '',
    } for item in manual if isinstance(item, dict)]

    providers = []
    football_data = _football_matches(settings)
    if football_data:
        providers.append(('football-data.org', football_data))
    api_football = _api_football_matches(settings)
    if api_football:
        providers.append(('api-football', api_football))
    openfootball = _openfootball_matches()
    if openfootball:
        providers.append(('openfootball', openfootball))
    footballdata_io = _footballdata_io_matches(settings, force=force)
    if footballdata_io:
        providers.append(('footballdata.io', footballdata_io))

    merged_by_identity = {}
    for provider_name, rows in providers:
        for item in rows:
            if not isinstance(item, dict):
                continue
            item = dict(item)
            if item.get('data_source') is None:
                item['data_source'] = provider_name
            identity = _match_identity(item)
            if identity in merged_by_identity:
                merged_by_identity[identity] = _merge_match_items(merged_by_identity[identity], item)
            else:
                merged_by_identity[identity] = item
    for item in manual:
        item = dict(item)
        if item.get('data_source') is None:
            item['data_source'] = 'local'
        identity = _match_identity(item)
        if identity not in merged_by_identity:
            merged_by_identity[identity] = item

    combined = list(merged_by_identity.values())
    combined.sort(key=lambda item: (str(item.get('day') or ''), str(item.get('utcDate') or item.get('kickoff') or ''), str(item.get('league') or '')))

    source_names = [name for name, rows in providers if rows]
    if manual:
        source_names.append('local')
    source = '+'.join(source_names) if source_names else 'unconfigured'

    source_status = {
        'football-data.org': _source_status_snapshot('football-data.org', _FOOTBALL_CACHE, _FOOTBALL_CACHE_LOCK),
        'api-football': _source_status_snapshot('api-football', _API_FOOTBALL_CACHE, _API_FOOTBALL_CACHE_LOCK),
        'openfootball': _source_status_snapshot('openfootball', _OPENFOOTBALL_CACHE, _OPENFOOTBALL_CACHE_LOCK),
        'footballdata.io': _source_status_snapshot('footballdata.io', _FOOTBALLDATA_IO_MATCH_CACHE, _FOOTBALLDATA_IO_MATCH_CACHE_LOCK, default_status='ok' if footballdata_io_key(settings) else 'not-configured'),
        'local': {'status': 'ok' if manual else 'not-configured', 'updated_at': None, 'error': None, 'match_count': len(manual)},
    }
    timestamps = [value['updated_at'] for value in source_status.values() if value.get('updated_at')]
    updated_at = max(timestamps) if timestamps else yemen_now().isoformat()

    return {
        'matches': combined,
        'match_source': source,
        'source_status': source_status,
        'updated_at': updated_at,
    }


def get_live_matches(settings):
    payload = _build_live_matches_payload(settings)
    return payload['matches'], payload['match_source']


class FootballDataRateLimited(Exception):
    """Raised when football-data.org answers with HTTP 429 and no cache is available."""


def get_football_table(kind, competition_code, settings):
    key = football_data_key(settings)
    if not key:
        raise LookupError('لم يُضبط مفتاح Football-Data بعد.')
    cache_key = (kind, competition_code)
    now = time.monotonic()
    with _FOOTBALL_TABLE_LOCK:
        cached = _FOOTBALL_TABLE_CACHE.get(cache_key)
        if cached and now - cached['at'] < 900:
            return cached['data']
        endpoint = 'standings' if kind == 'standings' else 'scorers'
        query = '?limit=20' if kind == 'scorers' else ''
        request_url = f'{FOOTBALL_DATA_BASE_URL}/competitions/{competition_code}/{endpoint}{query}'
        req = URLRequest(request_url, headers={
            'X-Auth-Token': key, 'Accept': 'application/json', 'User-Agent': 'MarzouqiFlix/1.0',
        })
        try:
            with urlopen(req, timeout=12) as response:
                payload = json.loads(response.read().decode('utf-8'))
        except HTTPError as error:
            try:
                body = error.read(1200).decode('utf-8', errors='replace').replace('\r\n', ' ')
            except Exception:
                body = ''
            logger.error('Football-Data %s HTTP error: status=%s reason=%s url=%s body=%s',
                         endpoint, error.code, error.reason, request_url, body[:1200])
            if cached:
                stale = dict(cached['data'])
                stale['stale'] = True
                return stale
            if error.code == 429:
                raise FootballDataRateLimited('مصدر البيانات يطلب تقليل معدل التحديث. أعد المحاولة بعد دقيقة.') from error
            raise
        except URLError as error:
            logger.error('Football-Data %s network error: reason=%s url=%s', endpoint, error.reason, request_url)
            if cached:
                stale = dict(cached['data'])
                stale['stale'] = True
                return stale
            raise
        except json.JSONDecodeError as error:
            logger.error('Football-Data %s invalid JSON: error=%s url=%s', endpoint, error, request_url)
            if cached:
                stale = dict(cached['data'])
                stale['stale'] = True
                return stale
            raise

        rows = []
        if kind == 'standings':
            blocks = payload.get('standings') or []
            block = next((item for item in blocks if item.get('type') == 'TOTAL'), blocks[0] if blocks else {})
            for row in block.get('table') or []:
                team = row.get('team') or {}
                rows.append({
                    'position': row.get('position'),
                    'team': _arabic_club(team.get('name') or team.get('shortName')),
                    'played': row.get('playedGames'), 'won': row.get('won'),
                    'draw': row.get('draw'), 'lost': row.get('lost'),
                    'goals_for': row.get('goalsFor'), 'goals_against': row.get('goalsAgainst'),
                    'goal_difference': row.get('goalDifference'), 'points': row.get('points'),
                })
        else:
            for index, row in enumerate(payload.get('scorers') or []):
                player, team = row.get('player') or {}, row.get('team') or {}
                rows.append({
                    'position': index + 1,
                    'player': _arabic_club(player.get('name') or player.get('shortName')),
                    'team': _arabic_club(team.get('name') or team.get('shortName')),
                    'played': row.get('playedMatches'), 'goals': row.get('goals'),
                    'assists': row.get('assists'), 'penalties': row.get('penalties'),
                })
        season = payload.get('season') or {}
        season_label = str(season.get('startDate') or '')[:4]
        if season.get('endDate'):
            season_label += f"–{str(season.get('endDate'))[:4]}"
        result = {
            'kind': kind, 'competition': FOOTBALL_COMPETITIONS[competition_code],
            'competition_code': competition_code, 'season': season_label,
            'rows': rows, 'updated_at': yemen_now().isoformat(),
        }
        _FOOTBALL_TABLE_CACHE[cache_key] = {'at': now, 'data': result}
        return result


DEFAULT_HOMEPAGE_SECTIONS = [
    {'id': 'popular_movies', 'title': 'الأفلام الرائجة', 'enabled': True},
    {'id': 'popular_series', 'title': 'المسلسلات الرائجة', 'enabled': True},
    {'id': 'most_viewed', 'title': 'الأكثر مشاهدة', 'enabled': True},
    {'id': 'latest_anime', 'title': 'أحدث الأنمي', 'enabled': True},
    {'id': 'latest_arabic_movies', 'title': 'أحدث الأفلام العربية', 'enabled': True},
    {'id': 'latest_indian_movies', 'title': 'أحدث الأفلام الهندية', 'enabled': True},
    {'id': 'all_movies', 'title': 'كل الأفلام', 'enabled': True},
    {'id': 'latest_asian_movies', 'title': 'أحدث الأفلام الآسيوية', 'enabled': True},
    {'id': 'latest_series', 'title': 'أحدث المسلسلات', 'enabled': True},
    {'id': 'latest_movie_collections', 'title': 'أحدث سلاسل الأفلام', 'enabled': True},
    {'id': 'popular_actors', 'title': 'أشهر الممثلين', 'enabled': True},
]

CATEGORY_ICON_CHOICES = {
    'fa-folder': 'مجلد', 'fa-tag': 'وسم', 'fa-film': 'فيلم', 'fa-tv': 'تلفاز',
    'fa-clapperboard': 'سينما', 'fa-star': 'نجمة', 'fa-globe': 'عالمي',
    'fa-earth-asia': 'آسيا', 'fa-dragon': 'أنمي', 'fa-masks-theater': 'مسرح',
    'fa-book': 'كتب', 'fa-music': 'موسيقى', 'fa-gamepad': 'ألعاب',
    'fa-fire': 'رائج', 'fa-heart': 'مفضلة', 'fa-child': 'عائلي',
}


def category_parent_value(category):
    raw_parent = category.get('parent_id') if isinstance(category, dict) else None
    if raw_parent is None or (isinstance(raw_parent, str) and raw_parent.strip().lower() in ('', '0', 'null', 'none', 'undefined')) or raw_parent == 0:
        return None
    try:
        return int(raw_parent)
    except (TypeError, ValueError):
        return None


def category_icon_value(category):
    """Return a safe Font Awesome icon token, with sensible defaults for legacy categories."""
    icon = category.get('icon') if isinstance(category, dict) else None
    if isinstance(icon, str) and icon in CATEGORY_ICON_CHOICES:
        return icon
    parent_id = category_parent_value(category)
    return 'fa-tag' if parent_id not in (None, '', 0, '0') else 'fa-folder'


def homepage_category_country_group(name):
    """Keep regional category rows aligned with verified production-country metadata."""
    normalized = str(name or '').strip().replace('أ', 'ا').replace('إ', 'ا').replace('آ', 'ا')
    if any(token in normalized for token in ('هندي', 'هندية', 'الهند')):
        return 'india'
    if any(token in normalized for token in ('عربي', 'عربية', 'العرب')):
        return 'arabic'
    if any(token in normalized for token in ('اسيوي', 'اسيا', 'آسيوي', 'آسيا')):
        return 'asian'
    return None


def normalized_category_records(categories):
    """Return well-formed category dictionaries with canonical IDs, parents and icons."""
    if not isinstance(categories, list):
        return []
    normalized = []
    for category in categories:
        if not isinstance(category, dict):
            continue
        try:
            category_id = int(category.get('id'))
        except (TypeError, ValueError):
            continue
        normalized.append({
            **category,
            'id': category_id,
            'parent_id': category_parent_value(category),
            'icon': category_icon_value(category),
        })
    return normalized


def homepage_category_candidates():
    """Return each subcategory plus any standalone top-level category."""
    categories = load_data(CATEGORIES_FILE)
    valid = []
    for category in categories:
        try:
            category_id = int(category.get('id'))
        except (TypeError, ValueError, AttributeError):
            continue
        parent_id = category_parent_value(category)
        valid.append((category, category_id, parent_id))

    category_by_id = {category_id: category for category, category_id, _parent_id in valid}
    result = []
    children_by_parent = {}
    for category, category_id, parent_id in valid:
        if parent_id is not None:
            children_by_parent.setdefault(parent_id, []).append((category, category_id, parent_id))
    visited = set()

    def visit(entry, is_root=False):
        category, category_id, _parent_id = entry
        if category_id in visited:
            return
        visited.add(category_id)
        parent_id = category_parent_value(category)
        parent_category = category_by_id.get(parent_id)
        children = children_by_parent.get(category_id, [])
        if not is_root or not children:
            name = str(category.get('name') or f'تصنيف {category_id}').strip()[:80]
            name = name or f'تصنيف {category_id}'
            homepage_title = name if name.startswith('أحدث ') else f'أحدث {name}'
            result.append({
                'id': category_id,
                'title': homepage_title[:80],
                'icon': category_icon_value(category),
                'parent_id': parent_id,
                'parent_title': (str(parent_category.get('name') or '').strip()[:80]
                                 if isinstance(parent_category, dict) else None),
                'parent_icon': category_icon_value(parent_category) if isinstance(parent_category, dict) else None,
                'country_group': homepage_category_country_group(name),
            })
        for child in children:
            visit(child, False)

    for entry in valid:
        if entry[2] is None:
            visit(entry, True)
    for entry in valid:
        if entry[1] not in visited:
            visit(entry, entry[2] is None)
    return result


def get_homepage_config():
    settings = load_settings()
    saved = settings.get('homepage_sections')
    saved_by_id = {}
    order = []
    if isinstance(saved, list):
        for item in saved:
            if not isinstance(item, dict):
                continue
            section_id = item.get('id')
            if section_id in {entry['id'] for entry in DEFAULT_HOMEPAGE_SECTIONS} and section_id not in saved_by_id:
                saved_by_id[section_id] = item
                order.append(section_id)
    order.extend(entry['id'] for entry in DEFAULT_HOMEPAGE_SECTIONS if entry['id'] not in saved_by_id)
    defaults = {entry['id']: entry for entry in DEFAULT_HOMEPAGE_SECTIONS}
    sections = []
    for section_id in order:
        default = defaults[section_id]
        item = saved_by_id.get(section_id, {})
        title = str(item.get('title') or default['title']).strip()[:80] or default['title']
        sections.append({'id': section_id, 'title': title, 'enabled': item.get('enabled', True) is True})

    category_defaults = homepage_category_candidates()
    category_by_id = {item['id']: item for item in category_defaults}
    saved_category_by_id = {}
    category_order = []
    saved_categories = settings.get('homepage_category_sections')
    if isinstance(saved_categories, list):
        for item in saved_categories:
            if not isinstance(item, dict):
                continue
            try:
                category_id = int(item.get('id'))
            except (TypeError, ValueError):
                continue
            if category_id in category_by_id and category_id not in saved_category_by_id:
                saved_category_by_id[category_id] = item
                category_order.append(category_id)
    category_order.extend(item['id'] for item in category_defaults if item['id'] not in saved_category_by_id)
    category_sections = []
    for category_id in category_order:
        default = category_by_id[category_id]
        item = saved_category_by_id.get(category_id, {})
        category_sections.append({
            'id': category_id,
            'title': default['title'],
            'icon': default['icon'],
            'parent_id': default.get('parent_id'),
            'parent_title': default.get('parent_title'),
            'parent_icon': default.get('parent_icon'),
            'country_group': default.get('country_group'),
            'enabled': item.get('enabled', True) is True,
        })
    return {
        'sections': sections,
        'category_sections': category_sections,
        'show_categories': settings.get('homepage_show_categories', True) is True,
    }


@app.route('/api/homepage-settings')
def homepage_settings_api():
    return jsonify(get_homepage_config())


def get_tmdb_credentials():
    """Environment credentials take precedence; dashboard values are never returned to clients."""
    def clean(value):
        """Return only HTTP-header-safe TMDb credentials."""
        value = str(value or '').strip()
        if not value or any(ord(char) > 127 for char in value) or any(char in value for char in '\r\n\\/'):
            return None
        return value

    settings = load_settings()
    api_key = clean(os.environ.get('TMDB_KEY') or os.environ.get('TMDB_API_KEY') or settings.get('tmdb_api_key') or settings.get('api_key'))
    bearer = clean(os.environ.get('TMDB_BEARER') or settings.get('tmdb_bearer'))
    return api_key, bearer


def tmdb_configuration():
    api_key, bearer = get_tmdb_credentials()
    environment_api_key = os.environ.get('TMDB_KEY') or os.environ.get('TMDB_API_KEY')
    environment_bearer = os.environ.get('TMDB_BEARER')
    if (environment_api_key or environment_bearer) and (api_key or bearer):
        source = 'environment'
    elif api_key or bearer:
        source = 'dashboard'
    else:
        source = None
    return {'configured': bool(api_key or bearer), 'source': source}

# === المسارات ===
DB_PATH = str(get_database_path())
try:
    recover_unfinished_restore(DB_PATH)
except sqlite3.DatabaseError as restore_error:
    logger = logging.getLogger(__name__) if 'logging' in globals() else None
    raise RuntimeError(f"CRITICAL: unfinished database restore recovery failed: {restore_error}") from restore_error
MEDIA_FOLDER = str(APP_HOME / 'media')
POSTERS_FOLDER = str(APP_HOME / 'posters')
CATEGORIES_FILE = str(APP_HOME / 'data' / 'categories.json')
CONTENT_TYPES_FILE = str(APP_HOME / 'data' / 'content_types.json')

(APP_HOME / 'data').mkdir(parents=True, exist_ok=True)
os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
os.makedirs(MEDIA_FOLDER, exist_ok=True)
os.makedirs(POSTERS_FOLDER, exist_ok=True)

# === تهيئة ملفات البيانات ===
def init_data_files():
    """تهيئة ملفات البيانات الأساسية إذا لم تكن موجودة"""
    # ملف التصنيفات
    if not os.path.exists(CATEGORIES_FILE):
        default_categories = [
            {"id": 1, "name": "أفلام", "parent_id": None},
            {"id": 2, "name": "مسلسلات", "parent_id": None},
            {"id": 3, "name": "أنمي", "parent_id": None},
            {"id": 4, "name": "كتب", "parent_id": None},
            {"id": 5, "name": "بودكاست", "parent_id": None},
            {"id": 6, "name": "أفلام عربية", "parent_id": 1},
            {"id": 7, "name": "أفلام أجنبية", "parent_id": 1},
            {"id": 8, "name": "مسلسلات عربية", "parent_id": 2},
            {"id": 9, "name": "مسلسلات أجنبية", "parent_id": 2},
            {"id": 10, "name": "أنمي عربي", "parent_id": 3},
            {"id": 11, "name": "أنمي ياباني", "parent_id": 3}
        ]
        (APP_HOME / 'data').mkdir(parents=True, exist_ok=True)
        with open(CATEGORIES_FILE, 'w', encoding='utf-8') as f:
            json.dump(default_categories, f, ensure_ascii=False, indent=2)

    # ملف أنواع المحتوى
    if not os.path.exists(CONTENT_TYPES_FILE):
        default_content_types = [
            {"id": 1, "name": "فيلم"},
            {"id": 2, "name": "مسلسل"},
            {"id": 3, "name": "أنمي"},
            {"id": 4, "name": "كتاب"},
            {"id": 5, "name": "بودكاست"},
            {"id": 6, "name": "موسيقى"}
        ]
        with open(CONTENT_TYPES_FILE, 'w', encoding='utf-8') as f:
            json.dump(default_content_types, f, ensure_ascii=False, indent=2)

init_data_files()


def _ensure_builtin_media_sections():
    """Add Quran audio and cartoon-series definitions without replacing user taxonomy."""
    try:
        with open(CATEGORIES_FILE, 'r', encoding='utf-8') as source:
            categories = json.load(source)
        if not isinstance(categories, list):
            categories = []
        changed = False
        used_ids = [int(item['id']) for item in categories
                    if isinstance(item, dict) and str(item.get('id', '')).isdigit()]
        next_id = max(used_ids, default=0) + 1
        names = {str(item.get('name') or '').strip().casefold() for item in categories if isinstance(item, dict)}
        if not names.intersection({'القرآن الكريم', 'قرآن كريم', 'القران الكريم'}):
            categories.append({'id': next_id, 'name': 'القرآن الكريم', 'parent_id': None, 'icon': 'fa-book-open'})
            next_id += 1
            changed = True
        cartoon_section = next((item for item in categories if isinstance(item, dict)
                                and str(item.get('name') or '').strip().casefold() in {'مسلسلات كرتون', 'مسلسلات الكرتون'}), None)
        if cartoon_section:
            if cartoon_section.get('name') != 'مسلسلات الكرتون' or cartoon_section.get('parent_id') not in (None, '', 0, '0'):
                cartoon_section['name'] = 'مسلسلات الكرتون'
                cartoon_section['parent_id'] = None
                changed = True
        else:
            categories.append({
                'id': next_id, 'name': 'مسلسلات الكرتون', 'parent_id': None, 'icon': 'fa-child'
            })
            changed = True
        if changed:
            temporary = CATEGORIES_FILE + '.tmp'
            with open(temporary, 'w', encoding='utf-8') as target:
                json.dump(categories, target, ensure_ascii=False, indent=2)
            os.replace(temporary, CATEGORIES_FILE)
    except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        logger.warning('تعذر إضافة أقسام الوسائط المدمجة: %s', exc)

    try:
        with open(CONTENT_TYPES_FILE, 'r', encoding='utf-8') as source:
            content_types = json.load(source)
        if isinstance(content_types, list):
            existing = {str(item.get('name') or '').strip().casefold() for item in content_types if isinstance(item, dict)}
            changed = False
            used_ids = [int(item['id']) for item in content_types
                        if isinstance(item, dict) and str(item.get('id', '')).isdigit()]
            next_id = max(used_ids, default=0) + 1
            for label in ('القرآن الكريم', 'مسلسلات الكرتون'):
                aliases = {'القرآن الكريم', 'قرآن كريم', 'القران الكريم'} if label == 'القرآن الكريم' else {label.casefold()}
                if not aliases.intersection(existing):
                    content_types.append({'id': next_id, 'name': label})
                    next_id += 1
                    changed = True
            if changed:
                temporary = CONTENT_TYPES_FILE + '.tmp'
                with open(temporary, 'w', encoding='utf-8') as target:
                    json.dump(content_types, target, ensure_ascii=False, indent=2)
                os.replace(temporary, CONTENT_TYPES_FILE)
    except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        logger.warning('تعذر إضافة نوع القرآن الكريم: %s', exc)


_ensure_builtin_media_sections()

# === قاعدة البيانات ===
@contextmanager
def get_db_connection():
    """Open a SQLite connection and always close it when the caller exits."""
    conn = sqlite3.connect(DB_PATH, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA busy_timeout=30000')
        conn.execute('PRAGMA journal_mode=WAL')
        yield conn
    finally:
        conn.close()

def init_database():
    """تهيئة قاعدة البيانات مع جميع الجداول المطلوبة"""
    with get_db_connection() as conn:
        # جدول المحتوى الرئيسي
        conn.execute('''
            CREATE TABLE IF NOT EXISTS content_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                type TEXT NOT NULL,
                year INTEGER,
                description TEXT,
                subcategory_id INTEGER,
                poster TEXT,
                uploaded_at TEXT,
                video_path TEXT,
                audio_path TEXT,
                file_path TEXT,
                country TEXT,
                duration TEXT,
                views INTEGER DEFAULT 0,
                likes INTEGER DEFAULT 0,
                ratings_count INTEGER DEFAULT 0,
                ratings_sum REAL DEFAULT 0.0,
                comments_json TEXT DEFAULT '[]',
                added_at TEXT,
                file_size INTEGER,
                mime_type TEXT
            );
        ''')

        # جدول المهام
        conn.execute('''
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT,
                status TEXT,
                details TEXT,
                created_at TEXT
            );
        ''')

        # ترقيات الحقول
        for stmt in [
            "ALTER TABLE content_items ADD COLUMN country TEXT",
            "ALTER TABLE content_items ADD COLUMN views INTEGER DEFAULT 0",
            "ALTER TABLE content_items ADD COLUMN added_at TEXT",
            "ALTER TABLE content_items ADD COLUMN audio_path TEXT",
            "ALTER TABLE content_items ADD COLUMN file_path TEXT",
            "ALTER TABLE content_items ADD COLUMN duration TEXT",
            "ALTER TABLE content_items ADD COLUMN file_size INTEGER",
            "ALTER TABLE content_items ADD COLUMN mime_type TEXT",
            "ALTER TABLE content_items ADD COLUMN likes INTEGER DEFAULT 0",
            "ALTER TABLE content_items ADD COLUMN ratings_count INTEGER DEFAULT 0",
            "ALTER TABLE content_items ADD COLUMN ratings_sum REAL DEFAULT 0.0",
            "ALTER TABLE content_items ADD COLUMN comments_json TEXT DEFAULT '[]'"
        ]:
            try:
                conn.execute(stmt)
            except:
                pass
        conn.execute('''
            CREATE TABLE IF NOT EXISTS content_likes (
                content_id INTEGER NOT NULL,
                visitor_hash TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (content_id, visitor_hash)
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS content_ratings (
                content_id INTEGER NOT NULL,
                visitor_hash TEXT NOT NULL,
                rating INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 10),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (content_id, visitor_hash)
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS content_comments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                content_id INTEGER NOT NULL,
                visitor_hash TEXT NOT NULL,
                display_name TEXT NOT NULL,
                body TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        ''')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_content_comments_content ON content_comments(content_id, id)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_content_comments_visitor_time ON content_comments(visitor_hash, created_at)')
        conn.commit()

init_database()

@app.template_global()
def current_content_revision():
    """Revision token embedded in pages to detect newly indexed content."""
    try:
        with get_db_connection() as conn:
            row = conn.execute('SELECT COUNT(*) AS total, COALESCE(MAX(id),0) AS latest_id FROM content_items').fetchone()
        return f"{int(row['latest_id'] or 0)}:{int(row['total'] or 0)}"
    except Exception:
        logger.exception('Could not read content revision')
        return '0:0'

# === فهرسة المكتبات المحلية (لا نسخ ولا رفع للملفات) ===
init_library_schema(DB_PATH)
_startup_settings = load_settings()
try:
    with open(CATEGORIES_FILE, 'r', encoding='utf-8') as _categories_file:
        _startup_categories = json.load(_categories_file)
except (OSError, json.JSONDecodeError):
    _startup_categories = []
import_legacy_libraries(DB_PATH, _startup_settings, _startup_categories)


def associate_legacy_content_with_libraries():
    """ربط سجلات النسخ السابقة بمكتباتها حتى تبقى قابلة للتشغيل بعد الترقية."""
    project_media_root = os.path.realpath(MEDIA_FOLDER)
    with get_db_connection() as conn:
        libraries = conn.execute("SELECT id, root FROM libraries WHERE enabled = 1").fetchall()
        rows = conn.execute(
            "SELECT id, file_abs_path, video_path, audio_path, file_path FROM content_items WHERE library_id IS NULL"
        ).fetchall()
        for row in rows:
            candidates = [row['file_abs_path']] if row['file_abs_path'] else []
            for field in ('video_path', 'audio_path', 'file_path'):
                value = row[field]
                if not value:
                    continue
                if os.path.isabs(value) or re.match(r'^[A-Za-z]:[\\/]', value) or value.startswith('\\\\'):
                    candidates.append(value)
                else:
                    local_path = os.path.realpath(os.path.join(project_media_root, value))
                    if is_within_root(local_path, project_media_root) and os.path.isfile(local_path):
                        candidates.append(local_path)
            matched = []
            for candidate in dict.fromkeys(candidates):
                matched = [lib for lib in libraries if is_within_root(candidate, lib['root'])]
                if matched:
                    selected = max(matched, key=lambda lib: len(lib['root']))
                    conn.execute("UPDATE content_items SET library_id=?, file_abs_path=? WHERE id=?",
                                 (selected['id'], candidate, row['id']))
                    break
            else:
                project_candidates = [candidate for candidate in candidates
                                      if is_within_root(candidate, project_media_root)]
                if project_candidates:
                    conn.execute("UPDATE content_items SET file_abs_path=? WHERE id=?",
                                 (project_candidates[0], row['id']))
        conn.commit()


associate_legacy_content_with_libraries()


def associate_legacy_project_media():
    """ضمّ ملفات النسخ القديمة الواقعة تحت مجلد media الخاص بالمشروع."""
    root = os.path.realpath(MEDIA_FOLDER)
    if not os.path.isdir(root):
        return
    with get_db_connection() as conn:
        candidates = conn.execute(
            "SELECT id, file_abs_path FROM content_items WHERE file_abs_path IS NOT NULL AND library_id IS NULL"
        ).fetchall()
        candidates = [row for row in candidates if is_within_root(row['file_abs_path'], root)]
        if not candidates:
            return
        library = conn.execute("SELECT id FROM libraries WHERE root=?", (root,)).fetchone()
        if library:
            library_id = library['id']
        else:
            cursor = conn.execute(
                "INSERT INTO libraries(name,root,media_type,created_at) VALUES(?,?,?,?)",
                ('مجلد الوسائط المحلي', root, 'كل الوسائط', datetime.now().isoformat(timespec='seconds')),
            )
            library_id = cursor.lastrowid
        conn.executemany("UPDATE content_items SET library_id=? WHERE id=?",
                         ((library_id, row['id']) for row in candidates))
        conn.commit()


associate_legacy_project_media()
# Old rows can receive library_id only after the compatibility association above.
# Re-running this idempotent migration fills their missing audio collection fields.
init_library_schema(DB_PATH)

with get_db_connection() as _conn:
    _conn.execute("""UPDATE libraries SET item_count=(
        SELECT COUNT(*) FROM content_items WHERE content_items.library_id=libraries.id
    )""")
    _conn.commit()

SCAN_JOBS: Dict[int, Dict[str, Any]] = {}
SCAN_JOBS_LOCK = threading.Lock()
AUTO_SYNC_INTERVAL_SECONDS = 60
AUTO_SYNC_STOP = threading.Event()
AUTO_SYNC_THREAD = None
AUTO_SYNC_START_LOCK = threading.Lock()
DATABASE_BACKUP_DEFAULTS = {
    'database_backup_enabled': True,
    'database_backup_interval_hours': 24,
    'database_backup_keep_count': 30,
    'database_backup_on_new_content': True,
}


def _database_backup_settings():
    settings = load_settings()
    enabled = settings.get('database_backup_enabled', True) is True
    on_new_content = settings.get('database_backup_on_new_content', True) is True
    interval = settings.get('database_backup_interval_hours', 24)
    keep = settings.get('database_backup_keep_count', 30)
    if isinstance(interval, bool) or not isinstance(interval, int) or not 1 <= interval <= 720:
        interval = 24
    if isinstance(keep, bool) or not isinstance(keep, int) or not 1 <= keep <= 1000:
        keep = 30
    return {'enabled': enabled, 'on_new_content': on_new_content,
            'interval_hours': interval, 'keep_count': keep}


def _perform_managed_database_backup(reason):
    with DB_RESTORE_CONDITION:
        if DB_RESTORE_IN_PROGRESS:
            raise RuntimeError('تجري استعادة قاعدة البيانات؛ أُجّل النسخ الاحتياطي.')
    options = _database_backup_settings()
    path = create_database_backup(DB_PATH, reason=reason, keep=options['keep_count'])
    with DB_BACKUP_STATUS_LOCK:
        DB_BACKUP_STATUS.update({
            'status': 'success', 'last_path': os.path.basename(path),
            'last_error': None, 'last_reason': reason,
            'last_at': yemen_now().isoformat(timespec='seconds'),
        })
    return path


def _backup_after_content_scan(result):
    if not isinstance(result, dict) or int(result.get('added') or 0) <= 0:
        return None
    options = _database_backup_settings()
    if not options['on_new_content']:
        return {'backup_status': 'disabled'}
    try:
        path = _perform_managed_database_backup('new-content')
        return {'backup_status': 'success', 'backup_file': os.path.basename(path)}
    except Exception as exc:
        logger.exception('أُضيف محتوى جديد لكن تعذر إنشاء النسخة الاحتياطية التلقائية')
        with DB_BACKUP_STATUS_LOCK:
            DB_BACKUP_STATUS.update({'status': 'failed', 'last_error': str(exc),
                                     'last_reason': 'new-content'})
        return {'backup_status': 'failed', 'backup_error': str(exc)}


def _maybe_run_scheduled_database_backup():
    global DB_SCHEDULED_BACKUP_LAST_ATTEMPT
    options = _database_backup_settings()
    if not options['enabled']:
        return
    with DB_RESTORE_CONDITION:
        if DB_RESTORE_IN_PROGRESS:
            return
    backup_dir = str(get_backup_directory(DB_PATH))
    scheduled = glob.glob(os.path.join(backup_dir, 'library-auto-scheduled-*.sqlite3'))
    latest_mtime = max((os.path.getmtime(path) for path in scheduled), default=0)
    now = time.time()
    if latest_mtime and now - latest_mtime < options['interval_hours'] * 3600:
        return
    with DB_BACKUP_STATUS_LOCK:
        if now - DB_SCHEDULED_BACKUP_LAST_ATTEMPT < 300:
            return
        DB_SCHEDULED_BACKUP_LAST_ATTEMPT = now
    try:
        _perform_managed_database_backup('scheduled')
    except Exception as exc:
        logger.exception('تعذر إنشاء النسخة الاحتياطية المجدولة')
        with DB_BACKUP_STATUS_LOCK:
            DB_BACKUP_STATUS.update({'status': 'failed', 'last_error': str(exc),
                                     'last_reason': 'scheduled'})


def _run_periodic_library_scan(library_id: int) -> None:
    """Run one non-overlapping periodic scan in the scheduler thread."""
    with DB_RESTORE_CONDITION:
        if DB_RESTORE_IN_PROGRESS:
            return
        with get_db_connection() as conn:
            library = conn.execute('SELECT id, root, enabled FROM libraries WHERE id=?', (library_id,)).fetchone()
        if not library or not library['enabled'] or not os.path.isdir(library['root']):
            return
        with SCAN_JOBS_LOCK:
            current = SCAN_JOBS.get(library_id)
            if current and current.get('status') == 'running':
                return
            job_id = uuid.uuid4().hex
            SCAN_JOBS[library_id] = {
                'job_id': job_id, 'status': 'running', 'phase': 'starting',
                'found': 0, 'processed': 0, 'origin': 'automatic',
            }

    def update(progress):
        with SCAN_JOBS_LOCK:
            if SCAN_JOBS.get(library_id, {}).get('job_id') == job_id:
                SCAN_JOBS[library_id] = {'job_id': job_id, 'origin': 'automatic', **progress}

    api_key, bearer = get_tmdb_credentials()
    try:
        result = scan_library(DB_PATH, library_id, progress=update, tmdb_api_key=api_key,
                              tmdb_bearer=bearer, posters_dir=POSTERS_FOLDER, refresh_tmdb=False,
                              auto_sync=True)
        backup_state = _backup_after_content_scan(result)
        if backup_state:
            update({**result, **backup_state})
    except Exception as exc:
        logger.exception('فشل الفحص التلقائي للمكتبة %s', library_id)
        update({'status': 'failed', 'phase': 'error', 'error': str(exc)})


def _auto_sync_loop() -> None:
    next_run = time.monotonic() + AUTO_SYNC_INTERVAL_SECONDS
    while True:
        if AUTO_SYNC_STOP.wait(max(0, next_run - time.monotonic())):
            return
        try:
            with DB_RESTORE_CONDITION:
                if DB_RESTORE_IN_PROGRESS:
                    continue
            if load_settings().get('auto_sync_enabled', True) is True:
                with get_db_connection() as conn:
                    libraries = conn.execute('SELECT id FROM libraries WHERE enabled=1 ORDER BY id').fetchall()
                for library in libraries:
                    if AUTO_SYNC_STOP.is_set() or load_settings().get('auto_sync_enabled', True) is not True:
                        break
                    _run_periodic_library_scan(int(library['id']))
        except Exception:
            logger.exception('تعذر تنفيذ دورة المزامنة التلقائية')
        try:
            _maybe_run_scheduled_database_backup()
        except Exception:
            logger.exception('تعذر التحقق من موعد النسخة الاحتياطية المجدولة')
        now = time.monotonic()
        next_run += AUTO_SYNC_INTERVAL_SECONDS
        if next_run <= now:
            missed_cycles = int((now - next_run) // AUTO_SYNC_INTERVAL_SECONDS) + 1
            next_run += missed_cycles * AUTO_SYNC_INTERVAL_SECONDS


def start_auto_sync_scheduler() -> None:
    """Start at most one in-process scheduler, never while restore is active."""
    global AUTO_SYNC_THREAD
    with DB_RESTORE_CONDITION:
        if DB_RESTORE_IN_PROGRESS:
            return
    AUTO_SYNC_STOP.clear()
    with AUTO_SYNC_START_LOCK:
        if AUTO_SYNC_THREAD and AUTO_SYNC_THREAD.is_alive():
            return
        AUTO_SYNC_THREAD = threading.Thread(target=_auto_sync_loop, name='library-auto-sync', daemon=True)
        AUTO_SYNC_THREAD.start()


def stop_auto_sync_scheduler(timeout: float = 45.0) -> bool:
    """Request a clean stop and wait for the current scan/backup cycle to finish."""
    global AUTO_SYNC_THREAD
    AUTO_SYNC_STOP.set()
    with AUTO_SYNC_START_LOCK:
        thread = AUTO_SYNC_THREAD
    if thread and thread is not threading.current_thread() and thread.is_alive():
        thread.join(timeout=max(0.0, timeout))
    stopped = not (thread and thread.is_alive())
    if stopped:
        with AUTO_SYNC_START_LOCK:
            if AUTO_SYNC_THREAD is thread:
                AUTO_SYNC_THREAD = None
    return stopped


def _cleanup_restore_and_resume_auto_sync() -> None:
    """One idempotent restore cleanup path; never start auto-sync while restore is active."""
    global DB_RESTORE_IN_PROGRESS, DB_RESTORE_CLEANUP_DONE, DB_RESTORE_AUTO_SYNC_ENABLED
    with DB_RESTORE_CONDITION:
        if DB_RESTORE_CLEANUP_DONE:
            return
        DB_RESTORE_CLEANUP_DONE = True
        DB_RESTORE_IN_PROGRESS = False
        DB_RESTORE_CONDITION.notify_all()
        should_resume = DB_RESTORE_AUTO_SYNC_ENABLED is True
    if should_resume:
        start_auto_sync_scheduler()


# === دوال مساعدة ===
def load_data(filepath):
    """تحميل بيانات من ملف JSON"""
    if not os.path.exists(filepath):
        return []
    try:
        with open(filepath, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception as e:
        logger.error(f"Error loading data from {filepath}: {str(e)}")
        return []

def save_data(filepath, data):
    """حفظ بيانات إلى ملف JSON"""
    os.makedirs(os.path.dirname(filepath), exist_ok=True)
    with open(filepath, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def _safe_legacy_asset(value, folder, route):
    """Return a safe URL for an existing local asset, never its disk path."""
    raw = str(value or '').strip()
    if not raw:
        return None
    windows_absolute = bool(re.match(r'^[A-Za-z]:[\\/]', raw)) or raw.startswith('\\\\')
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return None
    if parsed.scheme and not windows_absolute:
        return raw if parsed.scheme.lower() in {'http', 'https'} and parsed.netloc else None
    if route == '/posters/' and raw.startswith('/static/'):
        static_url = urlsplit(raw)
        decoded_path = unquote(static_url.path).replace('\\', '/')
        if not decoded_path.startswith('/static/') or '\x00' in decoded_path:
            return None
        parts = [part for part in decoded_path[len('/static/'):].split('/') if part]
        if not parts or any(part in {'.', '..'} for part in parts):
            return None
        safe_path = '/static/' + quote('/'.join(parts), safe='/')
        if static_url.query:
            safe_path += '?' + static_url.query
        if static_url.fragment:
            safe_path += '#' + static_url.fragment
        return safe_path
    root = os.path.realpath(folder)
    if raw.startswith(route):
        raw = raw[len(route):]
    elif raw.startswith('/') and not os.path.isabs(raw):
        return None
    normalized = raw.replace('\\', '/')
    folder_name = os.path.basename(os.path.normpath(folder)).lower()
    if normalized.lower().startswith(folder_name + '/'):
        normalized = normalized[len(folder_name) + 1:]
    if os.path.isabs(raw):
        candidate = os.path.realpath(raw)
    else:
        candidate = os.path.realpath(os.path.join(root, normalized))
    if not is_within_root(candidate, root) or not os.path.isfile(candidate):
        return None
    relative = os.path.relpath(candidate, root).replace(os.sep, '/')
    return route + quote(relative, safe='/')


def _catalog_filter_terms(column_prefix='content_items'):
    """Build validated, parameterized filters shared by the catalog APIs."""
    prefix = f'{column_prefix}.' if column_prefix else ''
    clauses = []
    params = []

    content_type = str(request.args.get('type') or '').strip()
    if content_type:
        if len(content_type) > 80:
            return [], [], 'قيمة النوع طويلة أكثر من اللازم.'
        clauses.append(f'{prefix}type = ?')
        params.append(content_type)

    age_rating = str(request.args.get('age_rating') or '').strip()
    if age_rating:
        if len(age_rating) > 32:
            return [], [], 'قيمة الفئة العمرية غير صالحة.'
        clauses.append(f'{prefix}age_rating = ?')
        params.append(age_rating)

    genre = str(request.args.get('genre') or '').strip()
    if genre:
        if len(genre) > 80:
            return [], [], 'قيمة التصنيف طويلة أكثر من اللازم.'
        escaped_genre = genre.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        clauses.append(f"COALESCE({prefix}genres_json, '') LIKE ? ESCAPE '\\'")
        params.append(f'%"{escaped_genre}"%')

    search_query = str(request.args.get('q') or '').strip()
    if search_query:
        if len(search_query) > 200:
            return [], [], 'نص البحث طويل أكثر من اللازم.'
        escaped_query = search_query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        pattern = f'%{escaped_query}%'
        search_columns = ('title', 'series_title', 'episode_title', 'original_title', 'cast_json', 'crew_json')
        search_expression = " || ' ' || ".join(f"COALESCE({prefix}{column}, '')" for column in search_columns)
        clauses.append(f"({search_expression}) LIKE ? ESCAPE '\\'")
        params.append(pattern)

    def parse_integer(name, maximum):
        raw = str(request.args.get(name) or '').strip()
        if not raw:
            return None, None
        if not re.fullmatch(r'\d{1,4}', raw):
            return None, f'قيمة {name} يجب أن تكون عددًا صحيحًا.'
        value = int(raw)
        if value > maximum:
            return None, f'قيمة {name} خارج النطاق المسموح.'
        return value, None

    year_from, error = parse_integer('year_from', 9999)
    if error:
        return [], [], error
    year_to, error = parse_integer('year_to', 9999)
    if error:
        return [], [], error
    if year_from is not None and year_to is not None and year_from > year_to:
        return [], [], 'سنة البداية يجب ألا تتجاوز سنة النهاية.'
    year_expression = f"CAST(NULLIF(TRIM(CAST({prefix}year AS TEXT)), '') AS INTEGER)"
    if year_from is not None:
        clauses.append(f'{year_expression} >= ?')
        params.append(year_from)
    if year_to is not None:
        clauses.append(f'{year_expression} <= ?')
        params.append(year_to)

    def parse_rating(name):
        raw = str(request.args.get(name) or '').strip()
        if not raw:
            return None, None
        if not re.fullmatch(r'(?:\d+(?:\.\d*)?|\.\d+)', raw):
            return None, f'قيمة {name} يجب أن تكون رقمًا بين 0 و10.'
        value = float(raw)
        if not math.isfinite(value) or not 0 <= value <= 10:
            return None, f'قيمة {name} يجب أن تكون رقمًا بين 0 و10.'
        return value, None

    min_rating, error = parse_rating('min_rating')
    if error:
        return [], [], error
    max_rating, error = parse_rating('max_rating')
    if error:
        return [], [], error
    if min_rating is not None and max_rating is not None and min_rating > max_rating:
        return [], [], 'الحد الأدنى للتقييم يجب ألا يتجاوز الحد الأعلى.'
    rating_expression = (
        f'COALESCE({prefix}tmdb_rating, '
        f'CAST({prefix}ratings_sum AS REAL) / NULLIF({prefix}ratings_count, 0))'
    )
    if min_rating is not None:
        clauses.append(f'{rating_expression} >= ?')
        params.append(min_rating)
    if max_rating is not None:
        clauses.append(f'{rating_expression} <= ?')
        params.append(max_rating)

    return clauses, params, None


def _json_list(value):
    try:
        parsed = json.loads(value or '[]')
        return parsed if isinstance(parsed, list) else []
    except (TypeError, ValueError, json.JSONDecodeError):
        return []


def db_row_to_item(r: sqlite3.Row):
    """تحويل صف قاعدة البيانات إلى قاموس"""
    if not r:
        return None

    source_path = r['file_abs_path'] if 'file_abs_path' in r.keys() else None
    library_id = r['library_id'] if 'library_id' in r.keys() else None
    series_key = r['series_key'] if 'series_key' in r.keys() else None
    series_title = r['series_title'] if 'series_title' in r.keys() else None
    episode_title = r['episode_title'] if 'episode_title' in r.keys() else None
    extension = os.path.splitext(source_path or '')[1].lower()
    media_url = None
    if source_path and library_id and extension in VIDEO_EXTENSIONS | AUDIO_EXTENSIONS | BOOK_EXTENSIONS | IMAGE_EXTENSIONS:
        media_url = f"/api/media/{r['id']}"
    elif source_path:
        media_url = _safe_legacy_asset(source_path, MEDIA_FOLDER, '/media/')

    video_ref = media_url if extension in VIDEO_EXTENSIONS else _safe_legacy_asset(r['video_path'], MEDIA_FOLDER, '/media/')
    audio_ref = media_url if extension in AUDIO_EXTENSIONS else _safe_legacy_asset(r['audio_path'], MEDIA_FOLDER, '/media/')
    file_ref = media_url if extension in BOOK_EXTENSIONS | IMAGE_EXTENSIONS else _safe_legacy_asset(r['file_path'], MEDIA_FOLDER, '/media/')

    source_name = os.path.basename(source_path or '')
    download_source = source_path or (r['video_path'] if 'video_path' in r.keys() else None) or (r['audio_path'] if 'audio_path' in r.keys() else None) or (r['file_path'] if 'file_path' in r.keys() else None)
    download_name = re.split(r'[\\/]', str(download_source or ''))[-1].strip()
    quality_match = re.search(r'(?i)(2160p|1440p|1080p|720p|576p|480p|4k|8k)', source_name)
    item = {
        'id': r['id'],
        'title': series_title or r['title'],
        'series_title': series_title,
        'series_key': series_key,
        'is_series': bool(series_key),
        'collection_key': r['collection_key'] if 'collection_key' in r.keys() else None,
        'collection_title': r['collection_title'] if 'collection_title' in r.keys() else None,
        'collection_path': r['collection_path'] if 'collection_path' in r.keys() else None,
        'is_audio': bool(audio_ref) or str(r['mime_type'] or '').startswith('audio/'),
        'season_number': r['season_number'] if 'season_number' in r.keys() else None,
        'episode_number': r['episode_number'] if 'episode_number' in r.keys() else None,
        'episode_title': episode_title or (r['title'] if series_key else None),
        'type': r['type'],
        'year': r['year'],
        'description': r['description'],
        'overview': r['description'],
        'subcategory_id': r['subcategory_id'],
        'poster': _safe_legacy_asset(r['poster'], POSTERS_FOLDER, '/posters/'),
        'backdrop': _safe_legacy_asset(r['backdrop'], POSTERS_FOLDER, '/posters/') if 'backdrop' in r.keys() else None,
        'uploaded_at': r['uploaded_at'],
        'video': video_ref,
        'audio': audio_ref,
        'file_path': file_ref,
        'download_name': download_name or None,
        'country': r['country'],
        'duration': r['duration'],
        'quality': quality_match.group(1).upper() if quality_match else None,
        'views': r['views'] or 0,
        'likes': r['likes'] or 0,
        'file_size': r['file_size'],
        'mime_type': r['mime_type'],
        'library_id': library_id,
        'tmdb_id': r['tmdb_id'] if 'tmdb_id' in r.keys() else None,
        'tmdb_media_type': r['tmdb_media_type'] if 'tmdb_media_type' in r.keys() else None,
        'tmdb_rating': r['tmdb_rating'] if 'tmdb_rating' in r.keys() else None,
        'tmdb_vote_count': r['tmdb_vote_count'] if 'tmdb_vote_count' in r.keys() else None,
        'age_rating': r['age_rating'] if 'age_rating' in r.keys() else None,
        'original_title': r['original_title'] if 'original_title' in r.keys() else None,
        'cast': _json_list(r['cast_json'] if 'cast_json' in r.keys() else None),
        'crew': _json_list(r['crew_json'] if 'crew_json' in r.keys() else None),
        'genres': _json_list(r['genres_json'] if 'genres_json' in r.keys() else None),
    }

    # حساب التقييم
    ratings_count = r['ratings_count'] or 0
    ratings_sum = r['ratings_sum'] or 0
    if ratings_count > 0:
        item['rating'] = round(ratings_sum / ratings_count, 1)
    else:
        item['rating'] = None

    return item

def clean_filename(filename):
    """تنظيف اسم الملف من الأحغير غير الآمنة"""
    return re.sub(r'[<>:"/\\|?*]', '_', filename)

def get_file_type(mime_type, filename):
    """تحديد نوع الملف بناءً على MIME type وامتداد الملف"""
    if mime_type:
        if mime_type.startswith('video/'):
            return 'فيديو'
        elif mime_type.startswith('audio/'):
            return 'صوت'
        elif mime_type.startswith('image/'):
            return 'صورة'
        elif mime_type in ['application/pdf', 'application/epub+zip']:
            return 'كتاب'

    # Fallback إلى الامتداد
    ext = os.path.splitext(filename)[1].lower()
    video_exts = ['.mp4', '.mkv', '.avi', '.mov', '.wmv', '.flv', '.webm']
    audio_exts = ['.mp3', '.wav', '.ogg', '.m4a', '.flac']
    book_exts = ['.pdf', '.epub', '.mobi']

    if ext in video_exts:
        return 'فيديو'
    elif ext in audio_exts:
        return 'صوت'
    elif ext in book_exts:
        return 'كتاب'
    else:
        return 'ملف'

# === دوال مساعدة للتصنيفات ===
def get_category_tree():
    """بناء شجرة التصنيفات بشكل منظم"""
    categories = normalized_category_records(load_data(CATEGORIES_FILE))
    if not categories:
        return {}, []

    # التصنيفات الرئيسية
    main_categories = [cat for cat in categories if cat.get('parent_id') is None]

    # بناء هيكل الشجرة
    category_tree = {}
    for cat in categories:
        parent_id = cat.get('parent_id')
        if parent_id is not None:
            if parent_id not in category_tree:
                category_tree[parent_id] = []
            category_tree[parent_id].append(cat)

    return category_tree, main_categories

def get_category_path(category_id, categories):
    """الحصول على المسار الكامل للتصنيف"""
    path = []
    current_id = category_id

    while current_id:
        current_cat = next((cat for cat in categories if cat['id'] == current_id), None)
        if not current_cat:
            break
        path.insert(0, current_cat)
        current_id = current_cat.get('parent_id')

    return path

# === المصادقة ===
def admin_required(f):
    from functools import wraps
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not session.get('logged_in'):
            if request.path.startswith('/api/'):
                return jsonify({'error': 'Unauthorized'}), 401
            return redirect('/login')
        return f(*args, **kwargs)
    return wrapper

# === إصلاح مشكلة التصنيفات ===
@app.route('/category/<int:category_id>')
def category_page(category_id):
    """صفحة التصنيف - الإصدار المصحح"""
    try:
        logger.info(f"تم زيارة صفحة التصنيف: {category_id}")

        # تحميل التصنيفات
        categories = normalized_category_records(load_data(CATEGORIES_FILE))
        if not categories:
            logger.warning("لا توجد تصنيفات متاحة")
            return render_template('404.html', message="لا توجد تصنيفات متاحة"), 404

        # تحقق من أن category_id صحيح
        if not isinstance(category_id, int) or category_id <= 0:
            logger.warning(f"معرف التصنيف غير صحيح: {category_id}")
            return render_template('404.html', message="معرف التصنيف غير صحيح"), 404

        # البحث عن التصنيف المطلوب
        target_category = None
        for cat in categories:
            if cat.get('id') == category_id:
                target_category = cat
                break

        if not target_category:
            logger.warning(f"التصنيف غير موجود: {category_id}")
            return render_template('404.html',
                                message=f"التصنيف رقم {category_id} غير موجود"), 404

        # تحديد إذا كان التصنيف رئيسي (لديه أبناء)
        is_main_category = target_category.get('parent_id') is None

        # بناء قائمة IDs للبحث فيها
        target_ids = []
        if is_main_category:
            # إذا كان تصنيف رئيسي، أضف جميع الأبناء
            target_ids.append(category_id)
            child_ids = [cat['id'] for cat in categories if cat.get('parent_id') == category_id]
            target_ids.extend(child_ids)
            logger.info(f"تصنيف رئيسي: {target_category['name']}، الأبناء: {child_ids}")
        else:
            # إذا كان تصنيف فرعي، أضفه فقط
            target_ids.append(category_id)
            logger.info(f"تصنيف فرعي: {target_category['name']}")

        per_page = 50
        page = max(1, request.args.get('page', 1, type=int) or 1)
        total_content = 0
        total_pages = 1
        # جلب المحتوى المنتمي لهذه التصنيفات
        initial_content = []
        if target_ids:
            placeholders = ','.join(['?'] * len(target_ids))
            group_expression = "CASE WHEN COALESCE(series_key, '') <> '' THEN 'series:' || series_key WHEN COALESCE(collection_key, '') <> '' THEN 'collection:' || collection_key WHEN (type='القرآن الكريم' OR lower(type) LIKE '%قرآن%' OR lower(type) LIKE '%قران%' OR lower(type) LIKE '%quran%') AND library_id IS NOT NULL THEN 'quran:' || library_id ELSE 'item:' || id END"
            count_query = f"""
                SELECT COUNT(*) FROM (
                    SELECT {group_expression} AS item_group
                    FROM content_items
                    WHERE subcategory_id IN ({placeholders})
                    GROUP BY item_group
                )
            """
            query = f"""
                SELECT * FROM (
                    SELECT ci.*, l.name AS library_name,
                           COUNT(*) OVER (
                               PARTITION BY CASE WHEN COALESCE(ci.series_key, '') <> ''
                                                 THEN 'series:' || ci.series_key
                                                 WHEN COALESCE(ci.collection_key, '') <> '' THEN 'collection:' || ci.collection_key
                                                 WHEN (ci.type='القرآن الكريم' OR lower(ci.type) LIKE '%قرآن%' OR lower(ci.type) LIKE '%قران%' OR lower(ci.type) LIKE '%quran%') AND ci.library_id IS NOT NULL THEN 'quran:' || ci.library_id
                                                 ELSE 'item:' || ci.id END
                           ) AS grouped_count,
                           ROW_NUMBER() OVER (
                               PARTITION BY CASE WHEN COALESCE(ci.series_key, '') <> ''
                                                 THEN 'series:' || ci.series_key
                                                 WHEN COALESCE(ci.collection_key, '') <> '' THEN 'collection:' || ci.collection_key
                                                 WHEN (ci.type='القرآن الكريم' OR lower(ci.type) LIKE '%قرآن%' OR lower(ci.type) LIKE '%قران%' OR lower(ci.type) LIKE '%quran%') AND ci.library_id IS NOT NULL THEN 'quran:' || ci.library_id
                                                 ELSE 'item:' || ci.id END
                               ORDER BY CASE WHEN COALESCE(ci.series_key, '') <> '' THEN COALESCE(ci.season_number, 999) ELSE 0 END ASC,
                                        CASE WHEN COALESCE(ci.series_key, '') <> '' THEN COALESCE(ci.episode_number, 99999) ELSE 0 END ASC,
                                        CASE WHEN (ci.type='القرآن الكريم' OR lower(ci.type) LIKE '%قرآن%' OR lower(ci.type) LIKE '%قران%' OR lower(ci.type) LIKE '%quran%') THEN COALESCE(ci.title, '') ELSE '' END COLLATE NOCASE ASC,
                                        ci.id ASC
                           ) AS group_row
                    FROM content_items ci
                    LEFT JOIN libraries l ON l.id=ci.library_id
                    WHERE ci.subcategory_id IN ({placeholders})
                ) WHERE group_row=1
                ORDER BY COALESCE(added_at, uploaded_at) DESC, id DESC
                LIMIT ? OFFSET ?
            """

            with get_db_connection() as conn:
                total_content = int(conn.execute(count_query, target_ids).fetchone()[0] or 0)
                total_pages = max(1, (total_content + per_page - 1) // per_page)
                page = min(page, total_pages)
                rows = conn.execute(query, [*target_ids, per_page, (page - 1) * per_page]).fetchall()
                initial_content = []
                for row in rows:
                    item = db_row_to_item(row)
                    item['grouped_count'] = int(row['grouped_count'] or 0)
                    if item.get('collection_key') or (item.get('type') == 'القرآن الكريم' and item.get('library_id')):
                        item['title'] = item.get('collection_title') or row['library_name'] or item.get('title') or 'ألبوم صوتي'
                        item['is_folder'] = True
                        item['folder_type'] = 'audio_album'
                    initial_content.append(item)

        # === الكود المضاف: معالجة البوستر وتحديد genre_class ===
        for item in initial_content:
            if not item.get('poster'):
                item['poster'] = '/static/img/logo.png'

            # تحديد genre_class للاستخدام في CSS
            desc = (item.get('description') or '').lower()
            type_ = (item.get('type') or '').lower()

            if 'أنمي' in type_ or 'anime' in type_:
                item['genre_class'] = 'anime'
            elif 'أكشن' in desc or 'action' in desc:
                item['genre_class'] = 'action'
            elif 'دراما' in desc or 'drama' in desc:
                item['genre_class'] = 'drama'
            elif 'رومانسي' in desc or 'romance' in desc:
                item['genre_class'] = 'romance'
            elif 'كوميدي' in desc or 'comedy' in desc:
                item['genre_class'] = 'comedy'
            elif 'تشويق' in desc or 'thriller' in desc or 'رعب' in desc or 'horror' in desc:
                item['genre_class'] = 'thriller'
            else:
                item['genre_class'] = 'default'
        # === نهاية الكود المضاف ===

        logger.info(f"تم جلب {len(initial_content)} عنصر للتصنيف {category_id}")

        # تحضير البيانات للقالب
        category_tree, main_categories = get_category_tree()
        parent_category = next(
            (cat for cat in categories if cat.get('id') == target_category.get('parent_id')),
            None
        )

        return render_template(
            'category.html',
            category_id=category_id,
            category_name=target_category.get('name', 'التصنيف'),
            parent_category_id=parent_category.get('id') if parent_category else None,
            parent_category_name=parent_category.get('name') if parent_category else None,
            category_icon=category_icon_value(target_category),
            categories=categories,
            main_categories=main_categories,
            sub_categories_by_parent=category_tree,
            initial_content=initial_content,
            page=page,
            per_page=per_page,
            total_content=total_content,
            total_pages=total_pages,
            page_numbers=range(max(1, page - 2), min(total_pages, page + 2) + 1),
            now=datetime.now()
        )

    except Exception as e:
        logger.error(f"خطأ في category_page: {str(e)}")
        return render_template('500.html'), 500

# === API: تصفح مجلدات المكتبة من القرص ===
@app.route('/api/category/<int:category_id>/disk-folders', methods=['GET'])
def category_disk_folders(category_id):
    """Browse real folders under libraries associated with this category."""
    categories = normalized_category_records(load_data(CATEGORIES_FILE))
    target = next((category for category in categories if int(category.get('id', 0)) == category_id), None)
    if not target:
        return jsonify({'error': 'التصنيف غير موجود.'}), 404

    target_ids = [category_id]
    if target.get('parent_id') is None:
        target_ids.extend(int(category['id']) for category in categories if category.get('parent_id') == category_id)
    placeholders = ','.join('?' for _ in target_ids)
    raw_library_id = request.args.get('library_id')
    if raw_library_id not in (None, '') and not str(raw_library_id).isdigit():
        return jsonify({'error': 'معرّف المكتبة غير صالح.'}), 400
    library_id = int(raw_library_id) if raw_library_id not in (None, '') else None
    open_album = request.args.get('open_album') == '1'
    raw_path = str(request.args.get('path') or '')
    if len(raw_path) > 2048 or '\x00' in raw_path:
        return jsonify({'error': 'مسار المجلد غير صالح.'}), 400
    normalized_path = raw_path.replace('\\', '/')
    path_parts = [part for part in normalized_path.split('/') if part]
    if normalized_path.startswith('/') or re.match(r'^[A-Za-z]:', normalized_path) or any(part in {'.', '..'} for part in path_parts):
        return jsonify({'error': 'لا يمكن تصفح مسار خارج المكتبة.'}), 400
    if path_parts and library_id is None:
        return jsonify({'error': 'حدد المكتبة قبل فتح مجلد فرعي.'}), 400
    relative_path = '/'.join(path_parts)

    try:
        with get_db_connection() as conn:
            libraries = conn.execute(
                f'''SELECT DISTINCT l.id, l.name, l.root
                    FROM libraries l
                    WHERE l.enabled=1 AND (
                        l.subcategory_id IN ({placeholders}) OR EXISTS (
                            SELECT 1 FROM content_items ci
                            WHERE ci.library_id=l.id AND ci.subcategory_id IN ({placeholders})
                        )
                    )
                    ORDER BY l.name COLLATE NOCASE, l.id''',
                [*target_ids, *target_ids],
            ).fetchall()
            if library_id is not None:
                libraries = [library for library in libraries if int(library['id']) == library_id]
                if not libraries:
                    return jsonify({'error': 'المكتبة غير مرتبطة بهذا التصنيف أو غير مفعّلة.'}), 404
            else:
                # Category root lists library roots only; it does not flatten all
                # libraries into an ambiguous mixture of their first-level folders.
                roots = []
                for library in libraries:
                    root = os.path.realpath(str(library['root'] or ''))
                    if root and os.path.isdir(root):
                        poster = None
                        preview_rows = conn.execute(
                            f'''SELECT poster,file_abs_path FROM content_items
                                WHERE library_id=? AND subcategory_id IN ({placeholders})
                                ORDER BY CASE WHEN COALESCE(poster,'')<>'' THEN 0 ELSE 1 END,id LIMIT 100''',
                            [int(library['id']), *target_ids],
                        ).fetchall()
                        for preview in preview_rows:
                            media_path = os.path.realpath(str(preview['file_abs_path'] or ''))
                            if media_path and is_within_root(media_path, root):
                                poster = _safe_legacy_asset(preview['poster'], POSTERS_FOLDER, '/posters/')
                                if poster:
                                    break
                        roots.append({
                            'name': str(library['name'] or os.path.basename(root)),
                            'path': '', 'library_id': int(library['id']),
                            'library_name': str(library['name'] or os.path.basename(root)),
                            'is_library': True, 'poster': poster,
                        })
                return jsonify({
                    'category_id': category_id, 'library_id': None, 'library_name': None,
                    'path': '', 'parent_path': '', 'folders': roots, 'items': [],
                })

            folders, folder_by_path, folder_poster_rank, grouped_items = [], {}, {}, {}
            selected_library = None
            for library in libraries:
                root = os.path.realpath(str(library['root'] or ''))
                if not root or not os.path.isdir(root):
                    continue
                current_dir = os.path.realpath(os.path.join(root, *path_parts)) if library_id is not None else root
                if not is_within_root(current_dir, root) or not os.path.isdir(current_dir):
                    return jsonify({'error': 'المجلد غير موجود ضمن مسار المكتبة.'}), 404
                selected_library = library if library_id is not None else selected_library

                try:
                    with os.scandir(current_dir) as entries:
                        for entry in entries:
                            if entry.name.startswith('.'):
                                continue
                            try:
                                if entry.is_dir(follow_symlinks=False):
                                    child_path = '/'.join(filter(None, [relative_path, entry.name]))
                                    folder = {
                                        'name': entry.name, 'path': child_path,
                                        'library_id': int(library['id']), 'library_name': library['name'],
                                    }
                                    folder_key = os.path.normcase(os.path.normpath(child_path)).replace(os.sep, '/')
                                    folders.append(folder)
                                    folder_by_path[folder_key] = folder
                            except OSError:
                                continue
                except OSError:
                    logger.warning('تعذر قراءة مجلد المكتبة: %s', current_dir)
                    continue

                rows = conn.execute(
                    f'''SELECT * FROM content_items
                        WHERE library_id=? AND subcategory_id IN ({placeholders})
                          AND file_abs_path IS NOT NULL''',
                    [int(library['id']), *target_ids],
                ).fetchall()
                for row in rows:
                    source_path = os.path.realpath(str(row['file_abs_path'] or ''))
                    if not source_path or not is_within_root(source_path, root):
                        continue
                    source_dir = os.path.dirname(source_path)
                    try:
                        relative_dir = os.path.relpath(source_dir, current_dir)
                    except ValueError:
                        continue
                    if relative_dir != '.' and relative_dir != os.pardir and not relative_dir.startswith(os.pardir + os.sep):
                        relative_parts = [part for part in relative_dir.split(os.sep) if part and part != '.']
                        if relative_parts:
                            child_path = '/'.join(filter(None, [relative_path, relative_parts[0]]))
                            folder_key = os.path.normcase(os.path.normpath(child_path)).replace(os.sep, '/')
                            folder = folder_by_path.get(folder_key)
                            poster = _safe_legacy_asset(row['poster'], POSTERS_FOLDER, '/posters/')
                            if folder and poster:
                                rank = (len(relative_parts), int(row['id']))
                                if folder_key not in folder_poster_rank or rank < folder_poster_rank[folder_key]:
                                    folder['poster'] = poster
                                    folder_poster_rank[folder_key] = rank
                    if os.path.normcase(source_dir) != os.path.normcase(current_dir):
                        continue
                    item = db_row_to_item(row)
                    if not item:
                        continue
                    item['library_name'] = library['name']
                    if item.get('is_series') and item.get('series_key'):
                        # Physical-folder mode mirrors this exact disk level: episodes
                        # are individual playable files here, while logical grouping
                        # remains in cards mode and the series details page.
                        item['title'] = item.get('episode_title') or item.get('title') or 'حلقة'
                        item['is_series'] = False
                    # Never synthesize a series or album folder in disk mode. The
                    # folders array above is sourced from actual directories only.
                    grouped_items[f"item:{item['id']}"] = {**item, '_rank': (0, 0, int(item['id']))}

            clean_items = []
            for item in grouped_items.values():
                item.pop('_rank', None)
                clean_items.append(item)
            clean_items.sort(key=lambda item: str(item.get('title') or '').casefold())
            folders.sort(key=lambda item: (str(item['library_name']).casefold(), str(item['name']).casefold()))
            return jsonify({
                'category_id': category_id, 'library_id': int(selected_library['id']) if selected_library else None,
                'library_name': selected_library['name'] if selected_library else None,
                'path': relative_path, 'parent_path': '/'.join(path_parts[:-1]),
                'folders': folders, 'items': clean_items,
            })
    except Exception as exc:
        logger.exception('تعذر تصفح مجلدات التصنيف %s: %s', category_id, exc)
        return jsonify({'error': 'تعذر قراءة مجلدات المكتبة من القرص.'}), 500


# === API: المحتوى ===
@app.route('/api/content', methods=['GET'])
def get_content():
    """جلب المحتوى مع إمكانية التصفية والترتيب"""
    try:
        subcategory_id = request.args.get('subcategory_id', type=int)
        category_id = request.args.get('category_id', type=int)
        country = request.args.get('country')
        country_group = str(request.args.get('country_group') or '').strip().lower()
        sort_by = request.args.get('sort_by', 'latest')
        limit = request.args.get('limit', 50, type=int)
        paginate = request.args.get('paginate', '0').lower() in {'1', 'true', 'yes'}
        page = max(1, request.args.get('page', 1, type=int) or 1)
        catalog_terms, catalog_params, filter_error = _catalog_filter_terms()
        if filter_error:
            return jsonify({'error': filter_error}), 400

        where_clause = " WHERE 1=1"
        params = []

        # التصفية حسب القسم الفرعي
        if subcategory_id is not None:
            where_clause += " AND content_items.subcategory_id = ?"
            params.append(subcategory_id)
        elif category_id is not None:
            # إذا تم تمرير category_id (تصنيف رئيسي)، جلب جميع الأبناء
            categories = load_data(CATEGORIES_FILE)
            child_ids = [cat['id'] for cat in categories if cat.get('parent_id') == category_id]
            target_ids = [category_id, *child_ids]
            placeholders = ','.join(['?'] * len(target_ids))
            where_clause += f" AND content_items.subcategory_id IN ({placeholders})"
            params.extend(target_ids)

        # التصفية حسب البلد
        if country:
            where_clause += " AND country = ?"
            params.append(country)
        country_groups = {
            'arabic': {
                'codes': ['AE', 'BH', 'DZ', 'DJ', 'EG', 'IQ', 'JO', 'KM', 'KW', 'LB', 'LY', 'MA', 'MR', 'OM', 'PS', 'QA', 'SA', 'SD', 'SO', 'SY', 'TN', 'YE'],
                'names': ['Egypt', 'Kuwait', 'Saudi Arabia', 'United Arab Emirates', 'Jordan', 'Lebanon', 'Syria', 'Syrian Arab Republic', 'Iraq', 'Qatar', 'Bahrain', 'Oman', 'Yemen', 'Palestine', 'Morocco', 'Tunisia', 'Algeria', 'Libya', 'Sudan', 'Mauritania', 'Somalia', 'Djibouti', 'Comoros', 'مصر', 'الكويت', 'السعودية', 'المملكة العربية السعودية', 'الإمارات', 'الإمارات العربية المتحدة', 'الأردن', 'لبنان', 'سوريا', 'سورية', 'العراق', 'قطر', 'البحرين', 'عمان', 'اليمن', 'فلسطين', 'المغرب', 'تونس', 'الجزائر', 'ليبيا', 'السودان', 'موريتانيا', 'الصومال', 'جيبوتي', 'جزر القمر'],
            },
            'india': {'codes': ['IN'], 'names': ['India', 'الهند', 'Bharat']},
            'asian': {
                'codes': ['AF', 'AM', 'AZ', 'BH', 'BD', 'BN', 'BT', 'KH', 'CN', 'CY', 'GE', 'HK', 'IN', 'ID', 'IR', 'IQ', 'IL', 'JP', 'JO', 'KZ', 'KW', 'KG', 'LA', 'LB', 'MO', 'MY', 'MV', 'MN', 'MM', 'NP', 'KP', 'OM', 'PK', 'PS', 'PH', 'QA', 'SA', 'SG', 'KR', 'LK', 'SY', 'TW', 'TJ', 'TH', 'TL', 'TR', 'TM', 'AE', 'UZ', 'VN', 'YE'],
                'names': ['Afghanistan', 'Armenia', 'Azerbaijan', 'Bahrain', 'Bangladesh', 'Bhutan', 'Brunei', 'Cambodia', 'China', 'Cyprus', 'Georgia', 'Hong Kong', 'India', 'Indonesia', 'Iran', 'Iraq', 'Israel', 'Japan', 'Jordan', 'Kazakhstan', 'Kuwait', 'Kyrgyzstan', 'Laos', 'Lebanon', 'Macao', 'Macau', 'Malaysia', 'Maldives', 'Mongolia', 'Myanmar', 'Nepal', 'North Korea', 'Oman', 'Pakistan', 'Palestine', 'Philippines', 'Qatar', 'Saudi Arabia', 'Singapore', 'South Korea', 'Sri Lanka', 'Syria', 'Taiwan', 'Tajikistan', 'Thailand', 'Timor-Leste', 'Turkey', 'Turkmenistan', 'United Arab Emirates', 'Uzbekistan', 'Vietnam', 'Yemen', 'أفغانستان', 'أرمينيا', 'أذربيجان', 'البحرين', 'بنغلاديش', 'الصين', 'قبرص', 'جورجيا', 'هونغ كونغ', 'الهند', 'إندونيسيا', 'إيران', 'العراق', 'إسرائيل', 'اليابان', 'الأردن', 'كازاخستان', 'الكويت', 'قيرغيزستان', 'لاوس', 'لبنان', 'ماكاو', 'ماليزيا', 'المالديف', 'منغوليا', 'ميانمار', 'نيبال', 'كوريا الشمالية', 'عمان', 'باكستان', 'فلسطين', 'الفلبين', 'قطر', 'السعودية', 'سنغافورة', 'كوريا الجنوبية', 'سريلانكا', 'سوريا', 'تايوان', 'طاجيكستان', 'تايلاند', 'تيمور الشرقية', 'تركيا', 'تركمانستان', 'الإمارات', 'أوزبكستان', 'فيتنام', 'اليمن'],
            },
        }
        group = country_groups.get(country_group)
        if group:
            country_parts = []
            # Country values are comma-separated TMDb production countries.
            # Use only the first/primary country so co-productions do not leak
            # into both the Arabic and foreign shelves merely because they
            # list an Arab partner country later in the string. Delimiters
            # avoid substring collisions (e.g. code IN inside India).
            primary_country = "TRIM(SUBSTR(COALESCE(country, ''), 1, INSTR(COALESCE(country, '') || ',', ',') - 1))"
            normalized_country = "',' || REPLACE(UPPER(" + primary_country + "), ' ', '') || ','"
            for token in [*group['codes'], *group['names']]:
                normalized_token = str(token).replace(' ', '').upper()
                country_parts.append(f'{normalized_country} LIKE ?')
                params.append(f'%,{normalized_token},%')
            group_predicate = '(' + ' OR '.join(country_parts) + ')'
            where_clause += ' AND ' + group_predicate

            # These homepage buckets are intended to be mutually exclusive:
            # India has its own shelf, and Arab productions should not leak
            # into the general Asian shelf.
            excluded_groups = []
            if country_group in {'arabic', 'asian'}:
                excluded_groups.append(country_groups['india'])
            if country_group == 'asian':
                excluded_groups.append(country_groups['arabic'])
            for excluded in excluded_groups:
                exclusion_parts = []
                for token in [*excluded['codes'], *excluded['names']]:
                    normalized_token = str(token).replace(' ', '').upper()
                    exclusion_parts.append(f'{normalized_country} LIKE ?')
                    params.append(f'%,{normalized_token},%')
                where_clause += ' AND NOT (' + ' OR '.join(exclusion_parts) + ')'
        for catalog_term, catalog_value in zip(catalog_terms, catalog_params):
            where_clause += ' AND ' + catalog_term
            params.append(catalog_value)

        # الترتيب
        order_by = {
            'top_rated': '(ratings_sum / NULLIF(ratings_count, 0))',
            'most_viewed': 'views',
            'most_liked': 'likes',
        }.get(sort_by, 'COALESCE(added_at, uploaded_at)')
        limit = max(1, min(int(limit or 50), 200))
        offset = (page - 1) * limit if paginate else 0
        group_expr = "CASE WHEN COALESCE(series_key,'')<>'' THEN 'series:'||series_key WHEN COALESCE(collection_key,'')<>'' THEN 'album:'||collection_key WHEN lower(COALESCE(type,'')) LIKE '%قرآن%' OR lower(COALESCE(type,'')) LIKE '%قران%' OR lower(COALESCE(type,'')) LIKE '%quran%' THEN 'quran:'||COALESCE(library_id,content_items.id) ELSE 'item:'||content_items.id END"
        group_sort = {
            'top_rated': 'group_rating DESC, group_latest DESC, id DESC',
            'most_viewed': 'group_views DESC, group_latest DESC, id DESC',
            'most_liked': 'group_likes DESC, group_latest DESC, id DESC',
        }.get(sort_by, 'group_latest DESC, id DESC')
        grouped_query = f"""SELECT * FROM (
                     SELECT content_items.*, l.name AS library_name,
                            COUNT(*) OVER (PARTITION BY {group_expr}) AS grouped_count,
                            MAX(COALESCE(added_at,uploaded_at)) OVER (PARTITION BY {group_expr}) AS group_latest,
                            MAX(COALESCE(views,0)) OVER (PARTITION BY {group_expr}) AS group_views,
                            MAX(COALESCE(likes,0)) OVER (PARTITION BY {group_expr}) AS group_likes,
                            MAX(COALESCE(tmdb_rating, CAST(ratings_sum AS REAL) / NULLIF(ratings_count,0))) OVER (PARTITION BY {group_expr}) AS group_rating,
                            ROW_NUMBER() OVER (
                                PARTITION BY {group_expr}
                                ORDER BY CASE WHEN COALESCE(series_key,'')<>'' THEN COALESCE(season_number,999) ELSE 0 END ASC,
                                         CASE WHEN COALESCE(series_key,'')<>'' THEN COALESCE(episode_number,99999) ELSE 0 END ASC,
                                         CASE WHEN COALESCE(collection_key,'')<>'' OR lower(COALESCE(type,'')) LIKE '%قرآن%' OR lower(COALESCE(type,'')) LIKE '%قران%' OR lower(COALESCE(type,'')) LIKE '%quran%' THEN COALESCE(title,'') ELSE '' END COLLATE NOCASE ASC,
                                         content_items.id ASC
                            ) AS group_row
                     FROM content_items LEFT JOIN libraries l ON l.id=content_items.library_id {where_clause}
                 ) WHERE group_row=1"""
        query = f"{grouped_query} ORDER BY {group_sort} LIMIT ? OFFSET ?"
        query_params = [*params, limit, offset]

        with get_db_connection() as conn:
            rows = conn.execute(query, query_params).fetchall()
            total = int(conn.execute(f"SELECT COUNT(*) AS total FROM ({grouped_query})", params).fetchone()['total'] or 0) if paginate else None

        items = []
        for row in rows:
            item = db_row_to_item(row)
            if item.get('is_series'):
                item['episode_count'] = int(row['grouped_count'] or 0)
            elif item.get('collection_key') or (item.get('library_id') and any(token in str(item.get('type') or '').casefold() for token in ('قرآن', 'قران', 'quran'))):
                item['title'] = item.get('collection_title') or row['library_name'] or item.get('title') or 'ألبوم صوتي'
                item['grouped_count'] = int(row['grouped_count'] or 0)
                item['is_folder'] = True
                item['folder_type'] = 'audio_album'
            items.append(item)

        # تعيين بوستر افتراضي إذا لم يكن موجوداً
        for item in items:
            if not item.get('poster'):
                item['poster'] = '/static/img/logo.png'

        logger.info(f"تم جلب {len(items)} عنصر عبر API")
        if paginate:
            return jsonify({'items': items, 'total': total, 'page': page, 'pages': (total + limit - 1) // limit if total else 0, 'limit': limit})
        return jsonify(items)

    except Exception as e:
        logger.error(f"Error in get_content: {str(e)}")
        return jsonify({'error': 'Internal server error'}), 500

@app.route('/api/content/revision')
def get_content_revision_api():
    """Lightweight token polled by browse pages to detect newly indexed content."""
    with get_db_connection() as conn:
        row = conn.execute('SELECT COUNT(*) AS total, COALESCE(MAX(id),0) AS latest_id FROM content_items').fetchone()
    latest_id = int(row['latest_id'] or 0)
    total = int(row['total'] or 0)
    return jsonify({'revision': f'{latest_id}:{total}', 'latest_id': latest_id, 'total': total})


@app.route('/api/content/<int:content_id>')
def get_content_by_id(content_id):
    """جلب محتوى محدد"""
    try:
        with get_db_connection() as conn:
            row = conn.execute(
                "SELECT * FROM content_items WHERE id = ?", (content_id,)
            ).fetchone()

        if not row:
            return jsonify({'error': 'المحتوى غير موجود'}), 404

        item = db_row_to_item(row)
        return jsonify(item)

    except Exception as e:
        logger.error(f"Error in get_content_by_id: {str(e)}")
        return jsonify({'error': 'Internal server error'}), 500

def _franchise_part_number(title):
    text = str(title or '').strip().lower().translate(str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789'))
    words = {'الأول': 1, 'الاول': 1, 'الأولى': 1, 'الاولى': 1, 'الثاني': 2, 'الثانية': 2,
             'الثالث': 3, 'الثالثة': 3, 'الرابع': 4, 'الرابعة': 4, 'الخامس': 5, 'الخامسة': 5,
             'السادس': 6, 'السادسة': 6, 'السابع': 7, 'الثامن': 8, 'التاسع': 9, 'العاشر': 10}
    roman = {'i': 1, 'ii': 2, 'iii': 3, 'iv': 4, 'v': 5, 'vi': 6, 'vii': 7, 'viii': 8, 'ix': 9, 'x': 10}
    marker = re.search(r'(?:part|chapter|episode|الجزء|جزء|الفصل|فصل|الحلقة|حلقة)\s*(?:no\.?\s*)?([0-9]+|[ivxlcdm]+|الأول|الاول|الأولى|الاولى|الثاني|الثانية|الثالث|الثالثة|الرابع|الرابعة|الخامس|الخامسة|السادس|السادسة|السابع|الثامن|التاسع|العاشر)\s*$', text, re.I)
    token = marker.group(1) if marker else None
    if not token:
        tail = re.search(r'(?:^|[\s:–—-])([0-9]+|ii|iii|iv|v|vi|vii|viii|ix|x)\s*$', text, re.I)
        token = tail.group(1) if tail else None
        if token and token.isdigit() and 1900 <= int(token) <= 2100:
            token = None
    if not token:
        return 1
    if token in words:
        return words[token]
    if token.isdigit():
        return int(token)
    return roman.get(token.lower(), 1)


def _franchise_base_title(title):
    text = str(title or '').strip().lower().translate(str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789'))
    marker = re.search(r'\s*(?:[:–—-]\s*)?(?:part|chapter|episode|الجزء|جزء|الفصل|فصل|الحلقة|حلقة)\s*(?:no\.?\s*)?(?:[0-9]+|[ivxlcdm]+|الأول|الاول|الأولى|الاولى|الثاني|الثانية|الثالث|الثالثة|الرابع|الرابعة|الخامس|الخامسة|السادس|السادسة|السابع|الثامن|التاسع|العاشر)\s*$', text, re.I)
    if marker:
        text = text[:marker.start()]
    else:
        tail = re.search(r'(?:\s+|[:–—-])(?:[0-9]+|ii|iii|iv|v|vi|vii|viii|ix|x)\s*$', text, re.I)
        if tail:
            token = tail.group(0).strip(' :–—-').lower()
            if not (token.isdigit() and 1900 <= int(token) <= 2100):
                text = text[:tail.start()]
    return re.sub(r'[^\w]+', ' ', text, flags=re.UNICODE).strip()


def _is_movie_content_type(value):
    text = str(value or '').casefold()
    return any(token in text for token in ('فيلم', 'أفلام', 'movie', 'movies', 'film'))


@app.route('/api/content/<int:content_id>/similar')
def get_similar_content(content_id):
    """إرجاع أجزاء السلسلة أولاً ثم محتوى من النوع/التصنيف/الأنواع نفسها."""
    try:
        columns = "id,title,series_title,series_key,type,year,subcategory_id,poster,backdrop,tmdb_id,tmdb_media_type,tmdb_rating,genres_json,added_at,uploaded_at"
        with get_db_connection() as conn:
            source_row = conn.execute('SELECT * FROM content_items WHERE id=?', (content_id,)).fetchone()
            if not source_row:
                return jsonify([])
            source_title = source_row['series_title'] or source_row['title']
            source_base = _franchise_base_title(source_title)
            source_part = _franchise_part_number(source_title)
            source_type = source_row['type']
            source_series_key = source_row['series_key'] if 'series_key' in source_row.keys() else None
            source_genres = set(str(value) for value in _json_list(source_row['genres_json'] if 'genres_json' in source_row.keys() else None))
            franchise_rows = []
            if len(source_base) >= 2:
                words = re.findall(r'\w+', source_base, flags=re.UNICODE)
                title_pattern = '%' + '%'.join(words) + '%' if words else ''
                if title_pattern:
                    franchise_rows = conn.execute(
                        f"SELECT {columns} FROM content_items WHERE id<>? AND (LOWER(COALESCE(title,'')) LIKE LOWER(?) OR LOWER(COALESCE(series_title,'')) LIKE LOWER(?)) ORDER BY COALESCE(added_at,uploaded_at) DESC,id DESC LIMIT 200",
                        (content_id, title_pattern, title_pattern),
                    ).fetchall()

            conditions, params = [], []
            if source_type:
                conditions.append('type=?'); params.append(source_type)
            if source_row['subcategory_id'] is not None:
                conditions.append('subcategory_id=?'); params.append(source_row['subcategory_id'])
            for genre in list(source_genres)[:4]:
                conditions.append('genres_json LIKE ?'); params.append(f'%"{genre}"%')
            if conditions:
                similar_rows = conn.execute(
                    f"SELECT {columns} FROM content_items WHERE id<>? AND ({' OR '.join(conditions)}) ORDER BY COALESCE(added_at,uploaded_at) DESC,id DESC LIMIT 120",
                    [content_id] + params,
                ).fetchall()
            else:
                similar_rows = []
            if len(similar_rows) < 12:
                fallback = conn.execute(
                    f"SELECT {columns} FROM content_items WHERE id<>? ORDER BY COALESCE(added_at,uploaded_at) DESC,id DESC LIMIT 80",
                    (content_id,),
                ).fetchall()
                by_id = {row['id']: row for row in similar_rows}
                for row in fallback:
                    by_id.setdefault(row['id'], row)
                similar_rows = list(by_id.values())

        def make_public_item(row, relation='similar', part_number=None):
            return {
                'id': row['id'], 'title': row['series_title'] or row['title'], 'year': row['year'],
                'type': row['type'], 'poster': _safe_legacy_asset(row['poster'], POSTERS_FOLDER, '/posters/'),
                'backdrop': _safe_legacy_asset(row['backdrop'], POSTERS_FOLDER, '/posters/') if row['backdrop'] else None,
                'tmdb_id': row['tmdb_id'], 'tmdb_media_type': row['tmdb_media_type'],
                'tmdb_rating': row['tmdb_rating'], 'genres': _json_list(row['genres_json']),
                'relation': relation, 'part_number': part_number,
            }

        franchise_items, franchise_ids = [], set()
        seen_series = set()
        for row in franchise_rows:
            if row['type'] != source_type and not (_is_movie_content_type(source_type) and _is_movie_content_type(row['type'])):
                continue
            if source_series_key and row['series_key'] == source_series_key:
                continue
            candidate_title = row['series_title'] or row['title']
            if _franchise_base_title(candidate_title) != source_base or str(candidate_title).strip().casefold() == str(source_title).strip().casefold():
                continue
            group_id = f"series:{row['series_key']}" if row['series_key'] else f"item:{row['id']}"
            if group_id in seen_series:
                continue
            seen_series.add(group_id)
            candidate_part = _franchise_part_number(candidate_title)
            relation = 'next_part' if candidate_part > source_part else 'previous_part' if candidate_part < source_part else 'franchise'
            franchise_items.append((0 if relation == 'next_part' else 1 if relation == 'franchise' else 2, candidate_part, row))
        def safe_year(row):
            try:
                return int(row['year'] or 0)
            except (TypeError, ValueError):
                return 0
        franchise_items.sort(key=lambda item: (item[0], item[1], -safe_year(item[2])))
        result = []
        if franchise_items:
            result.append(make_public_item(source_row, 'current_part', source_part))
            result.extend(make_public_item(row, relation, part_number)
                          for _, part_number, row in franchise_items[:11])
        franchise_ids = {item['id'] for item in result}

        similar_items = []
        for row in similar_rows:
            if row['id'] == content_id or row['id'] in franchise_ids:
                continue
            if source_series_key and row['series_key'] == source_series_key:
                continue
            group_id = f"series:{row['series_key']}" if row['series_key'] else f"item:{row['id']}"
            if group_id in seen_series:
                continue
            seen_series.add(group_id)
            genres = set(str(value) for value in _json_list(row['genres_json']))
            score = (30 if row['type'] == source_type else 0)
            if source_row['subcategory_id'] is not None and row['subcategory_id'] == source_row['subcategory_id']:
                score += 20
            score += 8 * len(source_genres.intersection(genres))
            similar_items.append((score, str(row['added_at'] or row['uploaded_at'] or ''), int(row['id']), row))
        similar_items.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
        result.extend(make_public_item(row) for _, _, _, row in similar_items[:max(0, 12 - len(result))])
        return jsonify(result[:12])
    except Exception:
        logger.exception('Error in get_similar_content for %s', content_id)
        return jsonify({'error': 'Internal server error'}), 500


@app.route('/api/content/<int:content_id>/view', methods=['POST'])
def register_content_view(content_id):
    """Count a playable item when its player is opened; return the new count."""
    with get_db_connection() as conn:
        cursor = conn.execute('UPDATE content_items SET views=COALESCE(views,0)+1 WHERE id=?', (content_id,))
        if cursor.rowcount != 1:
            return jsonify({'error': 'المحتوى غير موجود.'}), 404
        row = conn.execute('SELECT views FROM content_items WHERE id=?', (content_id,)).fetchone()
    return jsonify({'id': content_id, 'views': int(row['views'] or 0)})


def _engagement_visitor():
    """Get a durable, HttpOnly anonymous browser identifier; persist only its hash."""
    token = request.cookies.get('mf_engagement', '')
    valid = bool(re.fullmatch(r'[A-Za-z0-9_-]{32,64}', token or ''))
    if not valid:
        token = secrets.token_urlsafe(32)
    visitor_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
    return token, visitor_hash, not valid


def _engagement_json(payload, token, needs_cookie, status=200):
    response = jsonify(payload)
    response.status_code = status
    if needs_cookie:
        response.set_cookie(
            'mf_engagement', token, max_age=60 * 60 * 24 * 365,
            httponly=True, secure=request.is_secure, samesite='Lax', path='/'
        )
    return response


@app.route('/api/content/<int:content_id>/engagement', methods=['GET'])
def get_content_engagement(content_id):
    token, visitor_hash, needs_cookie = _engagement_visitor()
    with get_db_connection() as conn:
        item = conn.execute('SELECT views, likes, ratings_count, ratings_sum FROM content_items WHERE id=?', (content_id,)).fetchone()
        if not item:
            return _engagement_json({'error': 'المحتوى غير موجود.'}, token, needs_cookie, 404)
        liked = conn.execute('SELECT 1 FROM content_likes WHERE content_id=? AND visitor_hash=?', (content_id, visitor_hash)).fetchone() is not None
        user_rating_row = conn.execute('SELECT rating FROM content_ratings WHERE content_id=? AND visitor_hash=?', (content_id, visitor_hash)).fetchone()
        aggregate = conn.execute('SELECT COUNT(*) AS n, COALESCE(SUM(rating),0) AS total FROM content_ratings WHERE content_id=?', (content_id,)).fetchone()
    legacy_count = max(0, int(item['ratings_count'] or 0))
    legacy_sum = float(item['ratings_sum'] or 0)
    rating_count = legacy_count + int(aggregate['n'] or 0)
    rating_sum = legacy_sum + float(aggregate['total'] or 0)
    return _engagement_json({
        'id': content_id, 'views': int(item['views'] or 0), 'likes': int(item['likes'] or 0),
        'liked': liked, 'user_rating': int(user_rating_row['rating']) if user_rating_row else None,
        'rating_count': rating_count,
        'rating_average': round(rating_sum / rating_count, 2) if rating_count else None
    }, token, needs_cookie)


@app.route('/api/content/<int:content_id>/like', methods=['POST'])
def toggle_content_like(content_id):
    token, visitor_hash, needs_cookie = _engagement_visitor()
    now = datetime.now(timezone.utc).isoformat(timespec='seconds')
    with get_db_connection() as conn:
        if not conn.execute('SELECT 1 FROM content_items WHERE id=?', (content_id,)).fetchone():
            return _engagement_json({'error': 'المحتوى غير موجود.'}, token, needs_cookie, 404)
        existing = conn.execute('SELECT 1 FROM content_likes WHERE content_id=? AND visitor_hash=?', (content_id, visitor_hash)).fetchone()
        if existing:
            conn.execute('DELETE FROM content_likes WHERE content_id=? AND visitor_hash=?', (content_id, visitor_hash))
            conn.execute('UPDATE content_items SET likes=MAX(0, COALESCE(likes,0)-1) WHERE id=?', (content_id,))
            liked = False
        else:
            inserted = conn.execute('INSERT OR IGNORE INTO content_likes(content_id,visitor_hash,created_at) VALUES(?,?,?)', (content_id, visitor_hash, now))
            liked = inserted.rowcount == 1
            if liked:
                conn.execute('UPDATE content_items SET likes=COALESCE(likes,0)+1 WHERE id=?', (content_id,))
        count = conn.execute('SELECT likes FROM content_items WHERE id=?', (content_id,)).fetchone()['likes']
    return _engagement_json({'id': content_id, 'liked': liked, 'likes': int(count or 0)}, token, needs_cookie)


@app.route('/api/content/<int:content_id>/rating', methods=['POST'])
def rate_content(content_id):
    token, visitor_hash, needs_cookie = _engagement_visitor()
    data = request.get_json(silent=True)
    rating = data.get('rating') if isinstance(data, dict) else None
    if isinstance(rating, bool) or not isinstance(rating, int) or not 1 <= rating <= 10:
        return _engagement_json({'error': 'اختر تقييماً صحيحاً من 1 إلى 10.'}, token, needs_cookie, 400)
    now = datetime.now(timezone.utc).isoformat(timespec='seconds')
    with get_db_connection() as conn:
        if not conn.execute('SELECT 1 FROM content_items WHERE id=?', (content_id,)).fetchone():
            return _engagement_json({'error': 'المحتوى غير موجود.'}, token, needs_cookie, 404)
        conn.execute('''
            INSERT INTO content_ratings(content_id,visitor_hash,rating,created_at,updated_at) VALUES(?,?,?,?,?)
            ON CONFLICT(content_id,visitor_hash) DO UPDATE SET rating=excluded.rating, updated_at=excluded.updated_at
        ''', (content_id, visitor_hash, rating, now, now))
        aggregate = conn.execute('SELECT COUNT(*) AS n, COALESCE(SUM(rating),0) AS total FROM content_ratings WHERE content_id=?', (content_id,)).fetchone()
        item = conn.execute('SELECT ratings_count, ratings_sum FROM content_items WHERE id=?', (content_id,)).fetchone()
    count = max(0, int(item['ratings_count'] or 0)) + int(aggregate['n'] or 0)
    total = float(item['ratings_sum'] or 0) + float(aggregate['total'] or 0)
    return _engagement_json({
        'id': content_id, 'user_rating': rating, 'rating_count': count,
        'rating_average': round(total / count, 2) if count else None
    }, token, needs_cookie)


@app.route('/api/content/<int:content_id>/comments', methods=['GET'])
def get_content_comments(content_id):
    token, visitor_hash, needs_cookie = _engagement_visitor()
    with get_db_connection() as conn:
        if not conn.execute('SELECT 1 FROM content_items WHERE id=?', (content_id,)).fetchone():
            return _engagement_json({'error': 'المحتوى غير موجود.'}, token, needs_cookie, 404)
        total = int(conn.execute('SELECT COUNT(*) FROM content_comments WHERE content_id=?', (content_id,)).fetchone()[0])
        rows = conn.execute('''
            SELECT id, display_name, body, created_at FROM content_comments
            WHERE content_id=? ORDER BY id DESC LIMIT 50
        ''', (content_id,)).fetchall()
    comments = [{'id': int(row['id']), 'display_name': row['display_name'], 'body': row['body'], 'created_at': row['created_at']} for row in reversed(rows)]
    return _engagement_json({'comments': comments, 'total': total}, token, needs_cookie)


@app.route('/api/content/<int:content_id>/comments', methods=['POST'])
def add_content_comment(content_id):
    token, visitor_hash, needs_cookie = _engagement_visitor()
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get('body'), str):
        return _engagement_json({'error': 'اكتب تعليقاً قبل النشر.'}, token, needs_cookie, 400)
    body = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', data['body']).strip()
    raw_name = data.get('display_name', '')
    if not isinstance(raw_name, str):
        raw_name = ''
    display_name = re.sub(r'[\x00-\x1f\x7f]', '', raw_name).strip() or 'زائر'
    if not body:
        return _engagement_json({'error': 'اكتب تعليقاً قبل النشر.'}, token, needs_cookie, 400)
    if len(body) > 1000 or len(display_name) > 40:
        return _engagement_json({'error': 'الحد الأقصى 1000 حرف للتعليق و40 حرفاً للاسم.'}, token, needs_cookie, 400)
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat(timespec='seconds')
    cutoff = (now_dt - timedelta(hours=1)).isoformat(timespec='seconds')
    with get_db_connection() as conn:
        if not conn.execute('SELECT 1 FROM content_items WHERE id=?', (content_id,)).fetchone():
            return _engagement_json({'error': 'المحتوى غير موجود.'}, token, needs_cookie, 404)
        recent = conn.execute('SELECT created_at FROM content_comments WHERE visitor_hash=? ORDER BY id DESC LIMIT 1', (visitor_hash,)).fetchone()
        if recent:
            try:
                elapsed = (now_dt - datetime.fromisoformat(recent['created_at'])).total_seconds()
            except (TypeError, ValueError):
                elapsed = 999
            if elapsed < 10:
                return _engagement_json({'error': 'انتظر قليلاً قبل نشر تعليق آخر.'}, token, needs_cookie, 429)
        hour_count = int(conn.execute('SELECT COUNT(*) FROM content_comments WHERE visitor_hash=? AND created_at>=?', (visitor_hash, cutoff)).fetchone()[0])
        if hour_count >= 20:
            return _engagement_json({'error': 'وصلت إلى الحد المؤقت للتعليقات. حاول لاحقاً.'}, token, needs_cookie, 429)
        cursor = conn.execute('INSERT INTO content_comments(content_id,visitor_hash,display_name,body,created_at) VALUES(?,?,?,?,?)', (content_id, visitor_hash, display_name, body, now))
        comment = {'id': int(cursor.lastrowid), 'display_name': display_name, 'body': body, 'created_at': now}
        total = int(conn.execute('SELECT COUNT(*) FROM content_comments WHERE content_id=?', (content_id,)).fetchone()[0])
    return _engagement_json({'comment': comment, 'total': total}, token, needs_cookie, 201)


def _tmdb_client():
    api_key, bearer = get_tmdb_credentials()
    return TMDBClient(api_key=api_key, bearer_token=bearer, posters_dir=POSTERS_FOLDER)


@app.route('/api/tmdb/trending')
def tmdb_trending_api():
    try:
        client = _tmdb_client()
        data = client._request_json('trending/all/week', {'language': 'ar-SA', 'page': 1})
        english_entries = {}
        try:
            english_data = client._request_json('trending/all/week', {'language': 'en-US', 'page': 1})
            english_entries = {(entry.get('media_type'), int(entry.get('id'))): entry
                               for entry in (english_data.get('results') or [])
                               if isinstance(entry, dict) and entry.get('id')}
        except (TMDBError, TypeError, ValueError) as exc:
            logger.info('TMDb English trending fallback unavailable: %s', exc)
        items = []
        for entry in data.get('results') or []:
            if not isinstance(entry, dict) or entry.get('media_type') not in {'movie', 'tv'} or not entry.get('id'):
                continue
            media_type = entry['media_type']
            title = entry.get('title') if media_type == 'movie' else entry.get('name')
            if not TMDBClient._contains_arabic(title):
                english_entry = english_entries.get((media_type, int(entry['id'])))
                english_title = (english_entry or {}).get('title' if media_type == 'movie' else 'name')
                if TMDBClient._contains_latin(english_title):
                    title = english_title
            date = entry.get('release_date') if media_type == 'movie' else entry.get('first_air_date')
            items.append({'id': entry['id'], 'tmdb_id': entry['id'], 'media_type': media_type,
                          'title': title or entry.get('original_title') or entry.get('original_name'),
                          'overview': entry.get('overview') or '',
                          'poster': f"{IMAGE_BASE}/w500{entry['poster_path']}" if entry.get('poster_path') else None,
                          'backdrop': f"{IMAGE_BASE}/w1280{entry['backdrop_path']}" if entry.get('backdrop_path') else None,
                          'year': str(date or '')[:4] or None, 'tmdb_rating': entry.get('vote_average'),
                          'details_url': f"/tmdb/{media_type}/{int(entry['id'])}"})
        return jsonify(items[:20])
    except TMDBError as exc:
        return jsonify({'error': str(exc), 'items': []}), 503


@app.route('/api/tmdb/item/<media_type>/<int:tmdb_id>')
def tmdb_item_api(media_type, tmdb_id):
    if media_type not in {'movie', 'tv'}:
        return jsonify({'error': 'نوع TMDb غير صالح.'}), 400
    try:
        client = _tmdb_client()
        data = client._request_json(f'{media_type}/{tmdb_id}', {'language': 'ar-SA', 'append_to_response': 'videos'})
        title = data.get('title') or data.get('name')
        if not TMDBClient._contains_arabic(title):
            try:
                english = client._request_json(f'{media_type}/{tmdb_id}', {'language': 'en-US'})
                english_title = english.get('title') or english.get('name')
                if TMDBClient._contains_latin(english_title):
                    title = english_title
            except TMDBError as exc:
                logger.info('TMDb English title fallback unavailable for %s/%s: %s', media_type, tmdb_id, exc)
        videos = [v for v in (data.get('videos', {}).get('results') or []) if v.get('site') == 'YouTube' and v.get('key')]
        return jsonify({'id': tmdb_id, 'media_type': media_type, 'title': title,
                        'overview': data.get('overview') or '',
                        'poster': f"{IMAGE_BASE}/w500{data['poster_path']}" if data.get('poster_path') else None,
                        'backdrop': f"{IMAGE_BASE}/w1280{data['backdrop_path']}" if data.get('backdrop_path') else None,
                        'videos': [{'name': v.get('name'), 'key': v.get('key'), 'type': v.get('type')} for v in videos[:8]]})
    except TMDBError as exc:
        return jsonify({'error': str(exc)}), 503


_HOME_COLLECTION_SCAN_LOCK = threading.Lock()
_HOME_COLLECTION_SCAN_LAST = 0.0
_HOME_COLLECTION_CHECKED_IDS = {}
_HOME_ACTOR_CACHE = {'at': 0.0, 'items': []}
_HOME_ACTOR_CACHE_LOCK = threading.Lock()


def _backfill_movie_collection_metadata():
    """Populate collection metadata for recent local TMDb movies, in bounded batches."""
    global _HOME_COLLECTION_SCAN_LAST
    client = _tmdb_client()
    if not client.enabled:
        return
    now = time.time()
    if now - _HOME_COLLECTION_SCAN_LAST < 1800:
        return
    if not _HOME_COLLECTION_SCAN_LOCK.acquire(blocking=False):
        return
    try:
        now = time.time()
        if now - _HOME_COLLECTION_SCAN_LAST < 1800:
            return
        _HOME_COLLECTION_SCAN_LAST = now
        with get_db_connection() as conn:
            rows = conn.execute(
                """SELECT tmdb_id, MAX(COALESCE(added_at,uploaded_at)) AS latest
                   FROM content_items
                   WHERE tmdb_id IS NOT NULL AND tmdb_id>0
                     AND COALESCE(tmdb_media_type, CASE WHEN type='فيلم' THEN 'movie' ELSE '' END)='movie'
                     AND COALESCE(series_key,'')=''
                     AND tmdb_collection_id IS NULL
                   GROUP BY tmdb_id ORDER BY latest DESC LIMIT 250"""
            ).fetchall()
        cutoff = now - 7 * 24 * 3600
        for checked_id, checked_at in list(_HOME_COLLECTION_CHECKED_IDS.items()):
            if checked_at < cutoff:
                _HOME_COLLECTION_CHECKED_IDS.pop(checked_id, None)
        candidates = [int(row['tmdb_id']) for row in rows if row['tmdb_id']
                      and int(row['tmdb_id']) not in _HOME_COLLECTION_CHECKED_IDS]
        tmdb_ids = candidates[:18]
        if not tmdb_ids:
            return

        def fetch_collection(tmdb_id):
            try:
                detail = _tmdb_client()._request_json(f'movie/{tmdb_id}', {'language': 'ar-SA'})
                group = detail.get('belongs_to_collection')
                if not isinstance(group, dict) or not group.get('id'):
                    return {'movie_id': int(tmdb_id), 'collection_id': None}
                return {
                    'movie_id': int(tmdb_id),
                    'collection_id': int(group['id']),
                    'collection_name': str(group.get('name') or '').strip() or 'سلسلة أفلام',
                    'collection_poster': f"{IMAGE_BASE}/w500{group['poster_path']}" if group.get('poster_path') else None,
                }
            except (TMDBError, TypeError, ValueError, KeyError) as exc:
                logger.info('تعذر جلب مجموعة الفيلم %s من TMDb: %s', tmdb_id, exc)
                return None

        results = []
        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(fetch_collection, tmdb_id) for tmdb_id in tmdb_ids]
            for future in as_completed(futures):
                result = future.result()
                if result:
                    _HOME_COLLECTION_CHECKED_IDS[result['movie_id']] = now
                    if result.get('collection_id'):
                        results.append(result)
        if results:
            with get_db_connection() as conn:
                for item in results:
                    conn.execute(
                        """UPDATE content_items
                           SET tmdb_collection_id=COALESCE(tmdb_collection_id,?),
                               tmdb_collection_name=COALESCE(tmdb_collection_name,?),
                               tmdb_collection_poster=COALESCE(tmdb_collection_poster,?)
                           WHERE tmdb_id=? AND COALESCE(tmdb_media_type,'movie')='movie'""",
                        (item['collection_id'], item['collection_name'], item['collection_poster'], item['movie_id']),
                    )
                conn.commit()
    except Exception as exc:
        logger.warning('تعذر تحديث بيانات مجموعات الأفلام للصفحة الرئيسية: %s', exc)
    finally:
        _HOME_COLLECTION_SCAN_LOCK.release()


@app.route('/api/movie-collections')
def homepage_movie_collections_api():
    """Latest multi-film TMDb collections represented by playable local movies."""
    _backfill_movie_collection_metadata()
    limit = max(1, min(request.args.get('limit', 20, type=int) or 20, 40))
    try:
        with get_db_connection() as conn:
            rows = conn.execute(
                """SELECT tmdb_collection_id,
                          COALESCE(MAX(NULLIF(tmdb_collection_name,'')),'سلسلة أفلام') AS name,
                          MAX(NULLIF(tmdb_collection_poster,'')) AS collection_poster,
                          MAX(NULLIF(poster,'')) AS fallback_poster,
                          COUNT(DISTINCT tmdb_id) AS film_count,
                          MAX(COALESCE(added_at,uploaded_at)) AS latest_added
                   FROM content_items
                   WHERE tmdb_collection_id IS NOT NULL AND tmdb_collection_id>0
                     AND COALESCE(series_key,'')=''
                   GROUP BY tmdb_collection_id
                   HAVING COUNT(DISTINCT tmdb_id)>1
                   ORDER BY latest_added DESC, tmdb_collection_id DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        items = []
        for row in rows:
            collection_id = int(row['tmdb_collection_id'])
            count = int(row['film_count'] or 0)
            items.append({
                'id': collection_id,
                'title': row['name'],
                'poster': row['collection_poster'] or row['fallback_poster'] or '/static/img/logo.png',
                'group_kind': 'movie_collection',
                'group_count': count,
                'group_unit': 'فيلم',
                'subtitle': 'الأفلام المتاحة في مكتبتك',
                'details_url': f'/movie-collection/{collection_id}',
            })
        return jsonify(items)
    except Exception as exc:
        logger.exception('تعذر جلب سلاسل الأفلام للصفحة الرئيسية: %s', exc)
        return jsonify({'error': 'تعذر تحميل سلاسل الأفلام.'}), 500


@app.route('/api/movie-collection/<int:collection_id>')
def movie_collection_contents_api(collection_id):
    """Return safe, deduplicated local films belonging to one TMDb collection."""
    try:
        with get_db_connection() as conn:
            group = conn.execute(
                """SELECT tmdb_collection_id,
                          COALESCE(MAX(NULLIF(tmdb_collection_name,'')),'سلسلة أفلام') AS name,
                          MAX(NULLIF(tmdb_collection_poster,'')) AS poster
                   FROM content_items WHERE tmdb_collection_id=? GROUP BY tmdb_collection_id""",
                (collection_id,),
            ).fetchone()
            if not group:
                return jsonify({'error': 'لم يتم العثور على سلسلة الأفلام في المكتبة.'}), 404
            rows = conn.execute(
                """SELECT * FROM (
                       SELECT id,title,year,poster,tmdb_rating,description,tmdb_id,added_at,uploaded_at,
                              ROW_NUMBER() OVER (
                                  PARTITION BY COALESCE(CAST(tmdb_id AS TEXT),'local:'||CAST(id AS TEXT))
                                  ORDER BY COALESCE(added_at,uploaded_at) ASC,id ASC
                              ) AS item_row
                       FROM content_items
                       WHERE tmdb_collection_id=? AND COALESCE(series_key,'')=''
                   ) WHERE item_row=1
                   ORDER BY CASE WHEN year IS NULL OR year='' THEN 9999 ELSE CAST(year AS INTEGER) END,
                            title COLLATE NOCASE ASC,id ASC""",
                (collection_id,),
            ).fetchall()
        items = [{
            'id': int(row['id']), 'title': row['title'] or 'فيلم', 'year': row['year'],
            'poster': row['poster'], 'rating': row['tmdb_rating'], 'description': row['description'],
            'tmdb_id': row['tmdb_id'],
        } for row in rows]
        return jsonify({
            'id': int(group['tmdb_collection_id']), 'title': group['name'],
            'poster': group['poster'] or (items[0]['poster'] if items else None),
            'count': len(items), 'items': items,
        })
    except Exception as exc:
        logger.exception('تعذر جلب محتويات سلسلة الأفلام %s: %s', collection_id, exc)
        return jsonify({'error': 'تعذر فتح سلسلة الأفلام.'}), 500


@app.route('/movie-collection/<int:collection_id>')
def movie_collection_page(collection_id):
    return render_template('movie_collection.html', collection_id=collection_id)


def _local_actor_index():
    """Build actor popularity from distinct works available in the local library."""
    actors = {}
    seen_works = set()
    with get_db_connection() as conn:
        rows = conn.execute(
            """SELECT id,series_key,tmdb_id,title,cast_json,COALESCE(added_at,uploaded_at) AS latest
               FROM content_items ORDER BY latest DESC,id DESC"""
        ).fetchall()
    for row in rows:
        work_key = f"series:{row['series_key']}" if row['series_key'] else (f"tmdb:{row['tmdb_id']}" if row['tmdb_id'] else f"item:{row['id']}")
        if work_key in seen_works:
            continue
        seen_works.add(work_key)
        for actor in _json_list(row['cast_json']):
            if not isinstance(actor, dict):
                continue
            name = str(actor.get('name') or '').strip()
            if not name:
                continue
            actor_id = actor.get('id')
            key = f"id:{actor_id}" if actor_id else f"name:{name.casefold()}"
            entry = actors.setdefault(key, {
                'id': actor_id, 'name': name, 'photo': actor.get('photo'),
                'work_count': 0, 'known_for': [],
            })
            entry['work_count'] += 1
            if len(entry['known_for']) < 3 and row['title'] and row['title'] not in entry['known_for']:
                entry['known_for'].append(row['title'])
    return actors


@app.route('/api/tmdb/popular-actors')
def homepage_popular_actors_api():
    """Popular TMDb actors who have matching works in this local library."""
    limit = max(1, min(request.args.get('limit', 20, type=int) or 20, 40))
    now = time.time()
    with _HOME_ACTOR_CACHE_LOCK:
        if _HOME_ACTOR_CACHE['items'] and now - _HOME_ACTOR_CACHE['at'] < 1800:
            return jsonify(_HOME_ACTOR_CACHE['items'][:limit])
    local_actors = _local_actor_index()
    try:
        client = _tmdb_client()
        popular = []
        if client.enabled:
            data = client._request_json('person/popular', {'language': 'ar-SA', 'page': 1})
            for person in data.get('results') or []:
                if not isinstance(person, dict) or person.get('known_for_department') not in {'Acting', None}:
                    continue
                name = str(person.get('name') or '').strip()
                person_id = person.get('id')
                if not name or not person_id:
                    continue
                local = local_actors.get(f'id:{person_id}') or local_actors.get(f'name:{name.casefold()}')
                if not local:
                    continue
                profile = person.get('profile_path')
                known_titles = []
                for work in person.get('known_for') or []:
                    if isinstance(work, dict):
                        work_title = work.get('title') or work.get('name')
                        if work_title and work_title not in known_titles:
                            known_titles.append(str(work_title))
                photo = f"{IMAGE_BASE}/w500{profile}" if profile else local.get('photo')
                popular.append({
                    'id': int(person_id), 'title': name, 'name': name,
                    'poster': photo or '/static/img/logo.png', 'photo': photo,
                    'group_kind': 'actor', 'group_count': int(local['work_count']),
                    'group_unit': 'عمل',
                    'subtitle': ' • '.join(known_titles[:2]) or f"{local['work_count']} أعمال في مكتبتك",
                    'details_url': '/actor?' + urlencode({'person_id': int(person_id), 'name': name}),
                    'popularity': person.get('popularity'),
                })
                if len(popular) >= limit:
                    break
    except TMDBError as exc:
        logger.info('إرجاع ممثلي المكتبة بدل popular TMDb: %s', exc)
        popular = []
    if not popular:
        popular = [
            {
                'id': int(entry['id']) if str(entry.get('id') or '').isdigit() else None,
                'title': entry['name'], 'name': entry['name'],
                'poster': entry.get('photo') or '/static/img/logo.png', 'photo': entry.get('photo'),
                'group_kind': 'actor', 'group_count': int(entry['work_count']), 'group_unit': 'عمل',
                'subtitle': ' • '.join(entry.get('known_for') or []) or f"{entry['work_count']} أعمال في مكتبتك",
                'details_url': '/actor?' + urlencode({'person_id': entry['id'] or '', 'name': entry['name']}),
            }
            for entry in sorted(local_actors.values(), key=lambda value: (-value['work_count'], value['name'].casefold()))[:limit]
        ]
    with _HOME_ACTOR_CACHE_LOCK:
        _HOME_ACTOR_CACHE.update({'at': time.time(), 'items': popular})
    return jsonify(popular[:limit])


@app.route('/tmdb/<media_type>/<int:tmdb_id>')
def tmdb_details_page(media_type, tmdb_id):
    if media_type not in {'movie', 'tv'}:
        return render_template('404.html'), 404
    return render_template('tmdb_details.html', media_type=media_type, tmdb_id=tmdb_id)


@app.route('/collections-actors')
def collections_actors_page():
    return render_template('collections_actors.html')


@app.route('/api/actor')
def get_actor_library_credits():
    """Return works in the local library for a TMDb actor id or exact name."""
    person_id = request.args.get('person_id', type=int)
    actor_name = str(request.args.get('name') or '').strip()
    if not person_id and not actor_name:
        return jsonify({'error': 'معرف أو اسم الممثل مطلوب.'}), 400
    matches = []
    person = {'id': person_id, 'name': actor_name or 'الممثل', 'photo': None}
    seen = set()
    try:
        with get_db_connection() as conn:
            rows = conn.execute("SELECT * FROM content_items ORDER BY COALESCE(added_at, uploaded_at) DESC, id DESC").fetchall()
        for row in rows:
            cast = _json_list(row['cast_json'] if 'cast_json' in row.keys() else None)
            found_actor = None
            for actor in cast:
                if not isinstance(actor, dict):
                    continue
                same_id = person_id and actor.get('id') and int(actor.get('id')) == person_id
                same_name = actor_name and str(actor.get('name') or '').casefold() == actor_name.casefold()
                if same_id or same_name:
                    found_actor = actor
                    break
            if not found_actor:
                continue
            person = {
                'id': found_actor.get('id') or person_id,
                'name': found_actor.get('name') or actor_name or 'الممثل',
                'photo': found_actor.get('photo'),
            }
            item = db_row_to_item(row)
            # Show a series once instead of one card for every episode.
            key = (f"series:{item.get('series_key')}" if item.get('series_key') else
                   (f"movie:{item.get('tmdb_id')}" if item.get('tmdb_id') else f"item:{item.get('id')}"))
            if key in seen:
                continue
            seen.add(key)
            matches.append(item)
        return jsonify({'person': person, 'items': matches, 'count': len(matches)})
    except Exception as exc:
        logger.exception('تعذر جلب أعمال الممثل من المكتبة: %s', exc)
        return jsonify({'error': 'تعذر جلب أعمال الممثل من المكتبة.'}), 500


def _series_group_rows(conn, where_clause="", params=(), limit=200, sort_by="latest"):
    """Return one representative episode row per detected series."""
    order = {
        'top_rated': 'series_rating DESC, series_latest_at DESC, id DESC',
        'most_viewed': 'series_views DESC, series_latest_at DESC, id DESC',
        'most_liked': 'series_likes DESC, series_latest_at DESC, id DESC',
        'title': 'COALESCE(series_title, title) COLLATE NOCASE ASC, id ASC',
    }.get(sort_by, 'series_latest_at DESC, id DESC')
    limit_value = max(1, min(int(limit or 200), 500)) if limit else None
    limit_clause = " LIMIT ?" if limit_value is not None else ""
    query = f"""WITH matching_series AS (
                   SELECT DISTINCT series_key
                   FROM content_items
                   WHERE series_key IS NOT NULL AND series_key <> '' {where_clause}
               ), grouped_rows AS (
                   SELECT content_items.*,
                          COUNT(*) OVER (PARTITION BY series_key) AS episode_count,
                          MAX(COALESCE(added_at, uploaded_at)) OVER (PARTITION BY series_key) AS series_latest_at,
                          MAX(COALESCE(views, 0)) OVER (PARTITION BY series_key) AS series_views,
                          MAX(COALESCE(likes, 0)) OVER (PARTITION BY series_key) AS series_likes,
                          MAX(COALESCE(tmdb_rating, CAST(ratings_sum AS REAL) / NULLIF(ratings_count, 0)))
                              OVER (PARTITION BY series_key) AS series_rating,
                          ROW_NUMBER() OVER (
                              PARTITION BY series_key
                              ORDER BY COALESCE(season_number, 999) ASC,
                                       COALESCE(episode_number, 99999) ASC, id ASC
                          ) AS series_row
                   FROM content_items
                   WHERE series_key IN (SELECT series_key FROM matching_series)
               )
               SELECT * FROM grouped_rows
               WHERE series_row=1 ORDER BY {order}{limit_clause}"""
    query_params = (*params, limit_value) if limit_value is not None else tuple(params)
    return conn.execute(query, query_params).fetchall()


@app.route('/api/series')
def list_series():
    """قائمة المسلسلات والأنمي مرة واحدة، دون عرض كل حلقة كعنصر مستقل."""
    where = ""
    params = []
    catalog_terms, catalog_params, filter_error = _catalog_filter_terms()
    if filter_error:
        return jsonify({'error': filter_error}), 400
    if not str(request.args.get('type') or '').strip():
        where += " AND type IN ('مسلسل', 'أنمي', 'مسلسلات انمي', 'مسلسلات أنمي', 'مسلسلات', 'مسلسلات الكرتون')"
    for catalog_term, catalog_value in zip(catalog_terms, catalog_params):
        where += ' AND ' + catalog_term
        params.append(catalog_value)
    subcategory_id = request.args.get('subcategory_id', type=int)
    category_id = request.args.get('category_id', type=int)
    if subcategory_id is not None:
        where += " AND subcategory_id = ?"
        params.append(subcategory_id)
    elif category_id is not None:
        categories = load_data(CATEGORIES_FILE)
        child_ids = [int(cat['id']) for cat in categories if cat.get('parent_id') == category_id]
        ids = [category_id, *child_ids]
        where += f" AND subcategory_id IN ({','.join('?' for _ in ids)})"
        params.extend(ids)
    sort_by = request.args.get('sort_by', 'latest')
    limit = request.args.get('limit', 200, type=int)
    paginate = request.args.get('paginate', '0').lower() in {'1', 'true', 'yes'}
    page = max(1, request.args.get('page', 1, type=int) or 1)
    try:
        with get_db_connection() as conn:
            all_rows = _series_group_rows(conn, where, params, 0 if paginate else limit, sort_by)
        total = len(all_rows) if paginate else None
        if paginate:
            limit = max(1, min(int(limit or 200), 500))
            offset = (page - 1) * limit
            rows = all_rows[offset:offset + limit]
        else:
            rows = all_rows
        items = []
        for row in rows:
            item = db_row_to_item(row)
            item['episode_count'] = int(row['episode_count'] or 0)
            item['latest_added'] = row['series_latest_at']
            items.append(item)
        if paginate:
            return jsonify({'items': items, 'total': total, 'page': page, 'pages': (total + limit - 1) // limit if total else 0, 'limit': limit})
        return jsonify(items)
    except Exception as e:
        logger.exception('تعذر جلب المسلسلات المجمعة: %s', e)
        return jsonify({'error': 'تعذر جلب قائمة المسلسلات.'}), 500


@app.route('/api/series/<int:content_id>')
def get_series_by_content(content_id):
    """Return a show's seasons and playable episode records for any episode ID."""
    with get_db_connection() as conn:
        source = conn.execute('SELECT series_key FROM content_items WHERE id=?', (content_id,)).fetchone()
        if not source or not source['series_key']:
            return jsonify({'error': 'هذا المحتوى غير مرتبط بمسلسل مفهرس.'}), 404
        series_key = source['series_key']
        group_rows = _series_group_rows(conn, ' AND series_key=?', (series_key,), 1, 'title')
        rows = conn.execute(
            """SELECT * FROM content_items WHERE series_key=?
               ORDER BY COALESCE(season_number, 999) ASC,
                        COALESCE(episode_number, 99999) ASC, title COLLATE NOCASE ASC, id ASC""",
            (series_key,),
        ).fetchall()
    if not group_rows:
        return jsonify({'error': 'المسلسل غير موجود.'}), 404
    series = db_row_to_item(group_rows[0])
    series['episode_count'] = int(group_rows[0]['episode_count'] or 0)
    episodes = []
    for row in rows:
        episode = db_row_to_item(row)
        episode['title'] = episode.get('episode_title') or (
            f"الحلقة {episode['episode_number']}" if episode.get('episode_number') else row['title']
        )
        episodes.append(episode)
    series['episodes'] = episodes
    return jsonify(series)


@app.route('/api/content/<int:content_id>/seasons')
def get_content_seasons(content_id):
    with get_db_connection() as conn:
        row = conn.execute('SELECT series_key FROM content_items WHERE id=?', (content_id,)).fetchone()
        if not row or not row['series_key']:
            return jsonify([])
        seasons = conn.execute(
            """SELECT COALESCE(season_number, 1) AS season_number, COUNT(*) AS episode_count
               FROM content_items WHERE series_key=?
               GROUP BY COALESCE(season_number, 1)
               ORDER BY season_number ASC""",
            (row['series_key'],),
        ).fetchall()
    return jsonify([dict(season) for season in seasons])


@app.route('/api/content/<int:content_id>/season/<int:season_number>/episodes')
def get_content_season_episodes(content_id, season_number):
    with get_db_connection() as conn:
        row = conn.execute('SELECT series_key FROM content_items WHERE id=?', (content_id,)).fetchone()
        if not row or not row['series_key']:
            return jsonify([])
        episodes = conn.execute(
            """SELECT * FROM content_items WHERE series_key=? AND COALESCE(season_number, 1)=?
               ORDER BY episode_number IS NULL ASC, episode_number ASC, COALESCE(episode_title,title) COLLATE NOCASE ASC, id ASC""",
            (row['series_key'], season_number),
        ).fetchall()
    result = []
    for index, row in enumerate(episodes, start=1):
        item = db_row_to_item(row)
        item['title'] = item.get('episode_title') or (
            f"الحلقة {item['episode_number']}" if item.get('episode_number') else f"الحلقة {index}"
        )
        item['episode_number'] = item.get('episode_number') or index
        result.append(item)
    return jsonify(result)

@app.route('/api/content', methods=['POST'])
@admin_required
def add_content():
    """رفع ملفات الوسائط ممنوع؛ أضف مجلداً محلياً من صفحة المكتبات."""
    return jsonify({
        'error': 'رفع الملفات معطّل. أضف مسار مجلد محلي من صفحة المكتبات ثم ابدأ الفحص.'
    }), 410

_SIDECAR_SUBTITLE_EXTENSIONS = {'.srt', '.vtt'}
_SUBTITLE_LANGUAGE_LABELS = {
    'ar': ('ar', 'العربية'), 'ara': ('ar', 'العربية'), 'arabic': ('ar', 'العربية'),
    'en': ('en', 'English'), 'eng': ('en', 'English'), 'english': ('en', 'English'),
    'fr': ('fr', 'Français'), 'de': ('de', 'Deutsch'), 'es': ('es', 'Español'),
    'it': ('it', 'Italiano'), 'ru': ('ru', 'Русский'), 'tr': ('tr', 'Türkçe'),
}


def _get_sidecar_subtitles(media_path: str) -> list[Path]:
    media = Path(media_path).resolve(strict=True)
    media_dir = media.parent
    prefix = media.stem.casefold()
    candidates = []
    try:
        for candidate in media_dir.iterdir():
            if candidate.suffix.casefold() not in _SIDECAR_SUBTITLE_EXTENSIONS:
                continue
            candidate_stem = candidate.stem.casefold()
            if candidate_stem != prefix and not any(candidate_stem.startswith(prefix + sep) for sep in ('.', '_', ' ', '-')):
                continue
            try:
                resolved = candidate.resolve(strict=True)
                if not resolved.is_file() or resolved.parent != media_dir or resolved.stat().st_size > 5 * 1024 * 1024:
                    continue
                if resolved.suffix.casefold() == '.vtt':
                    with resolved.open('rb') as subtitle_file:
                        signature = subtitle_file.read(9)
                    if signature.startswith(b'\xef\xbb\xbf'):
                        signature = signature[3:]
                    if not signature.startswith(b'WEBVTT'):
                        continue
                candidates.append(resolved)
            except OSError:
                continue
    except OSError:
        return []
    return sorted(candidates, key=lambda path: (path.stem.casefold() != prefix, path.name.casefold()))


def _subtitle_language(media_stem: str, subtitle_path: Path) -> tuple[str, str]:
    suffix = subtitle_path.stem[len(media_stem):].lstrip(' ._-')
    token = re.split(r'[._ -]', suffix, maxsplit=1)[0].casefold() if suffix else ''
    if token in _SUBTITLE_LANGUAGE_LABELS:
        return _SUBTITLE_LANGUAGE_LABELS[token]
    if re.fullmatch(r'[a-z]{2,3}(?:-[a-z]{2})?', token):
        return token, token.upper()
    return 'und', 'ترجمة'


@app.route('/api/content/<int:content_id>/subtitles')
def content_subtitles_api(content_id):
    """List subtitle sidecars for an indexed video without exposing arbitrary paths."""
    resolved = get_library_media_path(DB_PATH, content_id)
    if not resolved:
        return jsonify({'error': 'الملف غير موجود أو لم يعد ضمن مكتبة متاحة.'}), 404
    media_path, _mime = resolved
    if not os.path.isfile(media_path):
        return jsonify({'error': 'الملف غير متاح.'}), 404
    media = Path(media_path)
    tracks = []
    default_added = False
    for subtitle_path in _get_sidecar_subtitles(media_path):
        language, label = _subtitle_language(media.stem, subtitle_path)
        is_default = subtitle_path.stem.casefold() == media.stem.casefold() and not default_added
        default_added = default_added or is_default
        tracks.append({
            'url': f"/api/content/{content_id}/subtitles/{quote(subtitle_path.name, safe='')}",
            'label': label,
            'language': language,
            'default': is_default,
        })
    return jsonify(tracks)


@app.route('/api/content/<int:content_id>/subtitles/<path:subtitle_name>')
def serve_content_subtitle(content_id, subtitle_name):
    """Serve SRT/VTT sidecars as browser-readable WebVTT from the same media folder."""
    if '/' in subtitle_name or '\\' in subtitle_name or Path(subtitle_name).name != subtitle_name:
        return jsonify({'error': 'مسار الترجمة غير صالح.'}), 404
    resolved = get_library_media_path(DB_PATH, content_id)
    if not resolved:
        return jsonify({'error': 'الملف غير موجود أو لم يعد ضمن مكتبة متاحة.'}), 404
    media_path, _mime = resolved
    try:
        subtitle_path = next((path for path in _get_sidecar_subtitles(media_path) if path.name == subtitle_name), None)
        if subtitle_path is None or subtitle_path.stat().st_size > 5 * 1024 * 1024:
            return jsonify({'error': 'ملف الترجمة غير موجود أو يتجاوز الحجم المسموح.'}), 404
        raw = subtitle_path.read_bytes()
        text = None
        for encoding in ('utf-8-sig', 'cp1256', 'latin-1'):
            try:
                text = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            return jsonify({'error': 'تعذر قراءة ترميز ملف الترجمة.'}), 422
        text = text.replace('\r\n', '\n').replace('\r', '\n').lstrip('\ufeff')
        if subtitle_path.suffix.casefold() == '.srt':
            text = re.sub(r'(?m)\b(\d{2}:\d{2}:\d{2}),(\d{1,3})\b',
                          lambda match: match.group(1) + '.' + match.group(2).ljust(3, '0'), text)
            text = re.sub(r'(?m)^\d+\s*\n(?=\d{2}:\d{2}:\d{2}[,.]\d{1,3}\s*-->)', '', text)
        elif not text.startswith('WEBVTT'):
            return jsonify({'error': 'ملف WebVTT غير صالح.'}), 422
        payload = ('WEBVTT\n\n' + text if subtitle_path.suffix.casefold() == '.srt' else text).encode('utf-8')
        response = app.response_class(payload, mimetype='text/vtt')
        response.headers['Cache-Control'] = 'no-store'
        return response
    except OSError:
        return jsonify({'error': 'تعذر قراءة ملف الترجمة.'}), 404


@app.route('/api/content/<int:content_id>/playback')
def content_playback_api(content_id):
    """Inspect an indexed library video; follows the same library access boundary as /api/media."""
    try:
        resolved = get_library_media_path(DB_PATH, content_id)
        if not resolved:
            return jsonify({'error': 'الملف غير موجود أو لم يعد ضمن مكتبة متاحة.'}), 404
        media_path, _mime = resolved
        if not os.path.isfile(media_path):
            return jsonify({'error': 'الملف غير متاح.'}), 404
        ffprobe_path = _find_ffprobe()
        if not ffprobe_path:
            return jsonify({'error': 'أداة فحص الوسائط FFprobe غير متاحة.', 'code': 'ffprobe_unavailable'}), 503
        metadata = _probe_playback_metadata(media_path, ffprobe_path)
        return jsonify({
            'content_id': content_id,
            'metadata': metadata,
            'playback_candidate': _classify_smart_playback(metadata),
            'browser_check_required': True,
        })
    except TimeoutError:
        return jsonify({'error': 'انتهت مهلة فحص ملف الوسائط.', 'code': 'probe_timeout'}), 504
    except ValueError:
        return jsonify({'error': 'تعذر قراءة معلومات ملف الوسائط.', 'code': 'probe_failed'}), 422
    except FileNotFoundError:
        return jsonify({'error': 'أداة فحص الوسائط FFprobe غير متاحة.', 'code': 'ffprobe_unavailable'}), 503
    except (OSError, RuntimeError) as exc:
        logger.warning('Playback metadata inspection failed for content_id=%s (%s)', content_id, type(exc).__name__)
        return jsonify({'error': 'تعذر فحص ملف الوسائط.', 'code': 'probe_error'}), 500
    except Exception:
        logger.exception('Unexpected playback metadata API failure for content_id=%s', content_id)
        return jsonify({'error': 'حدث خطأ أثناء فحص ملف الوسائط.'}), 500


@app.route('/api/content/<int:content_id>/hls/start', methods=['POST'])
def content_hls_start_api(content_id):
    source = hls_service.get_source_path(content_id, DB_PATH)
    if not source:
        return jsonify({'status': 'unavailable', 'error': 'الملف غير متاح.'}), 404
    ready = hls_service.get_hls_status(content_id, db_path=DB_PATH)
    if ready['status'] == 'ready':
        return jsonify(ready)
    if not _ffmpeg_available():
        return jsonify({'status': 'failed', 'error': 'FFmpeg أو FFprobe المحلي غير متوفرين ضمن tools/ffmpeg/bin.', 'code': 'local_transcoder_unavailable'}), 503
    _cleanup_old_conversions()
    with _CONVERSION_JOBS_LOCK:
        existing = next((jid for jid, job in _CONVERSION_JOBS.items() if job['content_id'] == content_id and job['status'] in {'queued', 'running', 'canceling'}), None)
        if existing:
            return jsonify(_conversion_job_payload(existing))
        retry_after = _hls_start_retry_after(request.remote_addr)
        if retry_after is not None:
            return jsonify({'status': 'rate_limited', 'error': 'تم تجاوز عدد طلبات التحويل؛ أعد المحاولة بعد قليل.', 'retry_after': retry_after}), 429
        active_count = sum(job['status'] in {'queued', 'running', 'canceling'} for job in _CONVERSION_JOBS.values())
        if active_count >= 4:
            return jsonify({'status': 'busy', 'error': 'قائمة تحويلات HLS ممتلئة حاليًا؛ أعد المحاولة بعد اكتمال إحدى المهام.'}), 429
        job_id = secrets.token_urlsafe(18)
        now = datetime.now(timezone.utc).isoformat()
        _CONVERSION_JOBS[job_id] = {'content_id': content_id, 'status': 'queued', 'cancel_event': threading.Event(), 'done': False, 'progress': 0, 'started_at': now, 'updated_at': now, 'error': None, 'manifest_url': None}
        _CONVERSION_EXECUTOR.submit(_run_hls_conversion, job_id, content_id)
    return jsonify(_conversion_job_payload(job_id)), 202


@app.route('/api/content/<int:content_id>/hls/status/<job_id>')
def content_hls_job_status_api(content_id, job_id):
    payload = _conversion_job_payload(job_id)
    if payload.get('content_id') != content_id:
        return jsonify({'status': 'unavailable', 'job_id': job_id}), 404
    return jsonify(payload)


@app.route('/api/content/<int:content_id>/hls/cancel/<job_id>', methods=['POST'])
def content_hls_cancel_api(content_id, job_id):
    with _CONVERSION_JOBS_LOCK:
        job = _CONVERSION_JOBS.get(job_id)
        if not job or job['content_id'] != content_id:
            return jsonify({'status': 'unavailable', 'job_id': job_id}), 404
        if job['done']:
            return jsonify(_conversion_job_payload(job_id))
        job['status'] = 'canceling'
        job['cancel_event'].set()
        job['updated_at'] = datetime.now(timezone.utc).isoformat()
    return jsonify(_conversion_job_payload(job_id))


@app.route('/api/content/<int:content_id>/hls')
def content_hls_status_api(content_id):
    try:
        return jsonify(hls_service.get_hls_status(content_id, db_path=DB_PATH))
    except (OSError, ValueError) as exc:
        log_error(APP_HOME / 'logs', 'hls_status', exc)
        return jsonify({'status': 'unavailable', 'manifest_url': None}), 404

@app.route('/hls/<int:content_id>/<path:filename>')
def serve_hls_file(content_id, filename):
    try:
        status = hls_service.get_hls_status(content_id, db_path=DB_PATH)
        if status['status'] != 'ready':
            return jsonify({'error': 'حزمة HLS غير جاهزة.'}), 404
        source = hls_service.get_source_path(content_id, DB_PATH)
        if not source:
            return jsonify({'error': 'الملف غير متاح.'}), 404
        output = hls_service.get_output_dir(content_id, source, db_path=DB_PATH)
        if not output:
            return jsonify({'error': 'مجلد HLS غير متاح.'}), 404
        if '\\' in filename:
            return jsonify({'error': 'مسار HLS غير صالح.'}), 404
        parts = Path(filename).parts
        if len(parts) < 2 or parts[0] != output.name or any(part in {'', '.', '..'} for part in parts):
            return jsonify({'error': 'مفتاح إصدار HLS غير صالح.'}), 404
        relative_name = '/'.join(parts[1:])
        if Path(relative_name).suffix.casefold() not in {'.m3u8', '.ts'}:
            return jsonify({'error': 'نوع ملف HLS غير مسموح.'}), 404
        response = send_from_directory(output, relative_name, conditional=True)
        response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
        return response
    except (OSError, ValueError) as exc:
        log_error(APP_HOME / 'logs', 'hls_serve', exc)
        return jsonify({'error': 'تعذر تقديم ملف HLS.'}), 404

# === خدمة الملفات ===
@app.route('/api/media/<int:content_id>')
def serve_library_media(content_id):
    """بث ملف أصلي من مجلده بعد التأكد من بقائه داخل جذر المكتبة."""
    try:
        resolved = get_library_media_path(DB_PATH, content_id)
        if not resolved:
            return jsonify({'error': 'الملف غير موجود أو لم يعد ضمن مكتبة متاحة.'}), 404
        abs_path, mime = resolved
        download = request.args.get('download', '').lower() in {'1', 'true', 'yes'}
        return send_file(abs_path, mimetype=mime, conditional=True, as_attachment=download,
                         download_name=os.path.basename(abs_path), max_age=0)
    except (OSError, ValueError) as e:
        logger.warning(f"تعذر بث ملف المكتبة {content_id}: {e}")
        return jsonify({'error': 'تعذر قراءة الملف من القرص.'}), 404
    except Exception as e:
        logger.exception(f"خطأ أثناء بث ملف المكتبة {content_id}: {e}")
        return jsonify({'error': 'تعذر بث الملف.'}), 500


@app.route('/media/<path:filename>')
def serve_media(filename):
    try:
        media_root = os.path.realpath(MEDIA_FOLDER)
        abs_path = os.path.realpath(os.path.join(media_root, filename))
        if not is_within_root(abs_path, media_root) or not os.path.isfile(abs_path):
            return jsonify({'error': 'الملف غير موجود'}), 404
        mime, _ = mimetypes.guess_type(abs_path)
        mime = mime or 'application/octet-stream'
        download = request.args.get('download', '').lower() in {'1', 'true', 'yes'}
        return send_file(abs_path, mimetype=mime, conditional=True, as_attachment=download,
                         download_name=os.path.basename(abs_path), max_age=0)
    except Exception as e:
        logger.exception(f"Error in serve_media: {str(e)}")
        return jsonify({'error': 'Internal server error'}), 500

@app.route('/posters/<path:filename>')
def serve_poster(filename):
    try:
        response = send_from_directory(POSTERS_FOLDER, filename, conditional=True, max_age=86400)
        response.headers['Cache-Control'] = 'public, max-age=86400, stale-while-revalidate=604800'
        return response
    except Exception as e:
        logger.error(f"Error serving poster {filename}: {str(e)}")
        return jsonify({'error': 'Poster not found'}), 404

@app.route('/favicon.ico')
def favicon():
    logo_path = APP_HOME / 'data' / 'branding' / 'logo.png'
    if not logo_path.is_file():
        logo_path = Path(app.static_folder) / 'img' / 'logo.png'
    if os.path.isfile(logo_path):
        return send_file(logo_path, mimetype='image/png', max_age=0, conditional=True)
    static_dir = os.path.join(app.root_path, 'static')
    favicon_ico = os.path.join(static_dir, 'favicon.ico')
    favicon_svg = os.path.join(static_dir, 'favicon.svg')
    if os.path.exists(favicon_ico):
        return send_file(favicon_ico, mimetype='image/x-icon', max_age=0)
    if os.path.exists(favicon_svg):
        return send_file(favicon_svg, mimetype='image/svg+xml', max_age=0)
    return '', 204
# === صفحات العرض ===
@app.route('/')
def index():
    """الصفحة الرئيسية"""
    try:
        categories = load_data(CATEGORIES_FILE)
        main_categories = [c for c in categories if c.get('parent_id') is None]

        # جلب أحدث المحتوى للعرض في الصفحة الرئيسية
        latest_content = []
        with get_db_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM content_items ORDER BY COALESCE(added_at, uploaded_at) DESC LIMIT 12"
            ).fetchall()
            latest_content = [db_row_to_item(r) for r in rows]

        logger.info(f"الصفحة الرئيسية: {len(main_categories)} تصنيف رئيسي، {len(latest_content)} محتوى")
        return render_template('index.html',
                             categories=categories,
                             main_categories=main_categories,
                             latest_content=latest_content)
    except Exception as e:
        logger.error(f"Error in index: {str(e)}")
        return render_template('index.html', categories=[], main_categories=[], latest_content=[])

@app.route('/login', methods=['GET', 'POST'])
def login():
    """Login page"""
    if request.method == 'POST':
        username = str(request.form.get('username') or '').strip()
        password = str(request.form.get('password') or '')
        key = _client_key()
        now = time.monotonic()
        with LOGIN_ATTEMPT_LOCK:
            record = LOGIN_ATTEMPTS.get(key)
            if record and record.get('locked_until', 0) > now:
                remaining = int(record['locked_until'] - now)
                logger.warning('Temporarily blocked login attempt for key %s', key)
                return render_template('login.html', error=f'Too many attempts; try again after {max(1, remaining // 60)} minutes.'), 429
            if record and (record.get('locked_until', 0) or now - record.get('window_started', now) >= LOGIN_LOCKOUT_SECONDS):
                LOGIN_ATTEMPTS.pop(key, None)
                record = None
            s = load_settings()
            valid = username == s.get('admin_username') and check_password_hash(s.get('admin_password_hash', ''), password)
            if valid:
                LOGIN_ATTEMPTS.pop(key, None)
                session.clear()
                session.permanent = True
                session['logged_in'] = True
                session['username'] = username
                session['_csrf_token'] = secrets.token_urlsafe(32)
                logger.info(f"User logged in: {username}")
                return redirect('/admin')
            record = record or {'failures': 0, 'locked_until': 0, 'window_started': now}
            record['failures'] = record.get('failures', 0) + 1
            if record['failures'] >= LOGIN_MAX_FAILURES:
                record['locked_until'] = now + LOGIN_LOCKOUT_SECONDS
            LOGIN_ATTEMPTS[key] = record
        logger.warning(f"Failed login attempt for user: {username}")
        return render_template('login.html', error='Login failed')
    return render_template('login.html')

@app.route('/logout', methods=['POST'])
def logout():
    """تسجيل الخروج"""
    username = session.get('username', 'مجهول')
    session.clear()
    logger.info(f"تم تسجيل خروج المستخدم: {username}")
    return redirect('/')


@app.route('/api/whoami')
def whoami():
    if not session.get('logged_in'):
        return jsonify({'authenticated': False}), 401
    return jsonify({'authenticated': True, 'username': load_settings().get('admin_username', 'admin')})

@app.route('/admin')
@admin_required
def admin_dashboard():
    """لوحة خادم وسائط محلية متوافقة مع إمكانات التطبيق الفعلية."""
    response = app.make_response(render_template('admin.html'))
    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, private'
    return response


@app.route('/libraries')
@admin_required
def libraries_page():
    return render_template('libraries.html', categories=load_data(CATEGORIES_FILE))


def _library_json(row):
    return {
        'id': row['id'], 'name': row['name'], 'root': row['root'],
        'media_type': row['media_type'], 'subcategory_id': row['subcategory_id'],
        'enabled': bool(row['enabled']), 'available': os.path.isdir(row['root']),
        'last_scanned_at': row['last_scanned_at'], 'item_count': row['item_count'],
    }


@app.route('/api/libraries', methods=['GET', 'POST'])
@admin_required
def api_libraries():
    if request.method == 'GET':
        with get_db_connection() as conn:
            rows = conn.execute('SELECT * FROM libraries ORDER BY id DESC').fetchall()
        return jsonify([_library_json(row) for row in rows])

    data = request.get_json(silent=True) or {}
    name = str(data.get('name') or '').strip()
    media_type = str(data.get('media_type') or '').strip()
    if not name or len(name) > 100:
        return jsonify({'error': 'اسم المكتبة مطلوب (حتى 100 حرف).'}), 400
    if media_type not in {'أفلام', 'مسلسلات', 'مسلسلات الكرتون', 'أنمي', 'صوتيات', 'القرآن الكريم', 'كتب', 'صور', 'كل الوسائط'}:
        return jsonify({'error': 'اختر نوع مكتبة صحيحاً.'}), 400
    try:
        root = normalize_existing_root(data.get('root'))
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    subcategory_id = data.get('subcategory_id')
    if subcategory_id in ('', None):
        subcategory_id = None
    else:
        try:
            subcategory_id = int(subcategory_id)
        except (ValueError, TypeError):
            return jsonify({'error': 'القسم المحدد غير صالح.'}), 400
        valid_ids = {int(cat['id']) for cat in load_data(CATEGORIES_FILE)}
        if subcategory_id not in valid_ids:
            return jsonify({'error': 'القسم المحدد غير موجود.'}), 400
    if subcategory_id is None and media_type in {'القرآن الكريم', 'مسلسلات الكرتون'}:
        wanted_names = {'القرآن الكريم', 'قرآن كريم', 'القران الكريم'} if media_type == 'القرآن الكريم' else {'مسلسلات الكرتون', 'مسلسلات كرتون'}
        target = next((category for category in load_data(CATEGORIES_FILE)
                       if isinstance(category, dict) and str(category.get('name') or '').strip() in wanted_names), None)
        if target:
            try:
                subcategory_id = int(target['id'])
            except (KeyError, TypeError, ValueError):
                subcategory_id = None
    try:
        with get_db_connection() as conn:
            cursor = conn.execute(
                'INSERT INTO libraries(name, root, media_type, subcategory_id, created_at) VALUES(?,?,?,?,?)',
                (name, root, media_type, subcategory_id, datetime.now().isoformat(timespec='seconds')),
            )
            row = conn.execute('SELECT * FROM libraries WHERE id=?', (cursor.lastrowid,)).fetchone()
            conn.commit()
        return jsonify(_library_json(row)), 201
    except sqlite3.IntegrityError:
        return jsonify({'error': 'هذا المسار مسجل مسبقاً كمكتبة.'}), 409


@app.route('/api/libraries/<int:library_id>/scan', methods=['POST'])
@admin_required
def start_library_scan(library_id):
    data = request.get_json(silent=True) or {}
    refresh_tmdb = bool(data.get('refresh_tmdb'))
    tmdb_api_key, tmdb_bearer = get_tmdb_credentials()
    if refresh_tmdb and not (tmdb_api_key or tmdb_bearer):
        return jsonify({'error': 'أضف مفتاح TMDb من إعدادات الخادم قبل تحديث بيانات العناصر.'}), 400
    with get_db_connection() as conn:
        library = conn.execute('SELECT id, root FROM libraries WHERE id=?', (library_id,)).fetchone()
    if not library:
        return jsonify({'error': 'المكتبة غير موجودة.'}), 404
    if not os.path.isdir(library['root']):
        return jsonify({'error': 'المجلد غير متاح على جهاز الخادم. تحقق من القرص والصلاحيات.'}), 400
    with DB_RESTORE_CONDITION:
        if DB_RESTORE_IN_PROGRESS:
            return jsonify({'error': 'تجري استعادة قاعدة البيانات؛ أعد المحاولة بعد اكتمالها.'}), 503
        with SCAN_JOBS_LOCK:
            current = SCAN_JOBS.get(library_id)
            if current and current.get('status') == 'running':
                return jsonify({'error': 'يوجد فحص جارٍ لهذه المكتبة.', 'scan': current}), 409
            job_id = uuid.uuid4().hex
            SCAN_JOBS[library_id] = {'job_id': job_id, 'status': 'running', 'phase': 'starting', 'found': 0, 'processed': 0}

    def run_scan():
        def update(state):
            with SCAN_JOBS_LOCK:
                if SCAN_JOBS.get(library_id, {}).get('job_id') == job_id:
                    SCAN_JOBS[library_id] = {'job_id': job_id, **state}
        try:
            result = scan_library(DB_PATH, library_id, progress=update, tmdb_api_key=tmdb_api_key,
                                  tmdb_bearer=tmdb_bearer, posters_dir=POSTERS_FOLDER,
                                  refresh_tmdb=refresh_tmdb)
            backup_state = _backup_after_content_scan(result)
            if backup_state:
                update({**result, **backup_state})
        except Exception as exc:
            logger.exception('فشل فحص المكتبة %s', library_id)
            update({'status': 'failed', 'phase': 'error', 'error': str(exc)})

    threading.Thread(target=run_scan, name=f'library-scan-{library_id}', daemon=True).start()
    return jsonify({'job_id': job_id, 'status': 'running'}), 202


@app.route('/api/libraries/<int:library_id>/scan-status')
@admin_required
def library_scan_status(library_id):
    with SCAN_JOBS_LOCK:
        scan = SCAN_JOBS.get(library_id)
    return jsonify(scan or {'status': 'idle', 'found': 0, 'processed': 0})


@app.route('/api/libraries/<int:library_id>/sync-sidecars', methods=['POST'])
@admin_required
def sync_library_sidecars_api(library_id):
    """Update optional JSON/poster sidecars without scanning or changing SQLite."""
    with get_db_connection() as conn:
        library = conn.execute('SELECT id,root,enabled FROM libraries WHERE id=?', (library_id,)).fetchone()
    if not library:
        return jsonify({'error': 'المكتبة غير موجودة.'}), 404
    if not library['enabled'] or not os.path.isdir(library['root']):
        return jsonify({'error': 'المكتبة غير مفعّلة أو مسارها غير متاح.'}), 400
    try:
        from media_metadata_service import sync_library_sidecars
        result = sync_library_sidecars(DB_PATH, library_id, posters_dir=POSTERS_FOLDER)
    except Exception as exc:
        logger.exception('تعذرت مزامنة البيانات الجانبية للمكتبة %s', library_id)
        return jsonify({'error': f'تعذرت مزامنة البيانات الجانبية: {exc}'}), 500
    status_code = 500 if result.get('status') == 'failed' else 200
    return jsonify({'ok': result.get('status') != 'failed', 'sidecar_sync': result}), status_code


@app.route('/api/libraries/<int:library_id>', methods=['DELETE'])
@admin_required
def delete_library(library_id):
    """حذف سجل المكتبة وفهرسها فقط؛ لا يحذف أي ملف من القرص."""
    with SCAN_JOBS_LOCK:
        if SCAN_JOBS.get(library_id, {}).get('status') == 'running':
            return jsonify({'error': 'لا يمكن إزالة المكتبة أثناء فحصها.'}), 409
    with get_db_connection() as conn:
        exists = conn.execute('SELECT id FROM libraries WHERE id=?', (library_id,)).fetchone()
        if not exists:
            return jsonify({'error': 'المكتبة غير موجودة.'}), 404
        conn.execute('DELETE FROM content_items WHERE library_id=?', (library_id,))
        conn.execute('DELETE FROM libraries WHERE id=?', (library_id,))
        conn.commit()
    return jsonify({'success': True, 'message': 'حُذفت بيانات الفهرس فقط، ولم تُحذف ملفات القرص.'})

@app.route('/watch/<int:content_id>')
def watch_page(content_id):
    """صفحة مشاهدة الفيديو"""
    logger.info(f"زيارة صفحة مشاهدة المحتوى: {content_id}")
    return render_template('watch.html', key=content_id)

@app.route('/read/<int:content_id>')
def read_page(content_id):
    """صفحة القراءة"""
    logger.info(f"زيارة صفحة قراءة المحتوى: {content_id}")
    return render_template('read.html', key=content_id)

@app.route('/listen/<int:content_id>')
def listen_page(content_id):
    """صفحة الاستماع"""
    logger.info(f"زيارة صفحة استماع للمحتوى: {content_id}")
    return render_template('listen.html', key=content_id)

@app.route('/details/<int:content_id>')
def details_page(content_id):
    """صفحة التفاصيل"""
    logger.info(f"زيارة صفحة تفاصيل المحتوى: {content_id}")
    return render_template('details.html', key=content_id, now=datetime.now())


@app.route('/actor')
def actor_page():
    return render_template('actor.html')


@app.route('/latest')
def latest_page():
    return render_template(
        'catalog.html',
        catalog_title='أحدث الإضافات',
        catalog_description='أحدث الأفلام والعناصر والمسلسلات المضافة، مع إظهار كل مسلسل مرة واحدة.',
        catalog_api='/api/content?sort_by=latest&limit=200',
    )
@app.route('/football/competitions')
def football_competitions_page():
    return render_template('football.html')
@app.route('/football')
def football_catalog_page():
    return render_template('football_schedule.html')
@app.route('/football/<slug>')
def football_league_page(slug):
    if not _SOCCER_SLUG_RE.fullmatch(slug):
        return 'البطولة غير صالحة.', 404
    return render_template('football_league.html', league_slug=slug)


@app.route('/live')
def live_page():
    return render_template('football_schedule.html', embedded=request.args.get('embed') == '1')
@app.route('/watch-live')
def watch_live_page():
    return render_template('live.html')
@app.route('/sports-news')
def sports_news_page():
    return render_template('sports_news.html')
@app.route('/api/sports-news')
def public_sports_news():
    payload, status = get_sports_news(force_refresh=request.args.get('refresh') == '1')
    response = jsonify(payload)
    response.status_code = status
    response.headers['Cache-Control'] = 'no-store'
    return response
@app.route('/football/tables')
def football_tables_page():
    """صفحة ترتيب الفرق والهدافون المستقلة (نُقلت من صفحة البث)."""
    return render_template('football_tables.html')


@app.route('/api/live/config')
def public_live_config():
    settings = load_settings()
    channels = settings.get('live_channels')
    if not isinstance(channels, list):
        channels = LIVE_DEFAULT_CHANNELS
    # Let the page paint the channel list immediately, without waiting for
    # potentially slower fixture-provider work performed for the full config.
    if request.args.get('channels_only') == '1':
        response = jsonify({'channels': channels})
        response.headers['Cache-Control'] = 'no-store'
        return response
    force_refresh = request.args.get('refresh') == '1'
    if force_refresh:
        with _FOOTBALL_CACHE_LOCK:
            _FOOTBALL_CACHE['at'] = 0.0
        with _OPENFOOTBALL_CACHE_LOCK:
            _OPENFOOTBALL_CACHE['at'] = 0.0
        with _API_FOOTBALL_CACHE_LOCK:
            _API_FOOTBALL_CACHE['at'] = 0.0
    payload = _build_live_matches_payload(settings, force=force_refresh)
    response = jsonify({
        'channels': channels,
        'matches': payload['matches'],
        'match_source': payload['match_source'],
        'updated_at': payload['updated_at'],
        'source_status': payload['source_status'],
        'sources': payload['source_status'],
    })
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.route('/api/football/meta')
def soccer_api_meta():
    payload, status = _soccer_proxy_get('meta')
    if status != 200:
        return _soccer_json_response(payload, status)
    result = dict(payload) if isinstance(payload, dict) else {'data': payload}
    result['source'] = 'worldcup26'
    return _soccer_json_response(result)


_SPORTAPI_LEAGUE_ALIAS_IDS = {}
_SPORTAPI_LEAGUE_ALIAS_LOCK = threading.RLock()


def _soccer_league_identity(item):
    country_key = str(item.get('country') or item.get('countryAr') or item.get('geo') or '').strip().casefold()
    country_aliases = {
        'egypt': 'eg', 'egyptian': 'eg', 'مصر': 'eg', 'saudi arabia': 'sa', 'ksa': 'sa', 'السعودية': 'sa',
        'united arab emirates': 'ae', 'uae': 'ae', 'الإمارات': 'ae', 'morocco': 'ma', 'المغرب': 'ma',
        'algeria': 'dz', 'الجزائر': 'dz', 'tunisia': 'tn', 'تونس': 'tn', 'qatar': 'qa', 'قطر': 'qa',
    }
    country_key = country_aliases.get(country_key, country_key.split('-', 1)[0])
    name_key = re.sub(r'\s+', ' ', str(item.get('name') or item.get('title') or item.get('nameAr') or '').strip().casefold())
    name_key = re.sub(r'[^\w\u0600-\u06ff]+', ' ', name_key).strip()
    name_aliases = {
        'egyptian premier league': 'egyptian league', 'egyptian pro league': 'egyptian league',
        'saudi professional league': 'saudi pro league', 'saudi pro league': 'saudi pro league',
        'uae pro league': 'uae league', 'united arab emirates pro league': 'uae league',
        'moroccan botola': 'botola pro', 'botola pro': 'botola pro',
        'caf champions league': 'caf champions league', "caf women's champions league": 'caf women champions league',
        'caf women champions league': 'caf women champions league',
    }
    name_key = name_aliases.get(name_key, name_key)
    if 'premier league' in name_key and country_key not in {'eg'}:
        name_key = 'premier league'
    if 'la liga' in name_key or 'laliga' in name_key:
        name_key = 'la liga'
    return country_key, name_key


def _sportapi_league_id_for_slug(slug):
    match = re.fullmatch(r'sportapi-(\d+)', str(slug or '').strip().lower())
    if match:
        return int(match.group(1))
    with _SPORTAPI_LEAGUE_ALIAS_LOCK:
        return _SPORTAPI_LEAGUE_ALIAS_IDS.get(str(slug or '').strip())


@app.route('/api/football/leagues')
def soccer_api_leagues():
    kind = str(request.args.get('kind') or 'all').strip().lower()
    if kind not in {'club', 'international', 'all'}:
        return _soccer_json_response({'error': 'قيمة kind يجب أن تكون club أو international أو all.'}, 400)
    available = str(request.args.get('available') or 'true').strip().lower()
    if available not in {'true', 'false'}:
        return _soccer_json_response({'error': 'قيمة available يجب أن تكون true أو false.'}, 400)
    params = {'kind': kind, 'available': available}
    force = request.args.get('refresh') == '1'
    payload, status = _soccer_proxy_get('leagues', params, force=force)
    leagues = _soccer_leagues_from_payload(payload) if status == 200 else []
    for item in leagues:
        item.setdefault('provider', 'worldcup26')
    io_leagues, io_meta, io_status = _footballdata_io_leagues(load_settings(), force=force)
    sport_leagues, sport_status, sport_meta = sportapi_service.get_leagues(force=force)
    by_identity = {}
    for item in leagues:
        by_identity[_soccer_league_identity(item)] = item
    for item in io_leagues:
        if kind != 'all' and item.get('kind') != kind:
            continue
        identity = _soccer_league_identity(item)
        if identity in by_identity:
            current = by_identity[identity]
            current.setdefault('providers', ['worldcup26'])
            if 'footballdata.io' not in current['providers']:
                current['providers'].append('footballdata.io')
            current.setdefault('sportapi_id', item.get('sportapi_id'))
            continue
        item.setdefault('providers', ['footballdata.io'])
        by_identity[identity] = item
        leagues.append(item)
    for item in sport_leagues:
        if kind != 'all' and item.get('kind') != kind:
            continue
        identity = _soccer_league_identity(item)
        current = by_identity.get(identity)
        if current:
            current.setdefault('sportapi_id', item.get('sportapi_id'))
            current['sportapi_has_fixtures'] = bool(item.get('has_fixtures'))
            current['sportapi_has_standings'] = bool(item.get('has_standings'))
            current['is_arabic'] = bool(current.get('is_arabic') or item.get('is_arabic'))
            current['is_african'] = bool(current.get('is_african') or item.get('is_african'))
            if not current.get('countryAr') or current.get('countryAr') == current.get('country'):
                current['countryAr'] = item.get('countryAr') or current.get('countryAr')
            if item.get('nameAr') and (not current.get('nameAr') or current.get('nameAr') == current.get('name')):
                current['nameAr'] = item.get('nameAr')
            if not current.get('kind'):
                current['kind'] = item.get('kind')
            current['hasCoverage'] = bool(current.get('hasCoverage') or item.get('hasCoverage'))
            current.setdefault('providers', [current.get('provider') or 'worldcup26'])
            if 'sportapi.ai' not in current['providers']:
                current['providers'].append('sportapi.ai')
            slug = str(current.get('slug') or '')
            if slug:
                with _SPORTAPI_LEAGUE_ALIAS_LOCK:
                    _SPORTAPI_LEAGUE_ALIAS_IDS[slug] = int(item['sportapi_id'])
        else:
            item.setdefault('providers', ['sportapi.ai'])
            by_identity[identity] = item
            leagues.append(item)
            with _SPORTAPI_LEAGUE_ALIAS_LOCK:
                _SPORTAPI_LEAGUE_ALIAS_IDS[str(item.get('slug') or '')] = int(item['sportapi_id'])
    if available == 'true':
        leagues = [item for item in leagues if item.get('hasCoverage') or item.get('sportapi_has_fixtures') or item.get('sportapi_has_standings') or item.get('available')]
    if status != 200 and io_status != 200 and sport_status != 200:
        return _soccer_json_response(payload, status)
    search_text = str(request.args.get('q') or '').strip().casefold()
    country = str(request.args.get('country') or '').strip().casefold()
    if search_text:
        leagues = [item for item in leagues if search_text in ' '.join(str(item.get(key) or '') for key in ('name', 'nameAr', 'country', 'slug')).casefold()]
    if country:
        leagues = [item for item in leagues if country in str(item.get('country') or '').casefold()]
    meta = payload.get('meta', {}) if isinstance(payload, dict) and isinstance(payload.get('meta'), dict) else {}
    if io_meta:
        meta['footballdata_io'] = {key: io_meta.get(key) for key in ('plan', 'league_limit', 'requests_limit', 'requests_remaining', 'coverage_note') if io_meta.get(key) is not None}
    meta['sportapi_ai'] = {key: sport_meta.get(key) for key in ('configured', 'cached', 'stale', 'count', 'remaining', 'month_remaining', 'error_code') if sport_meta.get(key) is not None}
    active_sources = []
    if status == 200: active_sources.append('worldcup26')
    if io_status == 200: active_sources.append('footballdata.io')
    if sport_status == 200 and sport_meta.get('configured'): active_sources.append('sportapi.ai')
    source = '+'.join(active_sources) or 'football-data'
    return _soccer_json_response({'meta': meta, 'count': len(leagues), 'leagues': leagues, 'source': source, 'fetched_at': yemen_now().isoformat()})


def _football_fixture_rows(payload):
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    for key in ('matches', 'events', 'fixtures', 'items'):
        if isinstance(payload.get(key), list):
            return [item for item in payload[key] if isinstance(item, dict)]
    data = payload.get('data')
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    return []


def _fixture_team_name(item, side):
    for key in (side, f'{side}_team', f'{side}Team'):
        value = item.get(key)
        if isinstance(value, dict):
            value = value.get('displayNameAr') or value.get('nameAr') or value.get('displayName') or value.get('name') or value.get('short_name')
        if value:
            return re.sub(r'\s+', ' ', _arabic_club(str(value).strip())).casefold()
    competitors = (item.get('competitions') or [{}])[0].get('competitors', []) if item.get('competitions') else []
    home_away = 'home' if side == 'home' else 'away'
    for competitor in competitors:
        if competitor.get('homeAway') == home_away:
            team = competitor.get('team') or {}
            return re.sub(r'\s+', ' ', _arabic_club(str(team.get('displayName') or team.get('name') or '').strip())).casefold()
    return ''


def _fixture_match_identity(item):
    home, away = _fixture_team_name(item, 'home'), _fixture_team_name(item, 'away')
    if not home or not away:
        return str(item.get('id') or item.get('eventId') or uuid.uuid4())
    raw_time = item.get('kickoff_utc') or item.get('utcDate') or item.get('date') or item.get('datetime') or item.get('day') or ''
    try:
        moment = datetime.fromisoformat(str(raw_time).replace('Z', '+00:00'))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=yemen_tzinfo())
        day = to_yemen(moment).date().isoformat()
    except (TypeError, ValueError):
        day = str(item.get('localDate') or item.get('day') or raw_time)[:10]
    return day, home, away


def _merge_fixture_rows(primary, additional):
    merged = {}
    for item in primary + additional:
        if not isinstance(item, dict):
            continue
        key = _fixture_match_identity(item)
        if key not in merged:
            merged[key] = dict(item)
            continue
        current = merged[key]
        for field, value in item.items():
            if value is None or value == '':
                continue
            if field not in current or current[field] in (None, ''):
                current[field] = value
        for field in ('homeScore', 'awayScore', 'home_score', 'away_score', 'status', 'minute', 'homeLogo', 'awayLogo'):
            value = item.get(field)
            if value not in (None, '') and (current.get(field) in (None, '') or field in ('status', 'minute')):
                current[field] = value
        sources = set(current.get('providers') or []) | set(item.get('providers') or [])
        if item.get('data_source'):
            sources.add(item['data_source'])
        if sources:
            current['providers'] = sorted(sources)
    return list(merged.values())


def _merge_sportapi_fixtures(slug, payload, status, params=None, force=False):
    sportapi_id = _sportapi_league_id_for_slug(slug)
    if not sportapi_id:
        return payload, status
    params = params or {}
    from_raw = params.get('from') or params.get('dates')
    to_raw = params.get('to') or from_raw
    from_date = _soccer_fixture_date(from_raw) if from_raw else yemen_now().strftime('%Y%m%d')
    to_date = _soccer_fixture_date(to_raw) if to_raw else from_date
    if not from_date or not to_date:
        return payload, status
    try:
        first = datetime.strptime(from_date, '%Y%m%d').date()
        last = datetime.strptime(to_date, '%Y%m%d').date()
    except ValueError:
        return payload, status
    if last < first:
        first, last = last, first
    days = min((last - first).days + 1, 15)
    sport_rows, sport_meta = [], {}
    for offset in range(days):
        current_day = first + timedelta(days=offset)
        rows, sport_status, sport_meta = sportapi_service.league_rows_for_day(
            sportapi_id, current_day.isoformat(), force=force
        )
        if sport_status == 200:
            sport_rows.extend(rows)
    status_filter = str(params.get('status') or 'all').lower()
    if status_filter != 'all':
        live_codes = {'LIVE'}
        finished_codes = {'FT', 'AET', 'PENS'}
        def include_match(row):
            code = str(row.get('status') or '').upper()
            if status_filter == 'live': return code in live_codes
            if status_filter == 'finished': return code in finished_codes
            if status_filter == 'scheduled': return code not in live_codes | finished_codes | {'POSTPONED', 'CANCELLED', 'SUSPENDED'}
            return True
        sport_rows = [row for row in sport_rows if include_match(row)]
    current_rows = _football_fixture_rows(payload)
    combined = _merge_fixture_rows(current_rows, sport_rows)
    result = dict(payload) if isinstance(payload, dict) else {}
    result['matches'] = combined
    result['events'] = combined
    providers = set()
    if current_rows:
        providers.update(str(item.get('data_source') or item.get('provider') or 'existing-source') for item in current_rows)
    if sport_rows:
        providers.add('sportapi.ai')
    result['source'] = '+'.join(sorted(providers)) or (result.get('source') or 'sportapi.ai')
    result['sportapi_ai'] = {key: sport_meta.get(key) for key in ('cached', 'stale', 'remaining', 'month_remaining', 'error_code') if sport_meta.get(key) is not None}
    result['fetched_at'] = yemen_now().isoformat()
    if status != 200 and sport_rows:
        status = 200
    return result, status


@app.route('/api/football/fixtures/date/<match_date>')
def soccer_api_all_fixtures_date(match_date):
    normalized = _soccer_fixture_date(match_date)
    if not normalized:
        return _soccer_json_response({'error': 'التاريخ يجب أن يكون YYYY-MM-DD أو YYYYMMDD.'}, 400)
    try:
        parsed_date = datetime.strptime(normalized, '%Y%m%d').date()
    except ValueError:
        return _soccer_json_response({'error': 'تاريخ غير صالح.'}, 400)
    force = request.args.get('refresh') == '1'
    sport_rows, sport_status, sport_meta = sportapi_service.get_fixtures(parsed_date.isoformat(), force=force)
    legacy_rows = []
    legacy_sources = []
    if parsed_date == yemen_now().date():
        try:
            legacy_payload = _build_live_matches_payload(load_settings(), force=force)
            legacy_rows = [item for item in legacy_payload.get('matches', []) if str(item.get('day') or item.get('localDate') or '')[:10] == parsed_date.isoformat()]
            legacy_sources = sorted({str(item.get('data_source') or item.get('provider') or 'football-data') for item in legacy_rows})
        except Exception as error:
            logger.warning('Existing football providers failed for daily fixture merge (%s)', type(error).__name__)
    combined = _merge_fixture_rows(legacy_rows, sport_rows)
    if sport_status != 200 and not legacy_rows:
        return _soccer_json_response({'error': 'تعذر جلب مباريات هذا التاريخ من المصادر المتصلة.', 'configured': sportapi_service.configured(), 'source': '+'.join(legacy_sources)}, sport_status)
    response = {
        'success': True,
        'matches': combined,
        'events': combined,
        'date': parsed_date.isoformat(),
        'source': '+'.join(sorted(set(legacy_sources + (['sportapi.ai'] if sport_status == 200 and sportapi_service.configured() else [])))) or 'football-data',
        'sources': legacy_sources + (['sportapi.ai'] if sport_status == 200 and sportapi_service.configured() else []),
        'sportapi_ai': {key: sport_meta.get(key) for key in ('configured', 'cached', 'stale', 'remaining', 'month_remaining', 'error_code') if sport_meta.get(key) is not None},
        'fetched_at': yemen_now().isoformat(),
    }
    return _soccer_json_response(response)


@app.route('/api/football/today')
def soccer_api_today():
    slug = str(request.args.get('league') or '').strip()
    if not _SOCCER_SLUG_RE.fullmatch(slug):
        return _soccer_json_response({'error': 'حدد slug صحيحًا للدوري في league.'}, 400)
    today = yemen_now().date()
    day = today.strftime('%Y%m%d')
    params = {'from': day, 'to': day, 'status': 'all', 'page': '1', 'limit': '200'}
    if _footballdata_io_slug_id(slug) is not None:
        payload, status = _footballdata_io_fixture_payload(slug, params, load_settings(), force=request.args.get('refresh') == '1')
    else:
        payload, status = _soccer_fixtures_payload(slug, params, force=request.args.get('refresh') == '1')
    payload, status = _merge_sportapi_fixtures(slug, payload, status, params, force=request.args.get('refresh') == '1')
    return _soccer_json_response(payload, status)


@app.route('/api/football/<slug>/fixtures')
def soccer_api_fixtures(slug):
    if not _SOCCER_SLUG_RE.fullmatch(slug):
        return _soccer_json_response({'error': 'رمز البطولة غير صالح.'}, 400)
    params = {}
    for name in ('from', 'to'):
        raw = request.args.get(name)
        if raw:
            value = _soccer_fixture_date(raw)
            if not value:
                return _soccer_json_response({'error': f'تاريخ {name} يجب أن يكون YYYYMMDD أو YYYY-MM-DD.'}, 400)
            params[name] = value
    status_filter = str(request.args.get('status') or 'all').strip().lower()
    if status_filter not in {'all', 'scheduled', 'live', 'finished'}:
        return _soccer_json_response({'error': 'حالة المباريات يجب أن تكون all أو scheduled أو live أو finished.'}, 400)
    params['status'] = status_filter
    for name, default, maximum in (('page', 1, 10000), ('limit', 100, 200)):
        try:
            value = int(request.args.get(name, default))
        except (TypeError, ValueError):
            return _soccer_json_response({'error': f'قيمة {name} يجب أن تكون رقمًا صحيحًا.'}, 400)
        if value < 1 or value > maximum:
            return _soccer_json_response({'error': f'قيمة {name} خارج الحدود المسموحة.'}, 400)
        params[name] = value
    if _footballdata_io_slug_id(slug) is not None:
        payload, result_status = _footballdata_io_fixture_payload(slug, params, load_settings(), force=request.args.get('refresh') == '1')
    else:
        payload, result_status = _soccer_fixtures_payload(slug, params, force=request.args.get('refresh') == '1')
    payload, result_status = _merge_sportapi_fixtures(slug, payload, result_status, params, force=request.args.get('refresh') == '1')
    return _soccer_json_response(payload, result_status)


@app.route('/api/football/<slug>/scoreboard')
def soccer_api_scoreboard(slug):
    if not _SOCCER_SLUG_RE.fullmatch(slug):
        return _soccer_json_response({'error': 'رمز البطولة غير صالح.'}, 400)
    date = _soccer_fixture_date(request.args.get('dates') or yemen_now().strftime('%Y%m%d'))
    if not date:
        return _soccer_json_response({'error': 'dates يجب أن يكون YYYYMMDD أو YYYY-MM-DD.'}, 400)
    if _footballdata_io_slug_id(slug) is not None:
        payload, status = _footballdata_io_fixture_payload(slug, {'from': date, 'to': date, 'status': 'all', 'page': 1, 'limit': 100}, load_settings(), force=request.args.get('refresh') == '1')
        return _soccer_json_response(payload, status)
    payload, status = _soccer_proxy_get(f'{slug}/scoreboard', {'dates': date}, force=request.args.get('refresh') == '1')
    return _soccer_json_response(payload, status)


@app.route('/api/football/<slug>/standings')
def soccer_api_standings(slug):
    if not _SOCCER_SLUG_RE.fullmatch(slug):
        return _soccer_json_response({'error': 'رمز البطولة غير صالح.'}, 400)
    params = {}
    season = str(request.args.get('season') or '').strip()
    if season:
        if not re.fullmatch(r'\d{4}', season):
            return _soccer_json_response({'error': 'الموسم يجب أن يكون سنة من أربعة أرقام.'}, 400)
        params['season'] = season
    if _footballdata_io_slug_id(slug) is not None:
        payload, status = _footballdata_io_standings_payload(slug, load_settings(), force=request.args.get('refresh') == '1')
    else:
        payload, status = _soccer_proxy_get(f'{slug}/standings', params, force=request.args.get('refresh') == '1')
    if status == 200:
        payload = _soccer_localize_team_data(payload)
    sportapi_id = _sportapi_league_id_for_slug(slug)
    sport_meta = {}
    if sportapi_id:
        sport_payload, sport_status, sport_meta = sportapi_service.get_standings(sportapi_id, force=request.args.get('refresh') == '1')
        if sport_status == 200:
            result = dict(payload) if isinstance(payload, dict) else {}
            result['sportapi_ai'] = sport_payload
            result['sportapi_rows'] = sportapi_service.normalize_standings(sport_payload)
            result['source'] = '+'.join(filter(None, [str(result.get('source') or '') if status == 200 else '', 'sportapi.ai']))
            result['meta'] = {**(result.get('meta') if isinstance(result.get('meta'), dict) else {}), 'sportapi_ai': {key: sport_meta.get(key) for key in ('cached', 'stale', 'remaining', 'month_remaining') if sport_meta.get(key) is not None}}
            payload, status = result, 200
    return _soccer_json_response(payload, status)


@app.route('/api/football/<slug>/topscorers')
def soccer_api_topscorers(slug):
    if not _SOCCER_SLUG_RE.fullmatch(slug):
        return _soccer_json_response({'error': 'رمز البطولة غير صالح.'}, 400)
    sportapi_id = _sportapi_league_id_for_slug(slug)
    if not sportapi_id:
        return _soccer_json_response({'success': False, 'error': 'لا يوجد ربط لمعرف هذه البطولة لدى SportAPI.'}, 404)
    try:
        limit = max(1, min(100, int(request.args.get('limit', 100))))
    except (TypeError, ValueError):
        return _soccer_json_response({'error': 'limit يجب أن يكون عدداً بين 1 و100.'}, 400)
    payload, status, meta = sportapi_service.get_topscorers(sportapi_id, limit=limit, force=request.args.get('refresh') == '1')
    if status != 200:
        return _soccer_json_response(payload, status)
    return _soccer_json_response({'success': True, 'source': 'sportapi.ai', 'competition': payload.get('league_name') or slug, 'season': payload.get('season_from'), 'rows': sportapi_service.normalize_topscorers(payload), 'data': payload.get('data') or [], 'meta': {key: meta.get(key) for key in ('cached', 'stale', 'remaining', 'month_remaining') if meta.get(key) is not None}})


@app.route('/api/football/sportapi/teams/<int:team_id>/logo')
def soccer_sportapi_team_logo(team_id):
    body, content_type, status = sportapi_service.get_team_logo(team_id)
    if status != 200 or body is None:
        return ('الشعار غير متاح.', status)
    response = app.response_class(body, status=200, mimetype=content_type)
    response.headers['Cache-Control'] = 'public, max-age=86400'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@app.route('/api/football/<slug>/clubs')
def soccer_api_clubs(slug):
    if not _SOCCER_SLUG_RE.fullmatch(slug):
        return _soccer_json_response({'error': 'رمز البطولة غير صالح.'}, 400)
    if _footballdata_io_slug_id(slug) is not None:
        payload, status = _footballdata_io_teams_payload(slug, load_settings(), force=request.args.get('refresh') == '1')
    else:
        payload, status = _soccer_proxy_get(f'{slug}/clubs', {}, force=request.args.get('refresh') == '1')
        if status == 200:
            payload = _soccer_localize_team_data(payload)
    sportapi_id = _sportapi_league_id_for_slug(slug)
    if sportapi_id:
        detail, detail_status, _meta = sportapi_service.get_league_detail(sportapi_id, force=request.args.get('refresh') == '1')
        if detail_status == 200:
            sport_clubs = []
            for team in detail.get('teams', []) if isinstance(detail.get('teams'), list) else []:
                if not isinstance(team, dict):
                    continue
                team_id = team.get('id')
                sport_clubs.append({'id': team_id, 'name': sportapi_service.arabic_club(team.get('name')), 'displayNameAr': sportapi_service.arabic_club(team.get('name')), 'logo': f'/api/football/sportapi/teams/{team_id}/logo' if team_id else ''})
            result = dict(payload) if isinstance(payload, dict) else {}
            if sport_clubs:
                result['clubs'] = sport_clubs
                result['source'] = '+'.join(filter(None, [str(result.get('source') or '') if status == 200 else '', 'sportapi.ai']))
                payload, status = result, 200
    return _soccer_json_response(payload, status)


@app.route('/api/football/<slug>/clubs/<club_id>')
def soccer_api_club(slug, club_id):
    if not _SOCCER_SLUG_RE.fullmatch(slug) or not _SOCCER_ID_RE.fullmatch(club_id):
        return _soccer_json_response({'error': 'رمز البطولة أو النادي غير صالح.'}, 400)
    payload, status = _soccer_proxy_get(f'{slug}/clubs/{club_id}')
    return _soccer_json_response(payload, status)


@app.route('/api/football/<slug>/summary')
def soccer_api_summary(slug):
    if not _SOCCER_SLUG_RE.fullmatch(slug):
        return _soccer_json_response({'error': 'رمز البطولة غير صالح.'}, 400)
    event_id = str(request.args.get('event') or '').strip()
    if not _SOCCER_ID_RE.fullmatch(event_id):
        return _soccer_json_response({'error': 'حدد event صحيحًا لطلب تفاصيل المباراة.'}, 400)
    payload, status = _soccer_proxy_get(f'{slug}/summary', {'event': event_id})
    return _soccer_json_response(payload, status)


@app.route('/api/football/<slug>/events/<event_id>/plays')
def soccer_api_plays(slug, event_id):
    if not _SOCCER_SLUG_RE.fullmatch(slug) or not _SOCCER_ID_RE.fullmatch(event_id):
        return _soccer_json_response({'error': 'رمز البطولة أو المباراة غير صالح.'}, 400)
    params = {'page': request.args.get('page', '1'), 'limit': request.args.get('limit', '100')}
    try:
        page, limit = int(params['page']), int(params['limit'])
    except (TypeError, ValueError):
        return _soccer_json_response({'error': 'page وlimit يجب أن يكونا عددين صحيحين.'}, 400)
    if page < 1 or limit < 1 or limit > 300:
        return _soccer_json_response({'error': 'حدود page أو limit غير صالحة.'}, 400)
    params['page'], params['limit'] = str(page), str(limit)
    if str(request.args.get('important') or '').lower() in {'1', 'true', 'yes'}:
        params['important'] = 'true'
    payload, status = _soccer_proxy_get(f'{slug}/events/{event_id}/plays', params)
    return _soccer_json_response(payload, status)


@app.route('/football-archive')
def football_archive_page():
    return render_template('football_archive.html')


@app.route('/api/rsssf/archive')
def rsssf_archive_api():
    query = str(request.args.get('q') or '').strip().lower()
    competition_filter = str(request.args.get('competition') or 'all').strip()
    year_filter = str(request.args.get('year') or 'all').strip()
    team_filter = str(request.args.get('team') or 'all').strip()
    record_type = str(request.args.get('type') or 'matches').strip().lower()
    force_refresh = request.args.get('refresh', '0').lower() in {'1', 'true', 'yes'}

    records = _rsssf_load_archive_data(force=force_refresh)
    filtered = []
    for item in records:
        if not isinstance(item, dict):
            continue
        item_type = str(item.get('type') or 'match').strip().lower()
        if record_type in {'matches', 'match'} and item_type != 'match':
            continue
        if record_type in {'standings', 'tables', 'table'} and item_type != 'table':
            continue
        competition = str(item.get('competition') or '').strip()
        season = str(item.get('season') or '').strip()
        competition_key = competition or 'مباراة'
        if competition_filter != 'all' and competition_key != competition_filter:
            continue
        if year_filter != 'all':
            season_year = str(season or '').strip()
            date_year = str(item.get('date') or '').strip()
            if year_filter not in season_year and year_filter not in date_year:
                continue
        team_names = ' '.join(str(item.get(field) or '').strip() for field in ('home', 'away', 'team'))
        if team_filter != 'all' and team_filter not in team_names:
            continue
        if query:
            haystack = ' '.join([
                str(item.get('competition') or ''),
                str(item.get('season') or ''),
                str(item.get('home') or ''),
                str(item.get('away') or ''),
                str(item.get('team') or ''),
                str(item.get('date') or ''),
            ]).lower()
            if query not in haystack:
                continue
        filtered.append(item)

    filtered.sort(key=lambda item: (
        str(item.get('date') or '0000-00-00'),
        str(item.get('competition') or ''),
        str(item.get('home') or item.get('team') or ''),
    ))

    match_records = [item for item in records if isinstance(item, dict) and item.get('type') == 'match']
    table_records = [item for item in records if isinstance(item, dict) and item.get('type') == 'table']
    facet_records = match_records if record_type in {'matches', 'match'} else table_records
    competitions = sorted({str(item.get('competition') or '').strip() for item in facet_records if (item.get('competition') or '').strip()}, key=lambda text: text)
    years = sorted({str(item.get('season') or '').strip() for item in facet_records if (item.get('season') or '').strip()}, reverse=True)
    teams = sorted({name for item in facet_records for name in (str(item.get('home') or '').strip(), str(item.get('away') or '').strip(), str(item.get('team') or '').strip()) if name}, key=lambda text: text)

    return jsonify({
        'records': filtered[:200],
        'matches': [item for item in filtered if item.get('type') == 'match'][:200],
        'standings': [item for item in records if isinstance(item, dict) and item.get('type') == 'table'][:200] if record_type in {'matches', 'match'} else [item for item in filtered if item.get('type') == 'table'][:200],
        'record_type': 'standings' if record_type in {'standings', 'tables', 'table'} else 'matches',
        'match_count': len(match_records),
        'standing_count': len(table_records),
        'total': len(filtered),
        'competitions': competitions,
        'years': years,
        'teams': teams,
        'updated_at': yemen_now().isoformat(),
        'source': 'RSSSF',
        'source_url': 'https://github.com/rsssf',
    })


@app.route('/api/rsssf/archive/refresh')
def rsssf_archive_refresh_api():
    records = _rsssf_load_archive_data(force=True)
    return jsonify({'ok': True, 'count': len(records), 'updated_at': yemen_now().isoformat()})


@app.route('/api/live/tables')
def public_football_tables():
    kind = str(request.args.get('type') or 'standings').strip().lower()
    raw_competition = str(request.args.get('competition') or 'PL').strip()
    if kind not in ('standings', 'scorers'):
        return jsonify({'error': 'اختر ترتيب الفرق أو الهدافين.'}), 400
    sportapi_id = _sportapi_league_id_for_slug(raw_competition)
    if sportapi_id:
        force = request.args.get('refresh') == '1'
        if kind == 'standings':
            payload, status, meta = sportapi_service.get_standings(sportapi_id, force=force)
            if status != 200:
                return jsonify({'error': 'تعذر جلب جدول البطولة من SportAPI.', 'source': 'sportapi.ai'}), status
            rows = sportapi_service.normalize_standings(payload)
            title = (payload.get('league') or {}).get('name') or raw_competition
            season = payload.get('season')
        else:
            payload, status, meta = sportapi_service.get_topscorers(sportapi_id, force=force)
            if status != 200:
                return jsonify({'error': 'تعذر جلب قائمة الهدافين من SportAPI.', 'source': 'sportapi.ai'}), status
            rows = sportapi_service.normalize_topscorers(payload)
            title = payload.get('league_name') or raw_competition
            season = payload.get('season_from')
        response = jsonify({'rows': rows, 'competition': sportapi_service.arabic_competition(title), 'season': season, 'updated_at': yemen_now().isoformat(), 'source': 'sportapi.ai', 'stale': bool(meta.get('stale')), 'cached': bool(meta.get('cached'))})
        response.headers['Cache-Control'] = 'no-store'
        return response
    competition = raw_competition.upper()
    if competition not in FOOTBALL_COMPETITIONS:
        return jsonify({'error': 'البطولة المحددة غير مدعومة.'}), 400
    try:
        data = get_football_table(kind, competition, load_settings())
    except LookupError as error:
        return jsonify({'error': str(error), 'api_configured': False}), 503
    except FootballDataRateLimited as error:
        return jsonify({'error': str(error)}), 429
    except Exception as error:
        logger.warning('Football table unavailable (%s)', type(error).__name__)
        return jsonify({'error': 'تعذر جلب البيانات. تحقق من المفتاح والبطولة أو صلاحية الوصول لها.'}), 502
    response = jsonify(data)
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.route('/api/admin/live/config', methods=['GET', 'POST'])
@admin_required
def admin_live_config():
    settings = load_settings()
    if request.method == 'GET':
        channels = settings.get('live_channels')
        return jsonify({
            'channels': channels if isinstance(channels, list) else LIVE_DEFAULT_CHANNELS,
            'matches': settings.get('live_matches', []) if isinstance(settings.get('live_matches', []), list) else [],
            'football_api_configured': bool(football_data_key(settings) or api_football_key(settings)),
            'football_data_configured': bool(football_data_key(settings)),
            'api_football_configured': bool(api_football_key(settings)),
        })

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'بيانات إدارة البث غير صالحة.'}), 400
    channels, matches = data.get('channels'), data.get('matches')
    if not isinstance(channels, list) or len(channels) > 100:
        return jsonify({'error': 'تحقق من قائمة القنوات (الحد الأقصى 100 قناة).'}), 400
    if not isinstance(matches, list) or len(matches) > 500:
        return jsonify({'error': 'تحقق من قائمة المباريات (الحد الأقصى 500 مباراة).'}), 400

    clean_channels, channel_ids = [], set()
    for item in channels:
        if not isinstance(item, dict):
            return jsonify({'error': 'بيانات إحدى القنوات غير صالحة.'}), 400
        title = str(item.get('title') or '').strip()
        category = str(item.get('category') or 'مباشر').strip()
        stream_url = str(item.get('url') or '').strip()
        logo = str(item.get('logo') or '').strip()
        parsed_url = urlsplit(stream_url)
        parsed_logo = urlsplit(logo) if logo else None
        try:
            channel_id = int(item.get('id'))
        except (TypeError, ValueError):
            channel_id = secrets.randbelow(2_000_000_000) + 1
        if (not title or len(title) > 100 or len(category) > 80 or len(stream_url) > 2048
                or parsed_url.scheme not in ('http', 'https') or not parsed_url.netloc
                or (logo and (len(logo) > 2048 or parsed_logo.scheme not in ('http', 'https') or not parsed_logo.netloc))
                or channel_id <= 0 or channel_id in channel_ids):
            return jsonify({'error': 'تحقق من اسم القناة ورابط البث والصورة؛ الروابط يجب أن تبدأ بـ http أو https.'}), 400
        channel_ids.add(channel_id)
        clean_channels.append({'id': channel_id, 'title': title, 'category': category, 'url': stream_url, 'logo': logo})

    clean_matches, match_ids = [], set()
    allowed_statuses = {'قادمة', 'مباشر', 'استراحة', 'انتهت', 'مؤجلة', 'متوقفة', 'ملغاة'}
    for item in matches:
        if not isinstance(item, dict):
            return jsonify({'error': 'بيانات إحدى المباريات غير صالحة.'}), 400
        try:
            match_id = int(item.get('id'))
            match_date = datetime.strptime(str(item.get('day') or ''), '%Y-%m-%d').date().isoformat()
        except (TypeError, ValueError):
            return jsonify({'error': 'أدخل تاريخاً ومعرّفاً صالحين لكل مباراة.'}), 400
        league = str(item.get('league') or '').strip()
        home = str(item.get('home') or '').strip()
        away = str(item.get('away') or '').strip()
        kickoff = str(item.get('kickoff') or '').strip()
        status = str(item.get('status') or 'قادمة').strip()
        if (match_id <= 0 or match_id in match_ids or not league or not home or not away
                or len(league) > 100 or len(home) > 80 or len(away) > 80
                or (kickoff and not re.fullmatch(r'\d{2}:\d{2}', kickoff)) or status not in allowed_statuses):
            return jsonify({'error': 'تحقق من بيانات المباراة وحالتها ووقت بدايتها.'}), 400
        scores = {}
        for score_key in ('homeScore', 'awayScore'):
            value = item.get(score_key)
            if value in (None, ''):
                scores[score_key] = None
            else:
                try:
                    scores[score_key] = max(0, min(99, int(value)))
                except (TypeError, ValueError):
                    return jsonify({'error': 'نتيجة المباراة يجب أن تكون رقماً من 0 إلى 99.'}), 400
        match_ids.add(match_id)
        clean_matches.append({
            'id': match_id, 'day': match_date, 'kickoff': kickoff, 'league': _arabic_competition(league),
            'home': _arabic_club(home), 'away': _arabic_club(away), **scores, 'status': status,
            'venue': _arabic_club(str(item.get('venue') or '').strip()[:120]) if item.get('venue') else '',
        })

    settings['live_channels'] = clean_channels
    settings['live_matches'] = clean_matches
    api_football_config_changed = False
    if data.get('clear_football_api_key') is True:
        settings.pop('football_data_api_key', None)
    else:
        api_key = str(data.get('football_api_key') or '').strip()
        if api_key:
            if len(api_key) > 300 or any(ord(char) > 127 for char in api_key) or any(char in api_key for char in '\r\n\\/'):
                return jsonify({'error': 'مفتاح Football-Data غير صالح.'}), 400
            settings['football_data_api_key'] = api_key
    if data.get('clear_api_football_key') is True:
        if 'api_football_key' in settings:
            api_football_config_changed = True
        settings.pop('api_football_key', None)
    else:
        api_key = str(data.get('api_football_key') or '').strip()
        if api_key:
            if len(api_key) > 300 or any(ord(char) > 127 for char in api_key) or any(char in api_key for char in '\r\n\\/'):
                return jsonify({'error': 'مفتاح API-Football غير صالح.'}), 400
            api_football_config_changed = settings.get('api_football_key') != api_key
            settings['api_football_key'] = api_key
    save_settings(settings)
    with _FOOTBALL_CACHE_LOCK:
        _FOOTBALL_CACHE.update({'at': 0.0, 'matches': []})
    with _FOOTBALL_TABLE_LOCK:
        _FOOTBALL_TABLE_CACHE.clear()
    if api_football_config_changed:
        with _API_FOOTBALL_CACHE_LOCK:
            _API_FOOTBALL_CACHE.update({'at': 0.0, 'matches': [], 'updated_at': None, 'season': None})
            _API_FOOTBALL_LEAGUES_CACHE.update({'at': 0.0, 'season': None, 'ids': None})
    return jsonify({
        'success': True, 'channels': clean_channels, 'matches': clean_matches,
        'football_api_configured': bool(football_data_key(settings) or api_football_key(settings)),
        'football_data_configured': bool(football_data_key(settings)),
        'api_football_configured': bool(api_football_key(settings)),
        'message': 'تم حفظ إعدادات البث وجدول المباريات.',
    })


@app.route('/trending')
def trending_page():
    return render_template('trending.html')


@app.route('/series')
def series_catalog_page():
    return render_template(
        'catalog.html',
        catalog_title='المسلسلات',
        catalog_description='تصفّح المسلسلات مرة واحدة، ثم افتح المواسم والحلقات المصنفة تلقائياً.',
        catalog_api='/api/series?sort_by=latest&limit=500',
    )


@app.route('/latest/series')
def legacy_latest_series_redirect():
    return redirect('/series')


@app.route('/about')
def about_page():
    """صفحة مصادر البيانات والإسناد لـTMDb."""
    return render_template('about.html')


@app.route('/settings')
@admin_required
def legacy_settings_redirect():
    return redirect('/admin#settings')

@app.route('/upload')
@admin_required
def upload_page():
    """التوافق مع الرابط القديم؛ إدارة الوسائط أصبحت بإضافة مجلد محلي."""
    return redirect('/libraries')

# === إحصائيات ===
@app.route('/api/stats')
def get_stats():
    """جلب إحصائيات النظام"""
    try:
        with get_db_connection() as conn:
            total_content = conn.execute("SELECT COUNT(*) FROM content_items").fetchone()[0]
            total_views = conn.execute("SELECT SUM(views) FROM content_items").fetchone()[0] or 0
            total_likes = conn.execute("SELECT SUM(likes) FROM content_items").fetchone()[0] or 0

            type_stats = {
                row['type'] or 'غير محدد': row['count']
                for row in conn.execute("SELECT type, COUNT(*) AS count FROM content_items GROUP BY type")
            }
            total_storage_bytes = conn.execute(
                "SELECT COALESCE(SUM(file_size),0) FROM content_items"
            ).fetchone()[0] or 0
            library_rows = conn.execute("SELECT root, enabled FROM libraries").fetchall()

        available_libraries = sum(1 for row in library_rows if row['enabled'] and os.path.isdir(row['root']))

        stats = {
            'total_content': total_content,
            'total_views': total_views,
            'total_likes': total_likes,
            'type_stats': type_stats,
            'total_storage_bytes': total_storage_bytes,
            'total_libraries': len(library_rows),
            'available_libraries': available_libraries,
            'offline_libraries': len(library_rows) - available_libraries,
        }

        logger.info(f"إحصائيات النظام: {stats}")
        return jsonify(stats)
    except Exception as e:
        logger.error(f"Error in get_stats: {str(e)}")
        return jsonify({'error': 'Internal server error'}), 500


@app.route('/api/admin/content')
@admin_required
def admin_content_api():
    """قائمة فهرس للإدارة فقط؛ لا ترجع مسارات الملفات المطلقة."""
    page = max(1, request.args.get('page', 1, type=int) or 1)
    per_page = min(100, max(1, request.args.get('per_page', 25, type=int) or 25))
    query_text = (request.args.get('q') or '').strip()[:120]
    content_type = (request.args.get('type') or '').strip()[:80]
    clauses, params = [], []
    if query_text:
        clauses.append("(c.title LIKE ? OR c.series_title LIKE ? OR c.collection_title LIKE ? OR l.name LIKE ?)")
        params.extend([f'%{query_text}%'] * 4)
    if content_type:
        clauses.append('c.type = ?')
        params.append(content_type)
    where = (' WHERE ' + ' AND '.join(clauses)) if clauses else ''
    with get_db_connection() as conn:
        group_expression = "CASE WHEN COALESCE(c.series_key,'')<>'' THEN 'series:'||c.series_key WHEN COALESCE(c.collection_key,'')<>'' THEN 'album:'||c.collection_key WHEN lower(COALESCE(c.type,'')) LIKE '%قرآن%' OR lower(COALESCE(c.type,'')) LIKE '%قران%' THEN 'quran:'||COALESCE(c.library_id,c.id) ELSE 'item:'||c.id END"
        rows = conn.execute(
            f'''WITH ranked AS (
                    SELECT c.id,c.title,c.description,c.tmdb_id,c.tmdb_media_type,c.type,c.year,c.file_size,c.mime_type,
                           c.uploaded_at,c.added_at,c.library_id,c.subcategory_id,l.name AS library_name,
                           c.series_title,c.series_key,c.collection_key,c.collection_title,c.collection_path,
                           c.country,c.duration,c.tmdb_rating,c.tmdb_vote_count,c.original_title,c.age_rating,
                           c.genres_json,c.cast_json,c.crew_json,c.tmdb_sync_locked,c.season_number,c.episode_number,
                           CASE WHEN COALESCE(c.series_key,'')<>'' THEN COALESCE(c.series_title,c.title)
                                WHEN COALESCE(c.collection_key,'')<>'' THEN COALESCE(c.collection_title,l.name,c.title)
                                WHEN lower(COALESCE(c.type,'')) LIKE '%قرآن%' OR lower(COALESCE(c.type,'')) LIKE '%قران%' THEN COALESCE(c.collection_title,l.name,c.title)
                                ELSE c.title END AS display_title,
                           CASE WHEN COALESCE(c.series_key,'')<>'' THEN 'series'
                                WHEN COALESCE(c.collection_key,'')<>'' OR lower(COALESCE(c.type,'')) LIKE '%قرآن%' OR lower(COALESCE(c.type,'')) LIKE '%قران%' THEN 'album' ELSE 'item' END AS group_type,
                           COUNT(*) OVER (PARTITION BY {group_expression}) AS grouped_count,
                           ROW_NUMBER() OVER (
                               PARTITION BY {group_expression}
                               ORDER BY CASE WHEN COALESCE(c.series_key,'')<>'' THEN COALESCE(c.season_number,999) ELSE 0 END,
                                        CASE WHEN COALESCE(c.series_key,'')<>'' THEN COALESCE(c.episode_number,99999) ELSE 0 END,
                                        CASE WHEN COALESCE(c.collection_key,'')<>'' OR lower(COALESCE(c.type,'')) LIKE '%قرآن%' OR lower(COALESCE(c.type,'')) LIKE '%قران%' THEN COALESCE(c.title,'') ELSE '' END COLLATE NOCASE ASC,
                                        c.id ASC
                           ) AS group_row
                    FROM content_items c LEFT JOIN libraries l ON l.id=c.library_id
                    {where}
                )
                SELECT *, COUNT(*) OVER() AS total_count FROM ranked WHERE group_row=1
                ORDER BY COALESCE(added_at,uploaded_at) DESC,id DESC
                LIMIT ? OFFSET ?''',
            params + [per_page, (page - 1) * per_page],
        ).fetchall()
        total = int(rows[0]['total_count']) if rows else 0
        items = []
        for row in rows:
            item = dict(row)
            item.pop('total_count', None)
            items.append(item)
        types = [row['type'] for row in conn.execute(
            "SELECT DISTINCT type FROM content_items WHERE type IS NOT NULL ORDER BY type"
        )]
    return jsonify({
        'items': items, 'total': total, 'page': page,
        'per_page': per_page, 'types': types,
    })


@app.route('/api/admin/content/<int:content_id>/children', methods=['GET'])
@admin_required
def admin_content_children_api(content_id):
    """Return safe direct media and real subfolders for an indexed audio album."""
    raw_path = str(request.args.get('path') or '')
    if len(raw_path) > 2048 or '\x00' in raw_path:
        return jsonify({'error': 'مسار المجلد غير صالح.'}), 400
    normalized = raw_path.replace('\\', '/')
    parts = [part for part in normalized.split('/') if part]
    if normalized.startswith('/') or re.match(r'^[A-Za-z]:', normalized) or any(part in {'.','..'} for part in parts):
        return jsonify({'error': 'لا يمكن تصفح مسار خارج المكتبة.'}), 400
    with get_db_connection() as conn:
        album = conn.execute('SELECT id,collection_key,collection_path,library_id,subcategory_id FROM content_items WHERE id=?', (content_id,)).fetchone()
        if not album:
            return jsonify({'error': 'المجموعة غير موجودة.'}), 404
        if not album['collection_key'] and not album['library_id']:
            return jsonify({'error': 'هذا العنصر ليس ألبوماً مفهرساً.'}), 400
        library = conn.execute('SELECT root,name FROM libraries WHERE id=? AND enabled=1', (album['library_id'],)).fetchone()
        if not library:
            return jsonify({'error': 'المكتبة غير متاحة.'}), 404
        root = os.path.realpath(str(library['root'] or ''))
        base_rel = str(album['collection_path'] or '')
        relative = '/'.join([part for part in (base_rel, *parts) if part])
        current = os.path.realpath(os.path.join(root, *([p for p in relative.split('/') if p])))
        if not root or not is_within_root(current, root) or not os.path.isdir(current):
            return jsonify({'error': 'المجلد غير موجود ضمن مسار المكتبة.'}), 404
        folders=[]
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    if entry.name.startswith('.'):
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            folders.append({'name':entry.name,'path':'/'.join(filter(None,[*parts,entry.name]))})
                    except OSError:
                        continue
        except OSError:
            pass
        rows=conn.execute('SELECT * FROM content_items WHERE library_id=? AND file_abs_path IS NOT NULL', (album['library_id'],)).fetchall()
        items=[]
        for row in rows:
            source=os.path.realpath(str(row['file_abs_path'] or ''))
            if not source or not is_within_root(source,root) or os.path.normcase(os.path.dirname(source)) != os.path.normcase(current):
                continue
            item=db_row_to_item(row)
            if item:
                items.append(item)
    items.sort(key=lambda item:(item.get('episode_number') is None, item.get('episode_number') or 0, str(item.get('title') or '').casefold(), int(item.get('id') or 0)))
    folders.sort(key=lambda item:str(item['name']).casefold())
    return jsonify({'id':content_id,'library_name':library['name'],'path':relative,'library_id':int(album['library_id']),
                    'subcategory_id':album['subcategory_id'],'folders':folders,'items':items})


@app.route('/api/admin/content/<int:content_id>', methods=['POST', 'DELETE'])
@admin_required
def update_admin_content(content_id):
    """Manager-only edit for the display title and locally stored poster."""
    if request.method == 'DELETE':
        with get_db_connection() as conn:
            row = conn.execute('SELECT series_key,collection_key,type,library_id FROM content_items WHERE id=?', (content_id,)).fetchone()
            if not row:
                return jsonify({'error': 'العنصر غير موجود.'}), 404
            if row['series_key']:
                cursor = conn.execute('DELETE FROM content_items WHERE series_key=?', (row['series_key'],))
            elif row['collection_key']:
                cursor = conn.execute('DELETE FROM content_items WHERE collection_key=?', (row['collection_key'],))
            elif row['library_id'] and ('قرآن' in str(row['type'] or '') or 'قران' in str(row['type'] or '').casefold() or 'quran' in str(row['type'] or '').casefold()):
                cursor = conn.execute("DELETE FROM content_items WHERE library_id=? AND (type LIKE '%قرآن%' OR type LIKE '%قران%' OR lower(type) LIKE '%quran%')", (row['library_id'],))
            else:
                cursor = conn.execute('DELETE FROM content_items WHERE id=?', (content_id,))
            deleted_count = max(0, int(cursor.rowcount or 0))
        return jsonify({'ok': True, 'deleted_count': deleted_count,
                        'message': 'حُذفت مجموعة الفهرس فقط؛ ملفات القرص الأصلية لم تُحذف.'})
    title = request.form.get('title') if request.form else None
    description = request.form.get('description') if request.form else None
    tmdb_id_value = request.form.get('tmdb_id') if request.form else None
    refresh_tmdb = bool(request.form and request.form.get('refresh_tmdb') in {'1', 'true', 'on'})
    if request.is_json:
        payload = request.get_json(silent=True) or {}
        title = payload.get('title', title)
        description = payload.get('description', description)
        tmdb_id_value = payload.get('tmdb_id', tmdb_id_value)
    title = None if title is None else str(title).strip()
    if title == '':
        return jsonify({'error': 'اسم العرض لا يمكن أن يكون فارغاً.'}), 400
    if title is not None and len(title) > 240:
        return jsonify({'error': 'الاسم طويل جدًا.'}), 400
    if description is not None and len(str(description)) > 5000:
        return jsonify({'error': 'الوصف طويل جدًا.'}), 400
    manual_fields = {}
    if request.form:
        if 'year' in request.form:
            raw_year = request.form.get('year', '').strip()
            try: year_value = int(raw_year) if raw_year else None
            except ValueError: return jsonify({'error': 'السنة يجب أن تكون رقماً صحيحاً.'}), 400
            if year_value is not None and not 1870 <= year_value <= 2150:
                return jsonify({'error': 'السنة خارج النطاق المقبول.'}), 400
            manual_fields['year'] = year_value
        if 'tmdb_media_type' in request.form:
            media_value = request.form.get('tmdb_media_type', '').strip()
            if media_value not in {'', 'movie', 'tv'}:
                return jsonify({'error': 'نوع TMDb يجب أن يكون movie أو tv.'}), 400
            manual_fields['tmdb_media_type'] = media_value or None
        for field, maximum in (('country', 240), ('duration', 100), ('original_title', 240), ('series_title', 240), ('age_rating', 40)):
            if field in request.form:
                value = request.form.get(field, '').strip()
                if len(value) > maximum:
                    return jsonify({'error': f'قيمة الحقل {field} طويلة جداً.'}), 400
                manual_fields[field] = value or None
        if 'tmdb_rating' in request.form:
            raw_rating = request.form.get('tmdb_rating', '').strip()
            try: rating_value = float(raw_rating) if raw_rating else None
            except ValueError: return jsonify({'error': 'التقييم يجب أن يكون رقماً.'}), 400
            if rating_value is not None and not 0 <= rating_value <= 10:
                return jsonify({'error': 'التقييم يجب أن يكون بين 0 و10.'}), 400
            manual_fields['tmdb_rating'] = rating_value
        if 'tmdb_vote_count' in request.form:
            raw_votes = request.form.get('tmdb_vote_count', '').strip()
            try: vote_value = int(raw_votes) if raw_votes else None
            except ValueError: return jsonify({'error': 'عدد الأصوات يجب أن يكون عدداً صحيحاً.'}), 400
            if vote_value is not None and vote_value < 0:
                return jsonify({'error': 'عدد الأصوات لا يمكن أن يكون سالباً.'}), 400
            manual_fields['tmdb_vote_count'] = vote_value
        if 'genres' in request.form:
            genres = list(dict.fromkeys(x.strip() for x in re.split(r'[\n,]+', request.form.get('genres', '')) if x.strip()))
            manual_fields['genres_json'] = json.dumps(genres, ensure_ascii=False)
        for input_name, db_column, detail_key in (('cast', 'cast_json', 'character'), ('crew', 'crew_json', 'job')):
            if input_name in request.form:
                entries = []
                for line in re.split(r'[\n,]+', request.form.get(input_name, '')):
                    parts = re.split(r'\s+[—–]\s+', line.strip(), maxsplit=1)
                    if parts and parts[0].strip():
                        entry = {'name': parts[0].strip()[:160]}
                        if len(parts) > 1 and parts[1].strip(): entry[detail_key] = parts[1].strip()[:160]
                        entries.append(entry)
                manual_fields[db_column] = json.dumps(entries, ensure_ascii=False)
        if 'tmdb_sync_locked' in request.form:
            manual_fields['tmdb_sync_locked'] = int(request.form.get('tmdb_sync_locked') in {'1', 'true', 'on'})
    poster_file = request.files.get('poster')
    backdrop_file = request.files.get('backdrop')
    if title is None and description is None and tmdb_id_value is None and not poster_file and not backdrop_file and not manual_fields:
        return jsonify({'error': 'لا توجد تعديلات.'}), 400
    tmdb_id = None
    if tmdb_id_value is not None and str(tmdb_id_value).strip():
        try: tmdb_id = int(str(tmdb_id_value).strip())
        except ValueError: return jsonify({'error': 'معرّف TMDb يجب أن يكون رقمًا.'}), 400
        if tmdb_id <= 0: return jsonify({'error': 'معرّف TMDb يجب أن يكون أكبر من صفر.'}), 400
    new_poster = None
    new_backdrop = None
    for upload, prefix, target in ((poster_file, 'manager_poster', 'poster'), (backdrop_file, 'manager_backdrop', 'backdrop')):
        if not upload or not upload.filename:
            continue
        extension = os.path.splitext(secure_filename(upload.filename))[1].lower()
        if extension not in {'.jpg', '.jpeg', '.png', '.webp', '.gif'}:
            return jsonify({'error': 'صيغة صورة البوستر أو الخلفية غير مدعومة.'}), 400
        data = upload.stream.read(12 * 1024 * 1024 + 1)
        if len(data) > 12 * 1024 * 1024:
            return jsonify({'error': 'حجم صورة البوستر أو الخلفية يتجاوز 12 ميغابايت.'}), 400
        os.makedirs(POSTERS_FOLDER, exist_ok=True)
        filename = f"{prefix}_{content_id}_{uuid.uuid4().hex}{extension}"
        temp_path = os.path.join(POSTERS_FOLDER, f'.{filename}.part')
        with open(temp_path, 'wb') as output:
            output.write(data)
        os.replace(temp_path, os.path.join(POSTERS_FOLDER, filename))
        if target == 'poster': new_poster = filename
        else: new_backdrop = filename
    with get_db_connection() as conn:
        row = conn.execute(
            'SELECT id,title,type,year,series_title,series_key,collection_key,collection_title,library_id,tmdb_media_type,tmdb_id FROM content_items WHERE id=?',
            (content_id,),
        ).fetchone()
        if not row:
            return jsonify({'error': 'العنصر غير موجود.'}), 404
        updates, values = [], []
        group_series_title = manual_fields.pop('series_title', None) if row['series_key'] else None
        if not row['series_key']:
            manual_fields.pop('series_title', None)
        if row['series_key']:
            group_series_title = title if title is not None else group_series_title
            if group_series_title is not None:
                updates.append('series_title=?'); values.append(group_series_title)
        elif row['collection_key'] or (row['library_id'] and ('قرآن' in str(row['type'] or '') or 'قران' in str(row['type'] or '').casefold() or 'quran' in str(row['type'] or '').casefold())):
            if title is not None:
                updates.append('collection_title=?'); values.append(title)
        elif title is not None:
            updates.append('title=?'); values.append(title)
        if description is not None:
            updates.append('description=?'); values.append(str(description).strip())
        if tmdb_id_value is not None:
            updates.append('tmdb_id=?'); values.append(tmdb_id)
        if new_poster:
            updates.append('poster=?'); values.append(new_poster)
        if new_backdrop:
            updates.append('backdrop=?'); values.append(new_backdrop)
        for column, value in manual_fields.items():
            updates.append(f'{column}=?'); values.append(value)
        if row['series_key']:
            group_where, group_identity = 'series_key=?', row['series_key']
        elif row['collection_key']:
            group_where, group_identity = 'collection_key=?', row['collection_key']
        elif row['library_id'] and ('قرآن' in str(row['type'] or '') or 'قران' in str(row['type'] or '').casefold() or 'quran' in str(row['type'] or '').casefold()):
            group_where, group_identity = "library_id=? AND (type LIKE '%قرآن%' OR type LIKE '%قران%' OR lower(type) LIKE '%quran%')", row['library_id']
        else:
            group_where, group_identity = 'id=?', content_id
        values.append(group_identity)
        conn.execute(f"UPDATE content_items SET {', '.join(updates)} WHERE {group_where}", values)
        conn.commit()
    result = {'ok': True, 'id': content_id, 'title': title or None, 'poster': new_poster, 'backdrop': new_backdrop}
    if refresh_tmdb:
        item_type = str(row['type'] or '')
        is_video = any(token in item_type for token in ('فيلم', 'مسلسل', 'أنمي', 'انمي'))
        tmdb_api_key, tmdb_bearer = get_tmdb_credentials()
        if not is_video:
            result['tmdb_message'] = 'حُفظ التعديل؛ خدمة TMDb متاحة للأفلام والمسلسلات فقط.'
        elif not (tmdb_api_key or tmdb_bearer):
            result['tmdb_message'] = 'حُفظ التعديل، لكن لم يُحدّث TMDb لعدم ضبط مفتاح API في إعدادات الخادم.'
        else:
            lookup_title = group_series_title or row['series_title'] or title or row['title']
            prefer_tv = manual_fields.get('tmdb_media_type', row['tmdb_media_type']) == 'tv' or any(token in item_type for token in ('مسلسل', 'أنمي', 'انمي'))
            effective_tmdb_id = tmdb_id if tmdb_id_value is not None else row['tmdb_id']
            try:
                client = _tmdb_client()
                media_type = manual_fields.get('tmdb_media_type') or row['tmdb_media_type'] or ('tv' if prefer_tv else 'movie')
                metadata = client.get_by_id(effective_tmdb_id, media_type, download_images=True, refresh_images=True) if effective_tmdb_id else client.lookup(lookup_title, manual_fields.get('year', row['year']), prefer_tv=prefer_tv, refresh=True)
                if not metadata:
                    result['tmdb_message'] = 'حُفظ التعديل، لكن لم يُعثر على نتيجة مطابقة في TMDb.'
                else:
                    poster = new_poster or metadata.get('poster')
                    backdrop = new_backdrop or metadata.get('backdrop')
                    with get_db_connection() as conn:
                        metadata_where = 'series_key=?' if row['series_key'] else 'id=?'
                        metadata_identity = row['series_key'] or content_id
                        conn.execute(
                            f"""UPDATE content_items SET
                               year=COALESCE(?,year), description=COALESCE(?,description),
                               poster=COALESCE(?,poster), backdrop=COALESCE(?,backdrop),
                               country=COALESCE(?,country), duration=COALESCE(?,duration),
                               tmdb_id=COALESCE(?,tmdb_id), tmdb_media_type=COALESCE(?,tmdb_media_type),
                               tmdb_rating=COALESCE(?,tmdb_rating), tmdb_vote_count=COALESCE(?,tmdb_vote_count),
                               age_rating=COALESCE(?,age_rating), original_title=COALESCE(?,original_title),
                               cast_json=COALESCE(?,cast_json), crew_json=COALESCE(?,crew_json),
                               genres_json=COALESCE(?,genres_json), tmdb_updated_at=? ,
                               series_title=CASE WHEN series_title IS NOT NULL THEN COALESCE(?,series_title) ELSE series_title END
                               WHERE {metadata_where}""",
                            (metadata.get('year'), metadata.get('description'), poster, backdrop,
                             metadata.get('country'), metadata.get('duration'), metadata.get('tmdb_id'),
                             metadata.get('tmdb_media_type'), metadata.get('tmdb_rating'), metadata.get('tmdb_vote_count'),
                             metadata.get('age_rating'), metadata.get('original_title'), metadata.get('cast_json'),
                             metadata.get('crew_json'), metadata.get('genres_json'), metadata.get('tmdb_updated_at'),
                             metadata.get('title'), metadata_identity),
                        )
                        conn.commit()
                    result['tmdb_refreshed'] = True
            except TMDBError as exc:
                result['tmdb_message'] = f'حُفظ التعديل محلياً، لكن تعذر تحديث TMDb: {exc}'
    if row['library_id']:
        try:
            from media_metadata_service import sync_library_sidecars
            result['sidecar_sync'] = sync_library_sidecars(DB_PATH, int(row['library_id']), posters_dir=POSTERS_FOLDER)
        except Exception as exc:
            logger.warning('تعذر تحديث sidecar للمحتوى %s: %s', content_id, exc, exc_info=True)
            result['sidecar_sync'] = {'status': 'failed', 'errors': [str(exc)]}
    return jsonify(result)


TMDB_SYNC_PREVIEWS = {}
TMDB_SYNC_PREVIEWS_LOCK = threading.Lock()


def _tmdb_media_type_for_row(row):
    media_type = row['tmdb_media_type'] if 'tmdb_media_type' in row.keys() else None
    if media_type in {'movie', 'tv'}:
        return media_type
    item_type = str(row['type'] or '')
    return 'tv' if any(token in item_type for token in ('مسلسل', 'أنمي', 'انمي')) else 'movie'


def _tmdb_expected_image(tmdb_id, image_path, kind):
    if not isinstance(image_path, str) or not image_path.startswith('/'):
        return None
    basename = os.path.basename(image_path)
    basename = re.sub(r'[^A-Za-z0-9._-]', '_', basename)[:120]
    return f'{int(tmdb_id)}/{kind}_{basename}' if basename else None


def _metadata_values_differ(old_value, new_value):
    if new_value is None:
        return False
    if isinstance(new_value, (int, float)) and not isinstance(new_value, bool):
        try:
            return abs(float(old_value) - float(new_value)) > 0.0001
        except (TypeError, ValueError):
            return True
    if isinstance(new_value, str) and new_value.startswith('['):
        try:
            old_norm = json.dumps(json.loads(old_value or '[]'), ensure_ascii=False, sort_keys=True)
            new_norm = json.dumps(json.loads(new_value), ensure_ascii=False, sort_keys=True)
            return old_norm != new_norm
        except (TypeError, ValueError, json.JSONDecodeError):
            pass
    return str(old_value or '').strip() != str(new_value or '').strip()


def _create_tmdb_sync_backup():
    database_path = os.path.abspath(DB_PATH)
    if not os.path.isfile(database_path):
        raise RuntimeError('ملف قاعدة البيانات غير موجود؛ أُوقفت المزامنة.')
    backup_dir = str(get_backup_directory(database_path))
    os.makedirs(backup_dir, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    backup_path = os.path.join(backup_dir, f'library-before-tmdb-sync-{stamp}.sqlite3')
    if os.path.exists(backup_path):
        backup_path = os.path.join(backup_dir, f'library-before-tmdb-sync-{stamp}-{uuid.uuid4().hex[:6]}.sqlite3')
    source = sqlite3.connect(database_path, timeout=30)
    target = sqlite3.connect(backup_path, timeout=30)
    try:
        source.backup(target)
        target.commit()
    except Exception:
        target.close()
        source.close()
        try: os.remove(backup_path)
        except OSError: pass
        raise
    finally:
        try: target.close()
        except Exception: pass
        try: source.close()
        except Exception: pass
    if os.path.getsize(backup_path) <= 0:
        try: os.remove(backup_path)
        except OSError: pass
        raise RuntimeError('تعذر إنشاء نسخة احتياطية صالحة؛ أُوقفت المزامنة.')
    try:
        if os.name != 'nt': os.chmod(backup_path, 0o600)
    except OSError:
        pass
    return backup_path


@app.route('/api/admin/tmdb/sync-preview', methods=['POST'])
@admin_required
def admin_tmdb_sync_preview():
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify({'error': 'صيغة طلب المعاينة غير صحيحة.'}), 400
    try:
        limit = min(50, max(1, int(payload.get('limit', 50) or 50)))
        offset = max(0, min(1000000, int(payload.get('offset', 0) or 0)))
    except (TypeError, ValueError):
        return jsonify({'error': 'عدد العناصر أو موضع الدفعة غير صالح.'}), 400
    client = _tmdb_client()
    if not client.enabled:
        return jsonify({'error': 'اضبط مفتاح TMDb في إعدادات الخادم أولاً.'}), 400

    with get_db_connection() as conn:
        rows = conn.execute(
            """SELECT id,title,series_title,series_key,episode_title,type,year,description,country,duration,
                      tmdb_id,tmdb_media_type,tmdb_rating,tmdb_vote_count,original_title,age_rating,
                      cast_json,crew_json,genres_json,poster,backdrop,COALESCE(tmdb_sync_locked,0) AS tmdb_sync_locked
               FROM content_items WHERE tmdb_id IS NOT NULL AND tmdb_id > 0 ORDER BY id"""
        ).fetchall()

    all_groups = {}
    for row in rows:
        media_type = _tmdb_media_type_for_row(row)
        tmdb_id = int(row['tmdb_id'])
        key = f'{media_type}:{tmdb_id}'
        if key not in all_groups:
            all_groups[key] = {'key': key, 'tmdb_id': tmdb_id, 'media_type': media_type, 'rows': []}
        all_groups[key]['rows'].append(dict(row))
    eligible = [group for group in all_groups.values() if not any(int(row.get('tmdb_sync_locked') or 0) for row in group['rows'])]
    skipped_locked = len(all_groups) - len(eligible)
    preview_groups = eligible[offset:offset + limit]
    items, errors, cached_groups = [], [], {}
    labels = {
        'title': 'العنوان', 'year': 'السنة', 'description': 'الوصف', 'country': 'بلد الإنتاج',
        'duration': 'المدة', 'tmdb_rating': 'التقييم', 'tmdb_vote_count': 'عدد الأصوات',
        'original_title': 'العنوان الأصلي', 'age_rating': 'التصنيف العمري',
        'cast_json': 'طاقم التمثيل', 'crew_json': 'طاقم العمل', 'genres_json': 'الأنواع',
        'poster': 'البوستر', 'backdrop': 'الخلفية',
    }
    data_fields = ('year', 'description', 'country', 'duration', 'tmdb_rating', 'tmdb_vote_count',
                   'original_title', 'age_rating', 'cast_json', 'crew_json', 'genres_json')
    for index, group in enumerate(preview_groups):
        representative = group['rows'][0]
        series_row = group['media_type'] == 'tv' and bool(representative.get('series_key'))
        current_title = representative.get('series_title') if series_row else representative.get('title')
        try:
            metadata = client.get_by_id(group['tmdb_id'], group['media_type'], download_images=False)
            changed_fields = []
            if _metadata_values_differ(current_title, metadata.get('title')):
                changed_fields.append(labels['title'])
            for field in data_fields:
                if _metadata_values_differ(representative.get(field), metadata.get(field)):
                    changed_fields.append(labels[field])
            expected_poster = _tmdb_expected_image(group['tmdb_id'], metadata.get('_poster_path'), 'poster')
            expected_backdrop = _tmdb_expected_image(group['tmdb_id'], metadata.get('_backdrop_path'), 'backdrop')
            if _metadata_values_differ(representative.get('poster'), expected_poster):
                changed_fields.append(labels['poster'])
            if _metadata_values_differ(representative.get('backdrop'), expected_backdrop):
                changed_fields.append(labels['backdrop'])
            cached_groups[group['key']] = {
                'tmdb_id': group['tmdb_id'], 'media_type': group['media_type'],
                'ids': [row['id'] for row in group['rows']], 'metadata': metadata,
                'changed': bool(changed_fields),
            }
            items.append({
                'key': group['key'], 'current_title': current_title or '',
                'tmdb_title': metadata.get('title'), 'year_before': representative.get('year'),
                'year_after': metadata.get('year'), 'rating_before': representative.get('tmdb_rating'),
                'rating_after': metadata.get('tmdb_rating'), 'changed_fields': changed_fields,
                'changed': bool(changed_fields), 'records_count': len(group['rows']),
            })
        except TMDBError as exc:
            errors.append({'title': current_title or f"TMDb {group['tmdb_id']}", 'message': str(exc)})
        if index + 1 < len(preview_groups):
            time.sleep(0.25)

    token = secrets.token_urlsafe(30)
    with TMDB_SYNC_PREVIEWS_LOCK:
        now = time.time()
        for old_token in [key for key, value in TMDB_SYNC_PREVIEWS.items() if value.get('expires', 0) < now]:
            TMDB_SYNC_PREVIEWS.pop(old_token, None)
        TMDB_SYNC_PREVIEWS[token] = {'expires': now + 900, 'groups': cached_groups}
    return jsonify({
        'token': token, 'items': items, 'errors': errors,
        'eligible_groups': len(eligible), 'previewed_groups': len(preview_groups),
        'skipped_locked': skipped_locked, 'offset': offset,
        'more_available': offset + len(preview_groups) < len(eligible),
        'has_previous': offset > 0,
    })


@app.route('/api/admin/tmdb/sync-apply', methods=['POST'])
@admin_required
def admin_tmdb_sync_apply():
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify({'error': 'صيغة طلب التطبيق غير صحيحة.'}), 400
    token = str(payload.get('token') or '')
    selected = payload.get('selected')
    if not isinstance(selected, list) or not selected:
        return jsonify({'error': 'حدد سجلاً واحداً على الأقل من المعاينة.'}), 400
    with TMDB_SYNC_PREVIEWS_LOCK:
        preview = TMDB_SYNC_PREVIEWS.get(token)
    if not preview or preview.get('expires', 0) < time.time():
        return jsonify({'error': 'انتهت صلاحية المعاينة. أعد معاينة البيانات قبل التطبيق.'}), 409
    chosen_keys = list(dict.fromkeys(str(key)[:80] for key in selected))
    groups = [preview['groups'][key] for key in chosen_keys if key in preview['groups']]
    if len(groups) != len(chosen_keys):
        return jsonify({'error': 'تحتوي القائمة على عناصر خارج المعاينة؛ أعد المعاينة.'}), 400
    if len(groups) > 50:
        return jsonify({'error': 'الحد الأقصى 50 مجموعة في الدفعة الواحدة.'}), 400
    if any(not group.get('changed') for group in groups):
        return jsonify({'error': 'تتضمن القائمة مجموعة بلا فروق في المعاينة؛ أعد اختيار العناصر المتغيرة فقط.'}), 400

    def validate_groups(conn):
        for group in groups:
            ids = group['ids']
            placeholders = ','.join('?' for _ in ids)
            current = conn.execute(
                f"SELECT id,tmdb_id,tmdb_media_type,type,COALESCE(tmdb_sync_locked,0) AS tmdb_sync_locked FROM content_items WHERE id IN ({placeholders})",
                ids,
            ).fetchall()
            if len(current) != len(ids):
                return False
            for row in current:
                if int(row['tmdb_sync_locked'] or 0) or int(row['tmdb_id'] or 0) != group['tmdb_id']:
                    return False
                if _tmdb_media_type_for_row(row) != group['media_type']:
                    return False
        return True

    with get_db_connection() as conn:
        if not validate_groups(conn):
            return jsonify({'error': 'تغيّر أحد السجلات منذ المعاينة أو أصبح محمياً. أعد المعاينة قبل التطبيق.'}), 409
    try:
        backup_path = _create_tmdb_sync_backup()
    except (OSError, sqlite3.Error, RuntimeError) as exc:
        logger.exception('تعذر إنشاء نسخة احتياطية قبل مزامنة TMDb')
        return jsonify({'error': f'لم تُطبق أي تغييرات لأن النسخة الاحتياطية فشلت: {exc}'}), 500

    client = _tmdb_client()
    downloaded_images = {}
    for group in groups:
        metadata = group['metadata']
        try:
            poster = client._download_poster(metadata.get('_poster_path'), group['tmdb_id'])
            backdrop = client._download_backdrop(metadata.get('_backdrop_path'), group['tmdb_id'])
            downloaded_images[group['tmdb_id'], group['media_type']] = (poster, backdrop)
        except TMDBError:
            downloaded_images[group['tmdb_id'], group['media_type']] = (None, None)

    updated_rows = 0
    try:
        with get_db_connection() as conn:
            conn.execute('BEGIN IMMEDIATE')
            if not validate_groups(conn):
                conn.rollback()
                return jsonify({'error': f'تغيّرت البيانات بعد النسخ الاحتياطي؛ لم تُطبق المزامنة. النسخة الاحتياطية محفوظة: {backup_path}'}), 409
            for group in groups:
                metadata = group['metadata']
                poster, backdrop = downloaded_images.get((group['tmdb_id'], group['media_type']), (None, None))
                for content_id in group['ids']:
                    row = conn.execute(
                        'SELECT series_key FROM content_items WHERE id=? AND COALESCE(tmdb_sync_locked,0)=0',
                        (content_id,),
                    ).fetchone()
                    if not row:
                        continue
                    assignments, values = [], []
                    if group['media_type'] == 'tv' and row['series_key']:
                        assignments.append('series_title=COALESCE(?,series_title)')
                    else:
                        assignments.append('title=COALESCE(?,title)')
                    values.append(metadata.get('title'))
                    for column in ('year', 'description', 'country', 'duration', 'tmdb_rating', 'tmdb_vote_count',
                                   'original_title', 'age_rating', 'cast_json', 'crew_json', 'genres_json'):
                        assignments.append(f'{column}=COALESCE(?,{column})')
                        values.append(metadata.get(column))
                    assignments.extend(['poster=COALESCE(?,poster)', 'backdrop=COALESCE(?,backdrop)',
                                        'tmdb_media_type=?', 'tmdb_updated_at=?'])
                    values.extend([poster, backdrop, group['media_type'], metadata.get('tmdb_updated_at')])
                    values.extend([content_id, group['tmdb_id']])
                    cursor = conn.execute(
                        f"UPDATE content_items SET {', '.join(assignments)} WHERE id=? AND tmdb_id=? AND COALESCE(tmdb_sync_locked,0)=0",
                        values,
                    )
                    updated_rows += cursor.rowcount
            conn.commit()
        affected_ids = sorted({int(content_id) for group in groups for content_id in group['ids']})
        library_ids = set()
        with get_db_connection() as conn:
            for offset in range(0, len(affected_ids), 900):
                batch = affected_ids[offset:offset + 900]
                placeholders = ','.join('?' for _ in batch)
                library_ids.update(int(row['library_id']) for row in conn.execute(
                    f'SELECT DISTINCT library_id FROM content_items WHERE id IN ({placeholders}) AND library_id IS NOT NULL', batch
                ).fetchall())
        sidecar_results = []
        try:
            from media_metadata_service import sync_library_sidecars
            for affected_library_id in sorted(library_ids):
                sidecar_results.append({
                    'library_id': affected_library_id,
                    **sync_library_sidecars(DB_PATH, affected_library_id, posters_dir=POSTERS_FOLDER),
                })
        except Exception as exc:
            logger.warning('تعذر تحديث sidecars بعد مزامنة TMDb الجماعية: %s', exc, exc_info=True)
            sidecar_results.append({'status': 'failed', 'errors': [str(exc)]})
        with TMDB_SYNC_PREVIEWS_LOCK:
            TMDB_SYNC_PREVIEWS.pop(token, None)
        return jsonify({
            'ok': True, 'updated_groups': len(groups), 'updated_rows': updated_rows,
            'backup_path': backup_path, 'sidecar_sync': sidecar_results,
        })
    except Exception as exc:
        logger.exception('فشلت مزامنة TMDb الجماعية بعد إنشاء النسخة الاحتياطية')
        return jsonify({'error': f'تعذر إكمال المزامنة الجماعية؛ النسخة الاحتياطية متوفرة في: {backup_path}'}), 500


@app.route('/api/admin/tasks')
@admin_required
def admin_tasks_api():
    """حالة فحوص المكتبات منذ تشغيل الخادم الحالي."""
    with get_db_connection() as conn:
        libraries = conn.execute('SELECT id,name,root,enabled FROM libraries ORDER BY id DESC').fetchall()
    with SCAN_JOBS_LOCK:
        jobs = {key: dict(value) for key, value in SCAN_JOBS.items()}
    return jsonify([
        {
            'library_id': row['id'], 'library_name': row['name'],
            'status': jobs.get(row['id'], {}).get('status', 'idle'),
            'phase': jobs.get(row['id'], {}).get('phase', 'idle'),
            'processed': jobs.get(row['id'], {}).get('processed', 0),
            'found': jobs.get(row['id'], {}).get('found', 0),
            'added': jobs.get(row['id'], {}).get('added', 0),
            'updated': jobs.get(row['id'], {}).get('updated', 0),
            'removed': jobs.get(row['id'], {}).get('removed', 0),
            'origin': jobs.get(row['id'], {}).get('origin', 'manual'),
            'tmdb_enriched': jobs.get(row['id'], {}).get('tmdb_enriched', 0),
            'tmdb_failures': jobs.get(row['id'], {}).get('tmdb_failures', 0),
            'error': jobs.get(row['id'], {}).get('error'),
            'available': bool(row['enabled'] and os.path.isdir(row['root'])),
        }
        for row in libraries
    ])


@app.route('/api/admin/settings', methods=['GET', 'POST'])
@admin_required
def admin_settings_api():
    if request.method == 'GET':
        settings = load_settings()
        tmdb_status = tmdb_configuration()
        return jsonify({
            'admin_username': settings.get('admin_username', 'admin'),
            'storage': 'SQLite', 'library_mode': 'قراءة وبث من المسارات المحلية',
            'uploads_enabled': False, 'transcoding_enabled': False,
            'tmdb_configured': tmdb_status['configured'],
            'tmdb_source': tmdb_status['source'],
            'auto_sync_enabled': settings.get('auto_sync_enabled', True) is True,
            'auto_sync_interval_seconds': AUTO_SYNC_INTERVAL_SECONDS,
            'auto_sync_running': bool(AUTO_SYNC_THREAD and AUTO_SYNC_THREAD.is_alive()),
            'app_theme': get_app_theme_id(settings),
        })
    data = request.get_json(silent=True) or {}
    current_password = str(data.get('current_password') or '')
    new_password = str(data.get('new_password') or '')
    if len(new_password) < 10:
        return jsonify({'error': 'يجب أن تتكون كلمة المرور الجديدة من 10 أحرف على الأقل.'}), 400
    settings = load_settings()
    if not check_password_hash(settings.get('admin_password_hash', ''), current_password):
        return jsonify({'error': 'كلمة المرور الحالية غير صحيحة.'}), 403
    settings['admin_password_hash'] = generate_password_hash(new_password, method='pbkdf2:sha256')
    save_settings(settings)
    return jsonify({'success': True, 'message': 'تم تحديث كلمة مرور المدير.'})



def _get_update_tray_manager():
    tray = globals().get('tray_manager')
    return tray if tray is not None and hasattr(tray, 'get_update_status') else None


@app.route('/api/admin/updates/status', methods=['GET'])
@admin_required
def admin_updates_status():
    tray = _get_update_tray_manager()
    if tray:
        return jsonify(tray.get_update_status())
    return jsonify({
        'phase': 'idle', 'status': 'idle', 'release': None,
        'downloaded_bytes': 0, 'total_bytes': 0, 'percentage': 0.0,
        'speed_bytes_per_second': 0.0, 'remaining_seconds': None,
        'error': None, 'started_at': None, 'updated_at': None,
        'completed_at': None, 'current_version': read_local_version(APP_HOME),
        'latest_version': None, 'history': [],
    })


@app.route('/api/admin/updates/check', methods=['POST'])
@admin_required
def admin_updates_check():
    tray = _get_update_tray_manager()
    if not tray:
        return jsonify({'ok': False, 'error': 'مدير التحديث غير متاح في هذه العملية.'}), 503
    try:
        return jsonify({'ok': True, **tray.admin_check_updates()})
    except Exception as exc:
        logger.warning('فشل بدء فحص التحديثات: %s', exc)
        return jsonify({'ok': False, 'error': 'تعذر بدء فحص التحديثات.'}), 500


@app.route('/api/admin/updates/confirm', methods=['POST'])
@admin_required
def admin_updates_confirm():
    tray = _get_update_tray_manager()
    if not tray:
        return jsonify({'ok': False, 'error': 'مدير التحديث غير متاح في هذه العملية.'}), 503
    try:
        status = tray.admin_confirm_update()
        release = status.get('release') or {}
        expected_version = str(status.get('latest_version') or release.get('version') or '').strip().removeprefix('v')
        if status.get('status') != 'update_available' or not expected_version:
            return jsonify({'ok': False, 'error': 'لا يوجد إصدار متاح مؤهل للتحديث حاليًا.'}), 409
        now = time.time()
        for old_token, record in list(UPDATE_CONFIRMATIONS.items()):
            if record.get('expires_at', 0) < now:
                UPDATE_CONFIRMATIONS.pop(old_token, None)
        token = secrets.token_urlsafe(32)
        UPDATE_CONFIRMATIONS[token] = {
            'expires_at': now + UPDATE_CONFIRMATION_TTL_SECONDS,
            'expected_version': expected_version,
            'session_user': _database_backup_admin_identity(),
        }
        return jsonify({'ok': True, 'confirmation_token': token,
                        'expected_version': expected_version,
                        'expires_in': UPDATE_CONFIRMATION_TTL_SECONDS})
    except Exception as exc:
        logger.warning('فشل تأكيد التحديث: %s', exc)
        return jsonify({'ok': False, 'error': 'تعذر تأكيد التحديث.'}), 500


@app.route('/api/admin/updates/start', methods=['POST'])
@admin_required
def admin_updates_start():
    tray = _get_update_tray_manager()
    if not tray:
        return jsonify({'ok': False, 'error': 'مدير التحديث غير متاح في هذه العملية.'}), 503
    data = request.get_json(silent=True) or {}
    if data.get('confirmed') is not True:
        return jsonify({'ok': False, 'error': 'يلزم تأكيد بدء التحديث.'}), 400
    token = str(data.get('confirmation_token') or '')
    expected_version = str(data.get('expected_version') or '').strip().removeprefix('v')
    if not token or not expected_version:
        return jsonify({'ok': False, 'error': 'معلومات التأكيد أو الإصدار المتوقع مفقودة.'}), 400
    confirmation = UPDATE_CONFIRMATIONS.get(token)
    if not confirmation:
        return jsonify({'ok': False, 'error': 'رمز التأكيد غير صالح.'}), 403
    now = time.time()
    if confirmation.get('expires_at', 0) < now:
        UPDATE_CONFIRMATIONS.pop(token, None)
        return jsonify({'ok': False, 'error': 'انتهت صلاحية تأكيد التحديث؛ أعد التأكيد.'}), 410
    if confirmation.get('session_user') != _database_backup_admin_identity():
        UPDATE_CONFIRMATIONS.pop(token, None)
        return jsonify({'ok': False, 'error': 'رمز التأكيد مرتبط بجلسة إدارة أخرى.'}), 403
    confirmed_version = str(confirmation.get('expected_version') or '').removeprefix('v')
    if not hmac.compare_digest(expected_version, confirmed_version):
        return jsonify({'ok': False, 'error': 'الإصدار المتوقع لا يطابق تأكيد التحديث.'}), 409
    UPDATE_CONFIRMATIONS.pop(token, None)
    try:
        return jsonify({'ok': True, **tray.admin_start_update()})
    except Exception as exc:
        logger.warning('فشل بدء التحديث: %s', exc)
        return jsonify({'ok': False, 'error': 'تعذر بدء التحديث.'}), 500
    tray = _get_update_tray_manager()
    if not tray:
        return jsonify({'ok': False, 'error': 'مدير التحديث غير متاح في هذه العملية.'}), 503
    try:
        return jsonify({'ok': True, **tray.admin_start_update()})
    except Exception as exc:
        logger.warning('فشل بدء التحديث: %s', exc)
        return jsonify({'ok': False, 'error': 'تعذر بدء التحديث.'}), 500


@app.route('/api/admin/updates/history', methods=['GET'])
@admin_required
def admin_updates_history():
    tray = _get_update_tray_manager()
    if not tray:
        return jsonify({'history': []})
    tray = _get_update_tray_manager()
    if not tray:
        return jsonify({'history': []})
    try:
        limit = max(1, min(int(request.args.get('limit', '50')), 50))
    except (TypeError, ValueError):
        limit = 50
    return jsonify({'history': tray.get_update_history(limit)})


@app.route('/api/admin/updates/settings', methods=['GET', 'POST'])
@admin_required
def admin_updates_settings():
    tray = _get_update_tray_manager()
    if request.method == 'GET':
        if tray:
            return jsonify(tray.get_update_settings())
        settings = load_settings()
        return jsonify({
            'auto_check_enabled': settings.get('update_auto_check_enabled', True) is True,
            'check_interval_hours': max(1, min(int(settings.get('update_check_interval_hours', 12) or 12), 168)),
        })
    data = request.get_json(silent=True) or {}
    if tray:
        try:
            return jsonify(tray.set_update_settings(data))
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
    settings = load_settings()
    if 'auto_check_enabled' in data:
        settings['update_auto_check_enabled'] = bool(data['auto_check_enabled'])
    if 'check_interval_hours' in data:
        try:
            hours = int(data['check_interval_hours'])
        except (TypeError, ValueError):
            return jsonify({'error': 'check_interval_hours must be an integer'}), 400
        settings['update_check_interval_hours'] = max(1, min(hours, 168))
    save_settings(settings)
    return jsonify({
        'auto_check_enabled': settings.get('update_auto_check_enabled', True) is True,
        'check_interval_hours': settings.get('update_check_interval_hours', 12),
    })


@app.route('/api/theme', methods=['GET'])
def public_theme_api():
    settings = load_settings()
    theme_id = get_app_theme_id(settings)
    return jsonify({'theme_id': theme_id, 'theme_name': APP_THEME_CHOICES[theme_id]})


@app.route('/api/admin/theme', methods=['POST'])
@admin_required
def update_app_theme_api():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'إعداد الثيم غير صالح.'}), 400
    theme_id = str(data.get('theme_id') or '').strip().lower()
    if theme_id not in APP_THEME_CHOICES:
        return jsonify({'error': 'الثيم المحدد غير موجود.'}), 400
    settings = load_settings()
    settings['app_theme'] = theme_id
    save_settings(settings)
    return jsonify({'success': True, 'theme_id': theme_id, 'theme_name': APP_THEME_CHOICES[theme_id]})


@app.route('/service-worker.js', methods=['GET'])
def pwa_service_worker():
    response = send_from_directory(app.static_folder, 'service-worker.js', mimetype='application/javascript')
    response.headers['Service-Worker-Allowed'] = '/'
    response.headers['Cache-Control'] = 'no-cache'
    return response


@app.route('/api/push/config', methods=['GET'])
def push_config_api():
    # Keep this endpoint available even when VAPID is not configured; the PWA
    # then disables its notification button without logging a 404.
    public_key = str(os.environ.get('VAPID_PUBLIC_KEY') or '').strip()
    enabled = bool(public_key and os.environ.get('VAPID_PRIVATE_KEY') and os.environ.get('VAPID_SUBJECT'))
    return jsonify({'enabled': enabled, 'public_key': public_key if enabled else ''})


def _valid_push_endpoint(value):
    if not isinstance(value, str) or not value or len(value) > 2048 or any(ord(ch) < 0x21 for ch in value):
        return False
    try:
        parsed = urlsplit(value)
        return parsed.scheme.lower() == 'https' and bool(parsed.hostname) and not parsed.username and not parsed.password
    except ValueError:
        return False


def _valid_push_key(value, expected_length):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]+={0,2}', value):
        return False
    try:
        decoded = base64.urlsafe_b64decode(value + '=' * ((4 - len(value) % 4) % 4))
        return len(decoded) == expected_length
    except (ValueError, base64.binascii.Error):
        return False


def _load_push_subscriptions():
    try:
        with open(PUSH_SUBSCRIPTIONS_FILE, 'r', encoding='utf-8') as handle:
            data = json.load(handle)
        return [item for item in data if isinstance(item, dict) and item.get('endpoint')] if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError, UnicodeError):
        return []


def _save_push_subscriptions(items):
    directory = os.path.dirname(PUSH_SUBSCRIPTIONS_FILE)
    os.makedirs(directory, exist_ok=True)
    temporary = None
    try:
        fd, temporary = tempfile.mkstemp(prefix='.push-subscriptions-', suffix='.tmp', dir=directory)
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(items, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, PUSH_SUBSCRIPTIONS_FILE)
        temporary = None
    finally:
        if temporary:
            try:
                os.remove(temporary)
            except OSError:
                pass


@app.route('/api/push/subscribe', methods=['POST'])
def push_subscribe_api():
    config = push_config_api().get_json()
    if not config.get('enabled'):
        return jsonify({'error': 'إشعارات Push غير مهيأة على الخادم.'}), 503
    data = request.get_json(silent=True)
    keys = data.get('keys') if isinstance(data, dict) and isinstance(data.get('keys'), dict) else {}
    endpoint, p256dh, auth = (data or {}).get('endpoint'), keys.get('p256dh'), keys.get('auth')
    if not (_valid_push_endpoint(endpoint) and _valid_push_key(p256dh, 65) and _valid_push_key(auth, 16)):
        return jsonify({'error': 'بيانات اشتراك الإشعارات غير صالحة.'}), 400
    subscription = {'endpoint': endpoint, 'expirationTime': data.get('expirationTime'),
                    'keys': {'p256dh': p256dh, 'auth': auth}}
    with PUSH_SUBSCRIPTIONS_LOCK:
        items = [item for item in _load_push_subscriptions() if item.get('endpoint') != endpoint]
        items.append(subscription)
        _save_push_subscriptions(items)
    return jsonify({'success': True})


@app.route('/api/push/unsubscribe', methods=['POST'])
def push_unsubscribe_api():
    data = request.get_json(silent=True) or {}
    endpoint = data.get('endpoint')
    if not _valid_push_endpoint(endpoint):
        return jsonify({'error': 'عنوان اشتراك الإشعارات غير صالح.'}), 400
    with PUSH_SUBSCRIPTIONS_LOCK:
        _save_push_subscriptions([item for item in _load_push_subscriptions() if item.get('endpoint') != endpoint])
    return jsonify({'success': True})


def _push_vapid_config():
    public_key = str(os.environ.get('VAPID_PUBLIC_KEY') or '').strip()
    private_key = str(os.environ.get('VAPID_PRIVATE_KEY') or '').strip()
    subject = str(os.environ.get('VAPID_SUBJECT') or '').strip()
    return public_key, private_key, subject


def push_is_enabled():
    public_key, private_key, subject = _push_vapid_config()
    return bool(public_key and private_key and subject and webpush)


@app.route('/api/admin/push/info', methods=['GET'])
@admin_required
def admin_push_info():
    public_key, _, _ = _push_vapid_config()
    return jsonify({
        'enabled': push_is_enabled(),
        'library_installed': webpush is not None,
        'vapid_configured': bool(public_key),
        'subscribers': len(_load_push_subscriptions()),
    })


@app.route('/api/admin/push/send', methods=['POST'])
@admin_required
def admin_push_send_api():
    if not push_is_enabled():
        return jsonify({'error': 'إشعارات Push غير مهيأة. تحقق من VAPID_PUBLIC_KEY وVAPID_PRIVATE_KEY وVAPID_SUBJECT في ملف .env.'}), 503
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'بيانات الإشعار غير صالحة.'}), 400
    title = str(data.get('title') or 'MarzouqiFlix').strip()
    body = str(data.get('body') or '').strip()
    target_url = str(data.get('url') or '/').strip()
    if len(title) > 120:
        return jsonify({'error': 'عنوان الإشعار يتجاوز الحد الأقصى (120 حرفاً).'}), 400
    if not body:
        return jsonify({'error': 'اكتب نص الإشعار أولاً.'}), 400
    if len(body) > 500:
        return jsonify({'error': 'نص الإشعار يتجاوز الحد الأقصى (500 حرف).'}), 400
    if (len(target_url) > 500 or not target_url.startswith('/') or target_url.startswith('//')
            or '\\' in target_url or any(ord(ch) < 0x20 for ch in target_url)):
        return jsonify({'error': 'الرابط يجب أن يكون مساراً داخلياً يبدأ بشرطة مائلة واحدة.'}), 400
    if urlsplit(target_url).scheme or urlsplit(target_url).netloc:
        return jsonify({'error': 'الرابط يجب أن يكون داخلياً ضمن التطبيق.'}), 400
    _, private_key, subject = _push_vapid_config()
    logo_url = f'/static/img/logo.png?v={time.time_ns()}'
    payload = json.dumps({'title': title or 'MarzouqiFlix', 'body': body, 'url': target_url, 'icon': logo_url}, ensure_ascii=False)
    subscriptions = _load_push_subscriptions()
    if not subscriptions:
        return jsonify({'error': 'لا يوجد مستخدمون مشتركون في الإشعارات بعد.'}), 400
    total = len(subscriptions)
    removed_endpoints, sent, removed, failed = set(), 0, 0, 0
    for subscription in subscriptions:
        try:
            webpush(subscription_info=subscription, data=payload,
                    vapid_private_key=private_key, vapid_claims={'sub': subject})
            sent += 1
        except WebPushException as exc:
            status_code = getattr(getattr(exc, 'response', None), 'status_code', None)
            if status_code in {404, 410}:
                removed += 1
                removed_endpoints.add(subscription.get('endpoint'))
            else:
                failed += 1
        except Exception:
            failed += 1
    if removed_endpoints:
        with PUSH_SUBSCRIPTIONS_LOCK:
            current = _load_push_subscriptions()
            _save_push_subscriptions([item for item in current if item.get('endpoint') not in removed_endpoints])
    return jsonify({'success': True, 'sent': sent, 'failed': failed, 'removed': removed, 'total': total})


@app.route('/api/admin/logo', methods=['POST'])
@admin_required
def admin_logo_upload():
    file = request.files.get('logo')
    if file is None or not (file.filename or '').strip():
        return jsonify({'error': 'اختر ملف صورة للشعار أولاً.'}), 400
    extension = os.path.splitext(secure_filename(file.filename))[1].lower()
    if extension not in {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp'}:
        return jsonify({'error': 'صيغة الشعار المدعومة: PNG أو JPG أو WebP أو GIF أو BMP.'}), 400
    data = file.read()
    if not data:
        return jsonify({'error': 'ملف الشعار فارغ.'}), 400
    if len(data) > 2 * 1024 * 1024:
        return jsonify({'error': 'حجم الشعار يتجاوز الحد الأقصى (2 ميغابايت).'}), 400
    try:
        from PIL import Image, ImageOps
        from io import BytesIO
        with Image.open(BytesIO(data)) as source:
            source.seek(0)
            source.load()
            if min(source.size) < 16 or max(source.size) > 4096:
                return jsonify({'error': 'أبعاد الشعار غير مناسبة (من 16 إلى 4096 بكسل).'}), 400
            original = source.convert('RGBA')
            original.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
            output = BytesIO()
            original.save(output, format='PNG', optimize=True)
            branding_dir = APP_HOME / 'data' / 'branding'
            branding_dir.mkdir(parents=True, exist_ok=True)
            images = {str(branding_dir / 'logo.png'): output.getvalue()}
            for size in (96, 144, 180, 192, 384, 512):
                canvas = Image.new('RGBA', (size, size), (0, 0, 0, 0))
                icon = ImageOps.contain(original, (int(size * 0.82), int(size * 0.82)), Image.Resampling.LANCZOS)
                canvas.alpha_composite(icon, ((size - icon.width) // 2, (size - icon.height) // 2))
                icon_output = BytesIO()
                canvas.save(icon_output, format='PNG', optimize=True)
                images[str(branding_dir / f'app-icon-{size}.png')] = icon_output.getvalue()
    except ImportError:
        return jsonify({'error': 'مكتبة Pillow مطلوبة لمعالجة الشعار. أعد تشغيل run_app.bat لتثبيت الاعتماديات.'}), 503
    except Exception:
        return jsonify({'error': 'تعذر قراءة ملف الصورة. جرّب صورة أخرى سليمة.'}), 400
    temporary_files = []
    try:
        for target, image_data in images.items():
            fd, temporary = tempfile.mkstemp(prefix='.brand-', suffix='.tmp', dir=os.path.dirname(target))
            temporary_files.append((temporary, target))
            with os.fdopen(fd, 'wb') as handle:
                handle.write(image_data)
                handle.flush()
                os.fsync(handle.fileno())
        for temporary, target in temporary_files:
            os.replace(temporary, target)
    except OSError:
        for temporary, _target in temporary_files:
            try:
                os.unlink(temporary)
            except OSError:
                pass
        logger.exception('تعذر تحديث شعار التطبيق وأيقوناته.')
        return jsonify({'error': 'تعذر حفظ الشعار أو إحدى أيقونات التطبيق على الخادم.'}), 500
    return jsonify({'success': True, 'url': f'/static/img/logo.png?v={int(time.time())}', 'icons_updated': len(images) - 1})


@app.route('/api/admin/auto-sync', methods=['POST'])
@admin_required
def update_auto_sync_settings():
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get('enabled'), bool):
        return jsonify({'error': 'إعداد المزامنة التلقائية غير صالح.'}), 400
    settings = load_settings()
    settings['auto_sync_enabled'] = data['enabled']
    save_settings(settings)
    if data['enabled']:
        start_auto_sync_scheduler()
    return jsonify({
        'success': True,
        'enabled': data['enabled'],
        'interval_seconds': AUTO_SYNC_INTERVAL_SECONDS,
        'message': 'تم تفعيل الفحص التلقائي كل دقيقة.' if data['enabled'] else 'تم إيقاف الفحص التلقائي.',
    })


def _safe_backup_filename(value):
    name = str(value or '').strip()
    return name if re.fullmatch(r'library-[A-Za-z0-9_-]{1,180}\.sqlite3', name) else None


def _database_backup_admin_identity():
    return str(session.get('username') or load_settings().get('admin_username') or 'admin')


def _backup_directory():
    return str(get_backup_directory(DB_PATH))


@app.route('/api/admin/backups', methods=['GET'])
@admin_required
def admin_database_backups_api():
    options = _database_backup_settings()
    backup_dir = _backup_directory()
    os.makedirs(backup_dir, exist_ok=True)
    rows = []
    for path in sorted(glob.glob(os.path.join(backup_dir, 'library-*.sqlite3')),
                       key=lambda value: os.path.getmtime(value), reverse=True)[:1000]:
        name = os.path.basename(path)
        if not _safe_backup_filename(name) or not os.path.isfile(path):
            continue
        try:
            stat = os.stat(path)
        except OSError:
            continue
        rows.append({
            'filename': name,
            'size_bytes': stat.st_size,
            'created_at': datetime.fromtimestamp(stat.st_mtime, yemen_tzinfo()).isoformat(timespec='minutes'),
            'kind': ('نسخة قبل إضافة محتوى' if name.startswith('library-auto-new-content-') else
                     'نسخة مجدولة' if name.startswith('library-auto-scheduled-') or name.startswith('library-auto-') else
                     'نسخة يدوية' if name.startswith('library-manual-') else
                     'نسخة قبل استعادة سابقة' if name.startswith('library-before-restore-') else
                     'نسخة قبل مزامنة TMDb' if name.startswith('library-before-tmdb-sync-') else 'نسخة أخرى'),
        })
    scheduled = [row for row in rows if row['filename'].startswith('library-auto-scheduled-')]
    last_scheduled = scheduled[0]['created_at'] if scheduled else None
    with DB_BACKUP_STATUS_LOCK:
        status = dict(DB_BACKUP_STATUS)
    status.pop('last_error', None) if status.get('status') != 'failed' else None
    return jsonify({
        **options,
        'enabled': options['enabled'],
        'on_new_content': options['on_new_content'],
        'interval_hours': options['interval_hours'],
        'keep_count': options['keep_count'],
        'scheduler_running': bool(AUTO_SYNC_THREAD and AUTO_SYNC_THREAD.is_alive()),
        'last_scheduled_at': last_scheduled,
        'backup_status': status,
        'backups': rows,
    })


@app.route('/api/admin/backups/settings', methods=['POST'])
@admin_required
def save_database_backup_settings_api():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'إعدادات النسخ الاحتياطي غير صالحة.'}), 400
    enabled = data.get('enabled')
    on_new_content = data.get('on_new_content')
    interval = data.get('interval_hours')
    keep = data.get('keep_count')
    if not isinstance(enabled, bool) or not isinstance(on_new_content, bool):
        return jsonify({'error': 'يجب تحديد حالتي الجدولة والنسخ عند إضافة المحتوى.'}), 400
    if isinstance(interval, bool) or not isinstance(interval, int) or not 1 <= interval <= 720:
        return jsonify({'error': 'الفترة يجب أن تكون بين ساعة و720 ساعة.'}), 400
    if isinstance(keep, bool) or not isinstance(keep, int) or not 1 <= keep <= 1000:
        return jsonify({'error': 'عدد النسخ المحتفظ بها يجب أن يكون بين 1 و1000.'}), 400
    settings = load_settings()
    settings.update({
        'database_backup_enabled': enabled,
        'database_backup_on_new_content': on_new_content,
        'database_backup_interval_hours': interval,
        'database_backup_keep_count': keep,
    })
    save_settings(settings)
    return jsonify({'success': True, 'message': 'تم حفظ إعدادات النسخ الاحتياطي.'})


@app.route('/api/admin/backups/create', methods=['POST'])
@admin_required
def create_manual_database_backup_api():
    try:
        path = _perform_managed_database_backup('manual')
    except Exception as exc:
        logger.exception('تعذر إنشاء نسخة قاعدة البيانات بطلب المدير')
        return jsonify({'error': 'تعذر إنشاء نسخة سليمة؛ تحقق من سجل الخادم ومن سلامة قاعدة البيانات.'}), 500
    return jsonify({'success': True, 'filename': os.path.basename(path),
                    'message': 'أُنشئت النسخة واجتازت فحص سلامة SQLite.'})


@app.route('/api/admin/backups/restore-preview', methods=['POST'])
@admin_required
def preview_database_restore_api():
    data = request.get_json(silent=True)
    filename = _safe_backup_filename(data.get('filename') if isinstance(data, dict) else None)
    if not filename:
        return jsonify({'error': 'اسم النسخة الاحتياطية غير صالح.'}), 400
    backup_path = os.path.realpath(os.path.join(_backup_directory(), filename))
    if os.path.dirname(backup_path) != _backup_directory() or not os.path.isfile(backup_path):
        return jsonify({'error': 'النسخة الاحتياطية غير موجودة.'}), 404
    valid, details = check_database_integrity(backup_path)
    if not valid:
        return jsonify({'error': 'هذه النسخة لم تجتز فحص سلامة SQLite؛ لن يمكن استعادتها.',
                        'details': details[:5]}), 400
    try:
        stat = os.stat(backup_path)
    except OSError:
        return jsonify({'error': 'تعذر قراءة ملف النسخة الاحتياطية.'}), 404
    token = secrets.token_urlsafe(32)
    now = time.time()
    with DB_RESTORE_CONDITION:
        for old_token, record in list(DB_RESTORE_CONFIRMATIONS.items()):
            if record.get('expires_at', 0) < now:
                DB_RESTORE_CONFIRMATIONS.pop(old_token, None)
        DB_RESTORE_CONFIRMATIONS[token] = {
            'filename': filename, 'expires_at': now + 300,
            'session_user': _database_backup_admin_identity(),
        }
    return jsonify({'valid': True, 'filename': filename, 'confirmation_token': token,
                    'size_bytes': stat.st_size,
                    'message': 'اجتازت النسخة فحص السلامة. يلزم تأكيد إضافي قبل الاستبدال.'})


@app.route('/api/admin/backups/restore', methods=['POST'])
@admin_required
def admin_database_restore_api():
    global DB_RESTORE_IN_PROGRESS, DB_RESTORE_STATUS, DB_RESTORE_AUTO_SYNC_ENABLED, DB_RESTORE_CLEANUP_DONE
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'بيانات طلب الاستعادة غير صالحة.'}), 400
    filename = _safe_backup_filename(data.get('filename'))
    token = str(data.get('confirmation_token') or '')
    password = str(data.get('password') or '')
    settings = load_settings()
    if not filename or not password or not check_password_hash(settings.get('admin_password_hash', ''), password):
        return jsonify({'error': 'يلزم اختيار نسخة صحيحة وإدخال كلمة مرور المدير الصحيحة.'}), 401
    with DB_RESTORE_CONDITION:
        confirmation = DB_RESTORE_CONFIRMATIONS.get(token)
        if (not confirmation or confirmation.get('filename') != filename or
                confirmation.get('expires_at', 0) < time.time() or
                confirmation.get('session_user') != _database_backup_admin_identity()):
            DB_RESTORE_CONFIRMATIONS.pop(token, None)
            return jsonify({'error': 'انتهت معاينة الاستعادة أو لم تطابق النسخة. أعد معاينة النسخة.'}), 400
        if DB_RESTORE_IN_PROGRESS:
            return jsonify({'error': 'توجد عملية استعادة أخرى قيد التنفيذ.'}), 409
        with SCAN_JOBS_LOCK:
            running_scans = [str(library_id) for library_id, job in SCAN_JOBS.items()
                             if job.get('status') == 'running']
        if running_scans:
            return jsonify({'error': 'أوقف فحص المكتبة الجاري وانتظر اكتماله قبل استعادة قاعدة البيانات.'}), 409
        DB_RESTORE_IN_PROGRESS = True
        DB_RESTORE_CLEANUP_DONE = False
        DB_RESTORE_AUTO_SYNC_ENABLED = load_settings().get('auto_sync_enabled', True) is True
        DB_RESTORE_CONFIRMATIONS.pop(token, None)
        DB_RESTORE_STATUS = {'status': 'waiting', 'filename': filename,
                             'started_at': yemen_now().isoformat(timespec='seconds')}

    stopped = stop_auto_sync_scheduler(timeout=45.0)
    if not stopped:
        _cleanup_restore_and_resume_auto_sync()
        DB_RESTORE_STATUS = {'status': 'failed', 'filename': filename,
                             'error': 'تعذر إيقاف المزامنة التلقائية قبل الاستعادة.'}
        return jsonify({'error': 'تعذر إيقاف المزامنة التلقائية قبل الاستعادة.'}), 409

    deadline = time.monotonic() + 120
    timed_out = False
    with DB_RESTORE_CONDITION:
        while DB_ACTIVE_REQUESTS:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                DB_RESTORE_STATUS = {'status': 'failed', 'filename': filename,
                                     'error': 'لم تنتهِ الطلبات النشطة خلال المهلة.'}
                timed_out = True
                break
            DB_RESTORE_CONDITION.wait(min(remaining, 1.0))

    if timed_out:
        _cleanup_restore_and_resume_auto_sync()
        return jsonify({'error': 'تعذر إيقاف استخدام قاعدة البيانات مؤقتًا؛ أعد المحاولة عند خمول التطبيق.'}), 409

    backup_path = os.path.realpath(os.path.join(_backup_directory(), filename))
    try:
        if os.path.dirname(backup_path) != _backup_directory():
            raise ValueError('مسار النسخة المختارة غير مسموح.')
        valid, details = check_database_integrity(backup_path)
        if not valid:
            raise sqlite3.DatabaseError('النسخة لم تعد سليمة: ' + '; '.join(details[:5]))
        DB_RESTORE_STATUS = {'status': 'restoring', 'filename': filename}
        with BACKUP_LOCK:
            preservation_dir = restore_database_backup(DB_PATH, backup_path)
            # Apply schema migrations from the selected snapshot before reopening requests.
            init_database()
            init_library_schema(DB_PATH)
        DB_RESTORE_STATUS = {'status': 'success', 'filename': filename,
                             'integrity': 'ok',
                             'preservation_folder': os.path.basename(preservation_dir),
                             'finished_at': yemen_now().isoformat(timespec='seconds')}
        with DB_BACKUP_STATUS_LOCK:
            DB_BACKUP_STATUS.update({'status': 'idle', 'last_error': None,
                                     'last_path': None, 'last_reason': None})
    except Exception as exc:
        logger.exception('فشلت استعادة قاعدة البيانات من لوحة الإدارة')
        DB_RESTORE_STATUS = {'status': 'failed', 'filename': filename,
                             'error': f'{type(exc).__name__}: {exc}'}
        _cleanup_restore_and_resume_auto_sync()
        return jsonify({'error': 'تعذرت الاستعادة أو فشلت خطوة التهيئة بعد الاستعادة. راجع سجل الخادم واحتفظ بمجلد الحفظ السابق.',
                        'details': f'{type(exc).__name__}: {exc}'}), 500

    _cleanup_restore_and_resume_auto_sync()
    return jsonify({'success': True, **DB_RESTORE_STATUS,
                    'message': 'تمت الاستعادة واجتازت قاعدة البيانات فحص السلامة. النسخ الاحتياطي يخص فهرس SQLite فقط.'})


@app.route('/api/admin/backups/restore-status', methods=['GET'])
@admin_required
def admin_database_restore_status_api():
    with DB_RESTORE_CONDITION:
        return jsonify(dict(DB_RESTORE_STATUS))


@app.route('/api/admin/settings/tmdb', methods=['POST'])
@admin_required
def save_tmdb_settings():
    if os.environ.get('TMDB_KEY') or os.environ.get('TMDB_API_KEY') or os.environ.get('TMDB_BEARER'):
        return jsonify({'error': 'مفتاح TMDb مضبوط في ملف البيئة؛ لا يمكن استبداله من اللوحة.'}), 409
    data = request.get_json(silent=True) or {}
    settings = load_settings()
    if data.get('clear') is True:
        settings.pop('tmdb_api_key', None)
        settings.pop('tmdb_bearer', None)
        settings.pop('api_key', None)
        save_settings(settings)
        return jsonify({'success': True, 'configured': False, 'message': 'أُزيل مفتاح TMDb المحفوظ.'})
    api_key = str(data.get('api_key') or '').strip()
    bearer = str(data.get('bearer_token') or '').strip()
    if bool(api_key) == bool(bearer):
        return jsonify({'error': 'أدخل مفتاح API v3 أو رمز Bearer v4 واحداً فقط.'}), 400
    if (api_key and len(api_key) > 256) or (bearer and len(bearer) > 2048):
        return jsonify({'error': 'قيمة مفتاح TMDb أطول من الحد المسموح.'}), 400
    if any(ord(char) > 127 for char in api_key + bearer) or any(char in api_key + bearer for char in '\r\n\\/'):
        return jsonify({'error': 'اعتماد TMDb غير صالح. أدخل مفتاح API أو Bearer فقط، وليس مسار مجلد.'}), 400
    settings.pop('tmdb_api_key', None)
    settings.pop('tmdb_bearer', None)
    if api_key:
        settings['tmdb_api_key'] = api_key
    else:
        settings['tmdb_bearer'] = bearer
    save_settings(settings)
    return jsonify({'success': True, 'configured': True, 'message': 'حُفظ مفتاح TMDb محلياً. أعد فحص المكتبة لجلب البيانات الناقصة.'})


@app.route('/api/admin/homepage-settings', methods=['GET', 'POST'])
@admin_required
def admin_homepage_settings_api():
    if request.method == 'GET':
        return jsonify(get_homepage_config())
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'صيغة إعدادات الصفحة الرئيسية غير صالحة.'}), 400
    sections = data.get('sections')
    known = {entry['id'] for entry in DEFAULT_HOMEPAGE_SECTIONS}
    if not isinstance(sections, list) or len(sections) != len(known):
        return jsonify({'error': 'قائمة أقسام الصفحة الرئيسية غير صالحة.'}), 400
    cleaned, seen = [], set()
    for item in sections:
        if not isinstance(item, dict):
            return jsonify({'error': 'بيانات أحد أقسام الصفحة الرئيسية غير صالحة.'}), 400
        section_id = item.get('id')
        title = str(item.get('title') or '').strip()
        enabled = item.get('enabled')
        if not isinstance(section_id, str) or section_id not in known or section_id in seen or not title or len(title) > 80 or not isinstance(enabled, bool):
            return jsonify({'error': 'تحقق من معرّفات الأقسام وعناوينها وخيارات إظهارها.'}), 400
        seen.add(section_id)
        cleaned.append({'id': section_id, 'title': title, 'enabled': enabled})
    show_categories = data.get('show_categories')
    if seen != known or not isinstance(show_categories, bool):
        return jsonify({'error': 'إعداد عرض التصنيفات غير صالح أو توجد أقسام ناقصة.'}), 400
    category_candidates = homepage_category_candidates()
    known_category_ids = {item['id'] for item in category_candidates}
    category_sections = data.get('category_sections')
    if category_sections is None:
        category_sections = [{'id': item['id'], 'enabled': True} for item in category_candidates]
    if not isinstance(category_sections, list) or len(category_sections) != len(known_category_ids):
        return jsonify({'error': 'قائمة التصنيفات الفرعية في الصفحة الرئيسية غير صالحة.'}), 400
    cleaned_categories, seen_category_ids = [], set()
    for item in category_sections:
        if not isinstance(item, dict):
            return jsonify({'error': 'بيانات أحد التصنيفات الفرعية غير صالحة.'}), 400
        try:
            category_id = int(item.get('id'))
        except (TypeError, ValueError):
            return jsonify({'error': 'معرّف أحد التصنيفات الفرعية غير صالح.'}), 400
        enabled = item.get('enabled')
        if category_id not in known_category_ids or category_id in seen_category_ids or not isinstance(enabled, bool):
            return jsonify({'error': 'تحقق من معرّفات التصنيفات الفرعية وخيارات إظهارها.'}), 400
        seen_category_ids.add(category_id)
        cleaned_categories.append({'id': category_id, 'enabled': enabled})
    if seen_category_ids != known_category_ids:
        return jsonify({'error': 'توجد تصنيفات فرعية ناقصة من الإعدادات.'}), 400
    settings = load_settings()
    settings['homepage_sections'] = cleaned
    settings['homepage_category_sections'] = cleaned_categories
    settings['homepage_show_categories'] = show_categories
    save_settings(settings)
    return jsonify({'success': True, **get_homepage_config()})


@app.route('/api/admin/errors')
@admin_required
def admin_error_log_api():
    limit = max(1, min(int(request.args.get('limit', '50') or '50'), 200))
    return jsonify({'entries': read_errors(APP_HOME / 'logs', limit=limit)})

# === التصنيفات وأنواع المحتوى ===
@app.route('/api/categories', methods=['GET'])
def get_categories():
    """جلب جميع التصنيفات"""
    try:
        categories = load_data(CATEGORIES_FILE)
        return jsonify(normalized_category_records(categories))
    except Exception as e:
        logger.error(f"Error in get_categories: {str(e)}")
        return jsonify([])


@app.route('/api/admin/categories', methods=['POST'])
@admin_required
def create_admin_category():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'بيانات القسم غير صالحة.'}), 400
    name = str(data.get('name') or '').strip()
    if not name or len(name) > 80:
        return jsonify({'error': 'اسم القسم مطلوب وبحد أقصى 80 حرفًا.'}), 400
    parent_id = data.get('parent_id')
    try:
        if os.path.exists(CATEGORIES_FILE):
            with open(CATEGORIES_FILE, 'r', encoding='utf-8') as category_file:
                categories = json.load(category_file)
        else:
            categories = []
    except (OSError, json.JSONDecodeError, UnicodeError):
        logger.exception('تعذر قراءة ملف الأقسام قبل إضافة قسم جديد')
        return jsonify({'error': 'تعذر قراءة ملف الأقسام. أصلح ملف data/categories.json ثم أعد المحاولة.'}), 500
    if not isinstance(categories, list):
        return jsonify({'error': 'تعذر قراءة قائمة الأقسام الحالية.'}), 500
    if parent_id is None or parent_id == 0 or (isinstance(parent_id, str) and parent_id.strip().lower() in ('', '0', 'null', 'none', 'undefined')):
        parent_id = None
    else:
        try: parent_id = int(parent_id)
        except (TypeError, ValueError): return jsonify({'error': 'القسم الأب غير صالح.'}), 400
        if not any(isinstance(c, dict) and str(c.get('id')) == str(parent_id) for c in categories):
            return jsonify({'error': 'القسم الأب غير موجود.'}), 400
    icon = data.get('icon')
    if icon is None or (isinstance(icon, str) and not icon.strip()):
        icon = 'fa-folder' if parent_id is None else 'fa-tag'
    if not isinstance(icon, str) or icon not in CATEGORY_ICON_CHOICES:
        return jsonify({'error': 'الأيقونة المحددة غير مدعومة.'}), 400
    try:
        new_id = max([int(c.get('id', 0)) for c in categories if isinstance(c, dict)] or [0]) + 1
    except (TypeError, ValueError):
        return jsonify({'error': 'تعذر إنشاء معرّف للقسم الجديد؛ تحقق من بيانات الأقسام الحالية.'}), 500
    category = {'id': new_id, 'name': name, 'parent_id': parent_id, 'icon': icon}
    try:
        categories.append(category)
        save_data(CATEGORIES_FILE, categories)
    except OSError:
        logger.exception('تعذر حفظ القسم الجديد في %s', CATEGORIES_FILE)
        return jsonify({'error': 'تعذر حفظ القسم. تحقق من صلاحية الكتابة إلى ملف التصنيفات.'}), 500
    return jsonify(category), 201


@app.route('/api/admin/categories/<int:category_id>/move', methods=['POST'])
@admin_required
def move_admin_category(category_id):
    data = request.get_json(silent=True)
    direction = data.get('direction') if isinstance(data, dict) else None
    if direction not in ('up', 'down'):
        return jsonify({'error': 'اتجاه الترتيب غير صالح.'}), 400
    categories = load_data(CATEGORIES_FILE)
    if not isinstance(categories, list):
        return jsonify({'error': 'تعذر قراءة قائمة الأقسام الحالية.'}), 500
    target_index = next((i for i, item in enumerate(categories)
                         if isinstance(item, dict) and str(item.get('id')) == str(category_id)), None)
    if target_index is None:
        return jsonify({'error': 'القسم غير موجود.'}), 404

    target = categories[target_index]
    raw_parent = target.get('parent_id')
    try:
        parent_id = int(raw_parent) if raw_parent not in (None, '', 0, '0') else None
    except (TypeError, ValueError):
        return jsonify({'error': 'بيانات القسم الأب غير صالحة.'}), 400

    sibling_positions = []
    for i, item in enumerate(categories):
        if not isinstance(item, dict):
            continue
        raw_sibling_parent = item.get('parent_id')
        try:
            sibling_parent = int(raw_sibling_parent) if raw_sibling_parent not in (None, '', 0, '0') else None
        except (TypeError, ValueError):
            continue
        if sibling_parent == parent_id:
            sibling_positions.append(i)
    sibling_index = sibling_positions.index(target_index)
    destination_index = sibling_index - 1 if direction == 'up' else sibling_index + 1
    if destination_index < 0 or destination_index >= len(sibling_positions):
        return jsonify({'success': True, 'moved': False, 'categories': categories})

    other_index = sibling_positions[destination_index]
    categories[target_index], categories[other_index] = categories[other_index], categories[target_index]
    try:
        save_data(CATEGORIES_FILE, categories)
        # Keep category carousel groups aligned with the taxonomy order, preserving visibility.
        settings = load_settings()
        homepage_rows = settings.get('homepage_category_sections')
        if isinstance(homepage_rows, list):
            saved_by_id = {}
            for row in homepage_rows:
                if isinstance(row, dict):
                    try:
                        saved_by_id[int(row.get('id'))] = row
                    except (TypeError, ValueError):
                        continue
            settings['homepage_category_sections'] = [
                {'id': entry['id'], 'enabled': saved_by_id.get(entry['id'], {}).get('enabled', True) is True}
                for entry in homepage_category_candidates()
            ]
            save_settings(settings)
    except OSError:
        logger.exception('تعذر حفظ ترتيب الأقسام')
        return jsonify({'error': 'تعذر حفظ الترتيب. تحقق من صلاحية الكتابة إلى ملفات الإعدادات.'}), 500
    return jsonify({'success': True, 'moved': True, 'categories': categories})


@app.route('/api/admin/categories/<int:category_id>', methods=['PUT', 'DELETE'])
@admin_required
def update_admin_category(category_id):
    categories = load_data(CATEGORIES_FILE)
    index = next((i for i, c in enumerate(categories) if int(c.get('id')) == category_id), None)
    if index is None:
        return jsonify({'error': 'القسم غير موجود.'}), 404
    if request.method == 'DELETE':
        if any(str(c.get('parent_id') or '') == str(category_id) for c in categories):
            return jsonify({'error': 'لا يمكن حذف قسم له أقسام فرعية.'}), 400
        save_data(CATEGORIES_FILE, [c for c in categories if int(c.get('id')) != category_id])
        return jsonify({'ok': True})
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'بيانات تعديل القسم غير صالحة.'}), 400
    name = str(data.get('name') or '').strip()
    if not name or len(name) > 80:
        return jsonify({'error': 'اسم القسم مطلوب وبحد أقصى 80 حرفًا.'}), 400
    parent_id = data.get('parent_id')
    if parent_id is None or parent_id == 0 or (isinstance(parent_id, str) and parent_id.strip().lower() in ('', '0', 'null', 'none', 'undefined')):
        parent_id = None
    else:
        try: parent_id = int(parent_id)
        except (TypeError, ValueError): return jsonify({'error': 'القسم الأب غير صالح.'}), 400
        if parent_id == category_id or not any(int(c.get('id')) == parent_id for c in categories):
            return jsonify({'error': 'القسم الأب غير صالح.'}), 400
    icon = data.get('icon', category_icon_value(categories[index]))
    if not isinstance(icon, str) or icon not in CATEGORY_ICON_CHOICES:
        return jsonify({'error': 'الأيقونة المحددة غير مدعومة.'}), 400
    updated = dict(categories[index])
    updated.update({'id': category_id, 'name': name, 'parent_id': parent_id, 'icon': icon})
    categories[index] = updated
    save_data(CATEGORIES_FILE, categories)
    return jsonify(categories[index])


@app.route('/api/content_types')
def get_content_types():
    """جلب جميع أنواع المحتوى"""
    try:
        content_types = load_data(CONTENT_TYPES_FILE)
        return jsonify(content_types)
    except Exception as e:
        logger.error(f"Error in get_content_types: {str(e)}")
        return jsonify([])

# === معالجة الأخطاء ===
@app.errorhandler(404)
def not_found(error):
    logger.warning(f"طلب صفحة غير موجودة: {request.url}")
    return render_template('404.html', now=datetime.now()), 404

@app.errorhandler(500)
def internal_error(error):
    logger.error(f"خطأ داخلي في السيرفر: {str(error)}")
    return render_template('500.html'), 500

# === تشغيل السيرفر ===
def _keep_windows_server_awake():
    """Prevent Windows automatic sleep while this LAN server is running."""
    if os.name != 'nt' or str(os.environ.get('KEEP_AWAKE', '1')).strip().lower() in {'0', 'false', 'no', 'off'}:
        return
    try:
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        set_execution_state = kernel32.SetThreadExecutionState
        set_execution_state.argtypes = [ctypes.c_uint]
        set_execution_state.restype = ctypes.c_uint
        continuous = 0x80000000
        system_required = 0x00000001
        if not set_execution_state(continuous | system_required):
            raise ctypes.WinError(ctypes.get_last_error())
        atexit.register(_release_windows_server_awake)
        logger.info('منع Windows من الدخول في وضع السكون ما دام خادم MarzouqiFlix يعمل.')
    except Exception as error:
        logger.warning('تعذر منع وضع السكون تلقائيًا: %s', error)


def _release_windows_server_awake():
    """Allow Windows to sleep again when the background server is stopped."""
    if os.name != 'nt':
        return
    try:
        continuous = 0x80000000
        ctypes.WinDLL('kernel32', use_last_error=True).SetThreadExecutionState(continuous)
    except Exception:
        logger.debug('تعذر إلغاء منع السكون عند إيقاف الخادم.', exc_info=True)

def _lan_ipv4_addresses():
    """Return IPv4 addresses that other devices on the local network can use."""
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

if __name__ == '__main__':
    from instance_lock import SingleInstanceLock
    _app_instance_lock = SingleInstanceLock()
    if not _app_instance_lock.acquire():
        print('MarzouqiFlix يعمل بالفعل؛ لم يتم تشغيل نسخة خادم ثانية.')
        raise SystemExit(0)
    atexit.register(_app_instance_lock.release)
    if os.name == 'nt':
        pid_file = os.path.join(str(APP_HOME), 'data', 'marzouqiflix.pid')
        os.makedirs(os.path.dirname(pid_file), exist_ok=True)
        with open(pid_file, 'w', encoding='ascii') as pid_handle:
            pid_handle.write(str(os.getpid()))

        def remove_instance_pid():
            try:
                with open(pid_file, 'r', encoding='ascii') as pid_handle:
                    if pid_handle.read().strip() == str(os.getpid()):
                        os.remove(pid_file)
            except (OSError, ValueError):
                pass

        atexit.register(remove_instance_pid)
    # Serve both schemes from the same Flask app/process and shared on-disk data.
    # HTTP defaults to loopback; explicitly bind a trusted LAN only when requested.
    # Browser Push/PWA APIs require HTTPS.
    cert_dir = os.path.join(str(APP_HOME), 'certs')
    cert_file = os.environ.get('TLS_CERT_FILE') or os.path.join(cert_dir, 'lounge.crt')
    key_file = os.environ.get('TLS_KEY_FILE') or os.path.join(cert_dir, 'lounge.key')
    tls_enabled = (str(os.environ.get('DISABLE_HTTPS', '')).strip() != '1'
                   and os.path.isfile(cert_file) and os.path.isfile(key_file))
    http_port = int(os.environ.get('PORT', '5000'))
    https_port = int(os.environ.get('HTTPS_PORT', '5443'))
    listen_host = os.environ.get('MARZOUQIFLIX_HOST', '127.0.0.1').strip() or '127.0.0.1'
    if tls_enabled and https_port == http_port:
        raise ValueError('HTTPS_PORT يجب أن يختلف عن PORT لتشغيل HTTP وHTTPS معًا.')
    print('MarzouqiFlix — مكتبات محلية بدون رفع ملفات')
    print(f'على هذا الكمبيوتر (HTTP): http://127.0.0.1:{http_port}')
    lan_addresses = _lan_ipv4_addresses()
    if listen_host in {'0.0.0.0', '::'}:
        if lan_addresses:
            print('للهاتف على شبكة Wi-Fi نفسها:')
            for address in lan_addresses:
                print(f'  http://{address}:{http_port}/live')
        else:
            print('تم تفعيل الربط الشبكي، لكن لم يتم اكتشاف عنوان IPv4؛ تحقق من إعدادات الشبكة.')
    elif listen_host not in {'127.0.0.1', 'localhost'}:
        print(f'للوصول عبر الشبكة المحلية: http://{listen_host}:{http_port}/live')
    else:
        print('الوصول عبر الشبكة المحلية معطّل افتراضيًا؛ اضبط MARZOUQIFLIX_HOST=0.0.0.0 لشبكة موثوقة فقط.')
    if tls_enabled:
        try:
            https_server = make_server(listen_host, https_port, app, threaded=True,
                                       ssl_context=(cert_file, key_file))
            https_thread = threading.Thread(target=https_server.serve_forever,
                                            name='MarzouqiFlix-HTTPS', daemon=True)
            https_thread.start()
            atexit.register(https_server.server_close)
            atexit.register(https_server.shutdown)
            print(f'HTTPS: https://127.0.0.1:{https_port}')
            for address in lan_addresses:
                print(f'للهاتف مع HTTPS: https://{address}:{https_port}/live')
        except Exception as error:
            logger.exception('تعذر تشغيل مستمع HTTPS؛ سيبقى HTTP متاحًا: %s', error)
    else:
        print('HTTPS غير مفعّل: أضف شهادة ومفتاح TLS، أو استخدم خادم TLS موثوقًا أمام التطبيق.')
    print('اترك الكمبيوتر قيد التشغيل والهاتف على شبكة Wi-Fi نفسها. إشعارات Push تتطلب HTTPS موثوقًا.')
    _keep_windows_server_awake()
    start_auto_sync_scheduler()
    app.run(host=listen_host, port=http_port,
            debug=os.environ.get('FLASK_DEBUG') == '1', use_reloader=False)
