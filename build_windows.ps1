param(
    [Parameter(Mandatory = $true)]
    [string]$Version
)

$ErrorActionPreference = "Stop"
$Version = $Version.Trim().TrimStart("v")
if ($Version -notmatch '^\d+\.\d+\.\d+(\.\d+)?$') {
    throw "Version must use stable MAJOR.MINOR.PATCH[.REVISION] format."
}

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root
$env:PYTHONUTF8 = "1"
if (-not [Environment]::Is64BitOperatingSystem) {
    throw "Windows x64 is required to build the Windows-x64 release."
}
$PythonBits = & python -c "import struct; print(struct.calcsize('P') * 8)"
if ($LASTEXITCODE -ne 0 -or $PythonBits -ne "64") {
    throw "A 64-bit Python interpreter is required to build the Windows-x64 release."
}

$OutputDir = Join-Path $Root ("dist\v" + $Version)
$BuildDir = Join-Path $Root ("build\v" + $Version)
if (Test-Path $OutputDir) {
    throw "Refusing to overwrite existing output: $OutputDir"
}
if (Test-Path $BuildDir) {
    throw "Refusing to overwrite existing build work directory: $BuildDir"
}

$RequiredFiles = @(
    "MarzouqiFlix.spec",
    "desktop_manager.py",
    "app.py",
    "templates\admin.html",
    "templates\watch.html",
    "templates\live.html",
    "static\js\dashboard.js",
    "static\img\MarzouqiFlix.ico",
    "tools\transcode_hls.py",
    "tools\ffmpeg\LICENSE.txt",
    "tools\ffmpeg\THIRD-PARTY-NOTICES.txt",
    "tools\ffmpeg\licenses\LICENSE-OpenH264-BSD.txt",
    "tools\ffmpeg\bin\ffmpeg.exe",
    "tools\ffmpeg\bin\ffprobe.exe",
    "tools\ffmpeg\bin\avcodec-63.dll",
    "tools\ffmpeg\bin\avdevice-63.dll",
    "tools\ffmpeg\bin\avfilter-12.dll",
    "tools\ffmpeg\bin\avformat-63.dll",
    "tools\ffmpeg\bin\avutil-61.dll",
    "tools\ffmpeg\bin\swresample-7.dll",
    "tools\ffmpeg\bin\swscale-10.dll"
)
foreach ($RelativePath in $RequiredFiles) {
    if (-not (Test-Path (Join-Path $Root $RelativePath) -PathType Leaf)) {
        throw "Required release input is missing: $RelativePath"
    }
}

New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null
$VenvDir = Join-Path $BuildDir "venv"
python -m venv $VenvDir
if ($LASTEXITCODE -ne 0) { throw "Creating the isolated build environment failed." }
$Python = Join-Path $VenvDir "Scripts\python.exe"
& $Python -m pip install -r requirements-windows.txt
if ($LASTEXITCODE -ne 0) { throw "Installing Windows build requirements failed." }

# Verify Python's tzdata fallback independently of the Windows OS timezone database.
$PreviousTzPath = $env:PYTHONTZPATH
$env:PYTHONTZPATH = ""
& $Python -c "from datetime import datetime; from zoneinfo import ZoneInfo; z=ZoneInfo('Asia/Aden'); print(datetime.now(z).isoformat())"
$TzCheckExit = $LASTEXITCODE
if ($null -eq $PreviousTzPath) { Remove-Item Env:PYTHONTZPATH -ErrorAction SilentlyContinue } else { $env:PYTHONTZPATH = $PreviousTzPath }
if ($TzCheckExit -ne 0) { throw "The installed tzdata package cannot resolve Asia/Aden." }

$AppWorkDir = Join-Path $BuildDir "app"
$UpdaterWorkDir = Join-Path $BuildDir "updater"
$UpdaterSpecDir = Join-Path $BuildDir "spec"
New-Item -ItemType Directory -Force -Path $OutputDir, $AppWorkDir, $UpdaterWorkDir, $UpdaterSpecDir | Out-Null

& $Python -m PyInstaller --noconfirm --clean `
    --distpath $OutputDir `
    --workpath $AppWorkDir `
    (Join-Path $Root "MarzouqiFlix.spec")
if ($LASTEXITCODE -ne 0) { throw "Building MarzouqiFlix.exe from the canonical spec failed." }

& $Python -m PyInstaller --noconfirm --clean --onefile --windowed `
    --name MarzouqiFlix_Updater `
    --distpath $OutputDir `
    --workpath $UpdaterWorkDir `
    --specpath $UpdaterSpecDir `
    --hidden-import requests `
    (Join-Path $Root "windows_updater.py")
if ($LASTEXITCODE -ne 0) { throw "Building MarzouqiFlix_Updater.exe failed." }

& $Python package_release.py --version $Version --dist-dir $OutputDir
if ($LASTEXITCODE -ne 0) { throw "Packaging the Windows release failed." }
Write-Host "Candidate release files: $OutputDir"
