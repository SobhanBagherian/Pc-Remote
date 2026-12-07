$ErrorActionPreference = "SilentlyContinue"
$TaskName = "PC-Remote"

Write-Host "=== Removing PC-Remote Windows Autostart ==="
Stop-ScheduledTask -TaskName $TaskName
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
Write-Host "Removed Task Scheduler task: $TaskName"
