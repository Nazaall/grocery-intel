# One-time setup on Windows. Right-click → "Run with PowerShell" (or: powershell -ExecutionPolicy Bypass -File setup_windows.ps1)
# Installs everything and schedules run_daily.py at 07:00 every day.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
python -m venv .venv
.\.venv\Scripts\python -m pip install -q --upgrade pip
.\.venv\Scripts\pip install -q -r requirements.txt
.\.venv\Scripts\python -m playwright install chromium
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
$py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
$action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$py`" run_daily.py >> scrape.log 2>&1" -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -Daily -At 7:00am
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun
Register-ScheduledTask -TaskName "GroceryScraper" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Write-Host "Done. Daily run scheduled at 07:00 (Task Scheduler > GroceryScraper). Logs go to scrape.log"
Write-Host "Test now with: .\.venv\Scripts\python run_daily.py"
