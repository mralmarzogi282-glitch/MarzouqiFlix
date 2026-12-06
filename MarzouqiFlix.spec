# -*- mode: python ; coding: utf-8 -*-

from PyInstaller.utils.hooks import collect_all


def existing_ffmpeg_binaries():
    names = ('ffmpeg.exe', 'ffprobe.exe', 'avcodec-63.dll', 'avdevice-63.dll',
             'avfilter-12.dll', 'avformat-63.dll', 'avutil-61.dll',
             'swresample-7.dll', 'swscale-10.dll')
    return [(f'tools/ffmpeg/bin/{name}', 'tools/ffmpeg/bin') for name in names]


pywebpush_datas, pywebpush_binaries, pywebpush_hiddenimports = collect_all('pywebpush')
pil_datas, pil_binaries, pil_hiddenimports = collect_all('PIL')
certifi_datas, certifi_binaries, certifi_hiddenimports = collect_all('certifi')
tzdata_datas, tzdata_binaries, tzdata_hiddenimports = collect_all('tzdata')

a = Analysis(
    ['desktop_manager.py'],
    pathex=[],
    binaries=existing_ffmpeg_binaries() + pywebpush_binaries + pil_binaries + certifi_binaries + tzdata_binaries,
    datas=[
        ('templates', 'templates'),
        ('static', 'static'),
        ('tools/ffmpeg/LICENSE.txt', 'tools/ffmpeg'),
        ('tools/transcode_hls.py', 'tools'),
    ] + pywebpush_datas + pil_datas + certifi_datas + tzdata_datas,
    hiddenimports=['app', 'tzdata', 'winotify', 'pystray', 'pystray._win32']
                  + pywebpush_hiddenimports + pil_hiddenimports + certifi_hiddenimports + tzdata_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='MarzouqiFlix',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='static/img/MarzouqiFlix.ico',
)
