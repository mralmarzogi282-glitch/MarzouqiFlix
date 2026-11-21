param([ValidateRange(1024,65535)][int[]]$Ports = @(5000, 5443))
$ErrorActionPreference = 'Stop'
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'شغّل PowerShell كمسؤول ثم أعد تنفيذ هذا الملف لإضافة قواعد الشبكة الخاصة.'
}
foreach ($Port in ($Ports | Select-Object -Unique)) {
    $ruleName = "MarzouqiFlix-LAN-$Port"
    $existing = Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue
    if ($existing) { Remove-NetFirewallRule -Name $ruleName }
    New-NetFirewallRule -Name $ruleName -DisplayName "MarzouqiFlix local network TCP $Port" `
        -Description 'Allow MarzouqiFlix access on trusted private networks only.' `
        -Direction Inbound -Action Allow -Protocol TCP -LocalPort $Port -Profile Private `
        -EdgeTraversalPolicy Block | Out-Null
    Write-Host "تم السماح باتصال MarzouqiFlix على المنفذ $Port للشبكات الخاصة فقط."
}
$undoNames = ($Ports | Select-Object -Unique | ForEach-Object { "'MarzouqiFlix-LAN-$_'" }) -join ','
Write-Host "للتراجع: Remove-NetFirewallRule -Name $undoNames"
