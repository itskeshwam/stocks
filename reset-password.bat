@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" ( echo Run setup.bat first. & pause & exit /b 1 )
echo Resetting your dashboard password. When asked "Replace it?" press y then Enter.
".venv\Scripts\python.exe" -m advisor set-password
pause
