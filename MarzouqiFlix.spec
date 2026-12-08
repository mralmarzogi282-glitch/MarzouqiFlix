# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_data_files

ROOT = Path(SPECPATH).resolve()

pywebpush_datas, pywebpush_binaries, pywebpush_hidden = collect_all("pywebpush")
pillow_datas, pillow_binaries, pillow_hidden = collect_all("PIL")
tzdata_datas, tzdata_binaries, tzdata_hidden = collect_all("tzdata")
certifi_datas = collect_data_files("certifi")

ffmpeg_binaries = [
    (str(ROOT / "tools/ffmpeg/bin/ffmpeg.exe"), "tools/ffmpeg/bin"),
    (str(ROOT / "tools/ffmpeg/bin/ffprobe.exe"), "tools/ffmpeg/bin"),
    (str(ROOT / "tools/ffmpeg/bin/avcodec-63.dll"), "tools/ffmpeg/bin"),
    (str(ROOT / "tools/ffmpeg/bin/avdevice-63.dll"), "tools/ffmpeg/bin"),
    (str(ROOT / "tools/ffmpeg/bin/avfilter-12.dll"), "tools/ffmpeg/bin"),
    (str(ROOT / "tools/ffmpeg/bin/avformat-63.dll"), "tools/ffmpeg/bin"),
    (str(ROOT / "tools/ffmpeg/bin/avutil-61.dll"), "tools/ffmpeg/bin"),
    (str(ROOT / "tools/ffmpeg/bin/swresample-7.dll"), "tools/ffmpeg/bin"),
    (str(ROOT / "tools/ffmpeg/bin/swscale-10.dll"), "tools/ffmpeg/bin"),
]

app_datas = [
    (str(ROOT / "templates"), "templates"),
    (str(ROOT / "static"), "static"),
    (str(ROOT / "tools/transcode_hls.py"), "tools"),
    (str(ROOT / "tools/ffmpeg/LICENSE.txt"), "tools/ffmpeg"),
    (str(ROOT / "tools/ffmpeg/THIRD-PARTY-NOTICES.txt"), "tools/ffmpeg"),
    (str(ROOT / "tools/ffmpeg/licenses/LICENSE-OpenH264-BSD.txt"), "tools/ffmpeg/licenses"),
]

hidden_imports = [
    "app",
    "instance_lock",
    "windows_task_scheduler",
    "windows_updater",
    "tools.transcode_hls",
    "tzdata",
    "winotify",
    "pystray",
    "pystray._win32",
    "requests",
] + pywebpush_hidden + pillow_hidden + tzdata_hidden

analysis = Analysis(
    [str(ROOT / "desktop_manager.py")],
    pathex=[str(ROOT)],
    binaries=ffmpeg_binaries + pywebpush_binaries + pillow_binaries + tzdata_binaries,
    datas=app_datas + pywebpush_datas + pillow_datas + tzdata_datas + certifi_datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(analysis.pure)

# Canonical single-file Windows bundle. build_windows.ps1 is the only supported
# entry point and invokes this spec instead of maintaining separate CLI datas.
exe = EXE(
    pyz,
    analysis.scripts,
    analysis.binaries,
    analysis.datas,
    [],
    name="MarzouqiFlix",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "static/img/MarzouqiFlix.ico"),
)
