$ErrorActionPreference = 'Stop'

$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$launcher = Join-Path $projectRoot 'start_background.vbs'
if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) {
    throw "لم يتم العثور على مشغّل التطبيق: $launcher"
}

$startupFolder = [Environment]::GetFolderPath([Environment+SpecialFolder]::Startup)
if ([string]::IsNullOrWhiteSpace($startupFolder)) {
    throw 'تعذر تحديد مجلد بدء التشغيل لحساب Windows الحالي.'
}
$shortcutPath = Join-Path $startupFolder 'MarzouqiFlix.lnk'
$wsh = New-Object -ComObject WScript.Shell
$shortcut = $wsh.CreateShortcut($shortcutPath)
$shortcut.TargetPath = Join-Path $env:SystemRoot 'System32\wscript.exe'
$shortcut.Arguments = '"' + $launcher + '"'
$shortcut.WorkingDirectory = $projectRoot
$shortcut.Description = 'تشغيل MarzouqiFlix مخفياً عند تسجيل الدخول إلى Windows'
$shortcut.WindowStyle = 7
$shortcut.Save()

Write-Host "تم تفعيل تشغيل MarzouqiFlix مخفياً عند تسجيل الدخول للمستخدم الحالي."
Write-Host "الاختصار: $shortcutPath"
Write-Host 'لا يلزم تشغيل PowerShell بصلاحيات المسؤول.'
