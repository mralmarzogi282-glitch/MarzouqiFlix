param(
    [Parameter(Mandatory = $true)]
    [string]$Version
)

$ErrorActionPreference = "Stop"
$Version = $Version.Trim().TrimStart("v")
if ($Version -notmatch '^\d+\.\d+\.\d+(\.\d+)?$') {
    throw "Version must use stable MAJOR.MINOR.PATCH[.REVISION] format (for example 1.0.0.5)."
}

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root
$env:PYTHONUTF8 = "1"
$env:MARZOUQIFLIX_HOME = $Root
if (-not [Environment]::Is64BitOperatingSystem) {
    throw "Windows x64 is required to build the Windows-x64 release."
}
$PythonBits = & python -c "import struct; print(struct.calcsize('P') * 8)"
if ($LASTEXITCODE -ne 0 -or $PythonBits -ne "64") {
    throw "A 64-bit Python interpreter is required to build the Windows-x64 release."
}

python -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed." }
python -m pip install -r requirements-windows.txt
if ($LASTEXITCODE -ne 0) { throw "Installing Windows build requirements failed." }

Remove-Item -Recurse -Force (Join-Path $Root "build") -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force (Join-Path $Root "dist") -ErrorAction SilentlyContinue
if (-not (Test-Path (Join-Path $Root "MarzouqiFlix.spec"))) { throw "Missing unified build specification: MarzouqiFlix.spec" }
Remove-Item -Force (Join-Path $Root "MarzouqiFlix_Updater.spec") -ErrorAction SilentlyContinue

$CommonData = @(
    "--add-data", "templates;templates",
    "--add-data", "static;static",
    "--add-data", "tools/ffmpeg/LICENSE.txt;tools/ffmpeg",
    "--add-binary", "tools/ffmpeg/bin/ffmpeg.exe;tools/ffmpeg/bin",
    "--add-binary", "tools/ffmpeg/bin/ffprobe.exe;tools/ffmpeg/bin",
    "--add-binary", "tools/ffmpeg/bin/avcodec-63.dll;tools/ffmpeg/bin",
    "--add-binary", "tools/ffmpeg/bin/avdevice-63.dll;tools/ffmpeg/bin",
    "--add-binary", "tools/ffmpeg/bin/avfilter-12.dll;tools/ffmpeg/bin",
    "--add-binary", "tools/ffmpeg/bin/avformat-63.dll;tools/ffmpeg/bin",
    "--add-binary", "tools/ffmpeg/bin/avutil-61.dll;tools/ffmpeg/bin",
    "--add-binary", "tools/ffmpeg/bin/swresample-7.dll;tools/ffmpeg/bin",
    "--add-binary", "tools/ffmpeg/bin/swscale-10.dll;tools/ffmpeg/bin",
    "--collect-all", "pywebpush",
    "--collect-all", "PIL",
    "--collect-data", "certifi",
    "--hidden-import", "winotify",
    "--hidden-import", "pystray",
    "--hidden-import", "pystray._win32"
)

pyinstaller --noconfirm --clean MarzouqiFlix.spec
if ($LASTEXITCODE -ne 0) { throw "Building MarzouqiFlix.exe failed." }

pyinstaller --noconfirm --clean --onefile --windowed `
    --name MarzouqiFlix_Updater `
    --hidden-import requests `
    windows_updater.py
if ($LASTEXITCODE -ne 0) { throw "Building MarzouqiFlix_Updater.exe failed." }

python package_release.py --version $Version
if ($LASTEXITCODE -ne 0) { throw "Packaging the Windows release failed." }
Write-Host "Release files are in $Root\dist"
