@echo off
setlocal
cd /d "%~dp0"
title Stock Advisor - update
echo Updating Stock Advisor to the newest version from GitHub...
echo Your portfolio and settings are stored elsewhere and are NOT touched.
echo.

set "DONE="
where git >nul 2>nul && if exist ".git" (
  git pull --ff-only && set "DONE=1"
  if not defined DONE echo git pull did not work - trying the ZIP download instead.
)
if not defined DONE (
  set "ZIP=%TEMP%\stocks-latest.zip"
  set "TMPD=%TEMP%\stocks-latest"
  rd /s /q "%TEMP%\stocks-latest" 2>nul
  powershell -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference='SilentlyContinue'; try { Invoke-WebRequest -UseBasicParsing 'https://github.com/itskeshwam/stocks/archive/refs/heads/main.zip' -OutFile '%TEMP%\stocks-latest.zip'; Expand-Archive -Force '%TEMP%\stocks-latest.zip' '%TEMP%\stocks-latest'; exit 0 } catch { Write-Host $_.Exception.Message; exit 1 }"
  if errorlevel 1 (
    echo.
    echo Download failed. If the GitHub repo is Private, open it in your browser, click Code - Download ZIP,
    echo unzip it and copy everything over this folder instead.
    pause & exit /b 1
  )
  for /d %%D in ("%TEMP%\stocks-latest\*") do robocopy "%%D" "%~dp0." /E /XD .git .venv __pycache__ /NFL /NDL /NJH /NJS /NP >nul
)

if exist ".venv\Scripts\python.exe" (
  echo Checking packages...
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt -q
  echo Restarting the Telegram bot with the new version...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*advisor*listen*' -and $_.Name -like 'python*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
  del "%LOCALAPPDATA%\StockAdvisor\listener.beat" 2>nul
  ".venv\Scripts\python.exe" -c "from advisor.__main__ import _spawn_listener; print('Bot started' if _spawn_listener() else 'Could not start the bot: restart your PC instead')"
) else (
  echo No .venv here yet: run setup.bat first.
)
echo.
echo Checking everything now - read the lines below...
echo.
timeout /t 6 /nobreak >nul
".venv\Scripts\python.exe" -m advisor doctor
echo.
echo If it says PROBLEM above, follow the arrow line. If the bot is not running, double-click bot.bat.
pause
