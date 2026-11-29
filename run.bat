@echo off
cd /d "%~dp0"
title Stock Advisor (leave this window open)

rem First run (or broken environment): run setup automatically.
if not exist ".venv\Scripts\python.exe" goto :needsetup
".venv\Scripts\python.exe" -c "import fastapi, uvicorn, yfinance" >nul 2>nul
if errorlevel 1 goto :needsetup
goto :start

:needsetup
echo The app is not set up yet - starting setup...
echo.
call setup.bat
exit /b

:start
rem Phone access (optional): publish to your private Tailscale network if it is installed.
where tailscale >nul 2>nul && (
  tailscale serve --bg 8765 >nul 2>nul
)

rem The dashboard opens in your browser as soon as the server is ready.
".venv\Scripts\python.exe" -m advisor serve --port 8765
if errorlevel 1 (
  echo.
  echo Stock Advisor stopped with an error ^(see the message above^).
  pause
)
