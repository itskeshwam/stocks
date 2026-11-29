@echo off
setlocal
cd /d "%~dp0"
title Stock Advisor setup
echo ============================================
echo   Stock Advisor - setup (safe to re-run)
echo ============================================
echo.

rem ---- 1. find a real Python 3.11+ (ignores the Microsoft Store placeholder "python.exe")
set "PY="
for %%C in ("py -3" "python" "python3") do (
  if not defined PY (
    %%~C -c "import sys; sys.exit(0 if sys.version_info>=(3,11) else 1)" >nul 2>nul && set "PY=%%~C"
  )
)
if not defined PY (
  echo Python 3.11 or newer was not found.
  echo   Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH",
  echo   then double-click setup.bat again.
  echo.
  pause
  exit /b 1
)

rem ---- 2. private environment (rebuilt automatically if it is broken or was copied from another PC)
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -c "import sys" >nul 2>nul || (
    echo Existing environment is broken - rebuilding it...
    rmdir /s /q ".venv"
  )
)
if not exist ".venv\Scripts\python.exe" (
  echo Creating private Python environment...
  %PY% -m venv .venv
  if errorlevel 1 (
    echo Could not create the environment.
    pause
    exit /b 1
  )
)

echo Installing packages (1-3 minutes the first time)...
".venv\Scripts\python.exe" -m pip install --upgrade pip --disable-pip-version-check >nul 2>nul
".venv\Scripts\python.exe" -m pip install -r requirements.txt --disable-pip-version-check > setup.log 2>&1
if errorlevel 1 (
  type setup.log
  echo.
  echo Package install failed ^(details above, also saved in setup.log^).
  echo Check your internet connection / proxy and run setup.bat again.
  pause
  exit /b 1
)
del setup.log >nul 2>nul

rem ---- 3. guided questions (password, Telegram, daily check, shortcut)
echo.
".venv\Scripts\python.exe" -m advisor setup
if errorlevel 1 (
  pause
  exit /b 1
)

echo.
echo ============================================
echo   Setup complete.
echo   Start the dashboard any time with run.bat
echo   (or the "Stock Advisor" shortcut on your Desktop).
echo   Phone access: see README.md, section "Use it on your phone"
echo ============================================
echo.
choice /c YN /n /m "Start the dashboard now? [Y/N] "
if errorlevel 2 exit /b 0
call run.bat
