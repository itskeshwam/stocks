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
echo Step 3: the 9 AM Telegram briefing is sent by GitHub (not this PC), so it works with the laptop closed.
echo         Follow README section 4 to add your secrets. To send your portfolio too, run:  export-portfolio.bat
powershell -NoProfile -Command "Unregister-ScheduledTask -TaskName 'StockAdvisorAlerts' -Confirm:$false -ErrorAction SilentlyContinue"
:skipsched

echo.
echo ============================================
echo   Setup complete.
echo   Start the dashboard any time with run.bat
echo   Phone access: see README.md, section "Use it on your phone"
echo ============================================
pause
