$ErrorActionPreference = 'Stop'
$startupFolder = [Environment]::GetFolderPath([Environment+SpecialFolder]::Startup)
if ([string]::IsNullOrWhiteSpace($startupFolder)) {
    throw 'تعذر تحديد مجلد بدء التشغيل لحساب Windows الحالي.'
}
$shortcutPath = Join-Path $startupFolder 'MarzouqiFlix.lnk'
if (Test-Path -LiteralPath $shortcutPath) {
    Remove-Item -LiteralPath $shortcutPath -Force
    Write-Host 'تم إيقاف التشغيل التلقائي لـ MarzouqiFlix.'
} else {
    Write-Host 'لا يوجد اختصار MarzouqiFlix في مجلد بدء التشغيل.'
}
Write-Host 'هذا لا يوقف نسخة تعمل حالياً ولا يحذف ملفات المشروع أو قاعدة البيانات.'
