@echo off
cd /d "%~dp0"
title Stock Advisor bot (leave this window open)
if not exist ".venv\Scripts\python.exe" ( echo Run setup.bat first. & pause & exit /b 1 )
echo Stopping any hidden copy of the bot first...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*advisor*listen*' -and $_.Name -like 'python*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
del "%LOCALAPPDATA%\StockAdvisor\listener.beat" 2>nul
echo.
echo The bot is now listening. Send it "hi" in Telegram. Any problem will be written below.
echo Leave this window open. Close it to stop the bot.
echo.
".venv\Scripts\python.exe" -m advisor listen
echo.
echo The bot stopped. Read the message above, then press a key.
pause
