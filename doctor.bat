@echo off
cd /d "%~dp0"
title Stock Advisor check
if not exist ".venv\Scripts\python.exe" ( echo Run setup.bat first. & pause & exit /b 1 )
".venv\Scripts\python.exe" -m advisor doctor
echo.
pause
