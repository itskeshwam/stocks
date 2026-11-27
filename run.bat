@echo off
cd /d "%~dp0"
title Stock Advisor (leave this window open)
if not exist ".venv\Scripts\python.exe" ( echo Run setup.bat first. & pause & exit /b 1 )
where tailscale >nul 2>nul && (
  echo Publishing to your private Tailscale network for phone access...
  tailscale serve --bg 8765 >nul 2>nul
  tailscale serve status
)
start "" "http://localhost:8765"
".venv\Scripts\python.exe" -m advisor serve --port 8765
pause
