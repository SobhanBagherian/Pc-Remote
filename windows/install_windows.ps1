$ErrorActionPreference = "Stop"

$ProjectDir = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$VenvDir = Join-Path $ProjectDir ".venv"
$TaskName = "PC-Remote"

Write-Host "=== PC-Remote Windows Setup ==="
Write-Host "Project directory: $ProjectDir"

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    Write-Error "Python 3 is not installed or not in PATH."
    exit 1
}

if (-not (Test-Path $VenvDir)) {
    Write-Host "Creating Python virtual environment (.venv)..."
    python -m venv $VenvDir
}

$PipExe = Join-Path $VenvDir "Scripts\pip.exe"
$PythonExe = Join-Path $VenvDir "Scripts\python.exe"
$PythonwExe = Join-Path $VenvDir "Scripts\pythonw.exe"
$MainPy = Join-Path $ProjectDir "main.py"
$ConfigPath = Join-Path $ProjectDir "config.json"
$ExamplePath = Join-Path $ProjectDir "config.example.json"

Write-Host "Installing dependencies..."
& $PipExe install --upgrade pip -q
& $PipExe install -r (Join-Path $ProjectDir "requirements.txt")

if (-not (Test-Path $ConfigPath) -or ((Get-Content $ConfigPath -Raw) -match "YOUR_TELEGRAM_BOT_TOKEN_HERE")) {
    Write-Host "Launching First-Run Setup Wizard..."
    & $PythonExe $MainPy --setup-only --config $ConfigPath
}
if (-not (Test-Path $ConfigPath)) {
    Copy-Item $ExamplePath $ConfigPath
    Write-Host "Created config.json from config.example.json."
}

# Register Task Scheduler job to run at user logon (hidden window)
$Action = New-ScheduledTaskAction -Execute $PythonwExe -Argument "`"$MainPy`"" -WorkingDirectory $ProjectDir
$Trigger = New-ScheduledTaskTrigger -AtLogOn
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Description "PC-Remote Telegram Bot" -Force | Out-Null
Write-Host "Registered Windows Task Scheduler autostart task: $TaskName"

$ConfigContent = Get-Content $ConfigPath -Raw
if ($ConfigContent -match "YOUR_TELEGRAM_BOT_TOKEN_HERE") {
    Write-Host "Bot token is not configured yet in config.json. Edit it, then run: Start-ScheduledTask -TaskName '$TaskName'"
} else {
    Start-ScheduledTask -TaskName $TaskName
    Write-Host "PC-Remote task started!"
}
