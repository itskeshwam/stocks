@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"
title Stock Advisor setup
echo ============================================
echo   Stock Advisor - one-time setup
echo ============================================
echo.

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY ( where python >nul 2>nul && set "PY=python" )
if not defined PY (
  echo Python was not found. Install Python 3.11 or newer from https://www.python.org/downloads/
  echo IMPORTANT: tick "Add python.exe to PATH" in the installer, then run setup.bat again.
  pause & exit /b 1
)
%PY% -c "import sys; sys.exit(0 if sys.version_info>=(3,11) else 1)"
if errorlevel 1 (
  echo Python 3.11 or newer is required. Please install it from https://www.python.org/downloads/
  pause & exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo Creating private Python environment...
  %PY% -m venv .venv || ( echo Failed to create environment & pause & exit /b 1 )
)
echo Installing packages (1-3 minutes the first time)...
".venv\Scripts\python.exe" -m pip install --upgrade pip -q
".venv\Scripts\python.exe" -m pip install -r requirements.txt -q || ( echo Package install failed. Check your internet and retry. & pause & exit /b 1 )

echo.
echo --- Step 1: choose a password for your dashboard ---
".venv\Scripts\python.exe" -m advisor set-password || ( pause & exit /b 1 )

echo.
choice /c YN /m "Step 2: connect Telegram alerts now"
if errorlevel 2 goto skiptg
".venv\Scripts\python.exe" -m advisor telegram-setup
:skiptg

echo.
choice /c YN /m "Step 3: run a daily portfolio check at 4:15 PM on weekdays (runs when this PC is on)"
if errorlevel 2 goto skipsched
set "PYW=%~dp0.venv\Scripts\pythonw.exe"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$a=New-ScheduledTaskAction -Execute '%PYW%' -Argument '-m advisor alerts' -WorkingDirectory '%~dp0'; $t=New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 4:15PM; $s=New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries; Register-ScheduledTask -TaskName 'StockAdvisorAlerts' -Action $a -Trigger $t -Settings $s -Force | Out-Null; Write-Host 'Scheduled task created.'"
:skipsched

echo.
echo ============================================
echo   Setup complete.
echo   Start the dashboard any time with run.bat
echo   Phone access: see README.md, section "Use it on your phone"
echo ============================================
pause
