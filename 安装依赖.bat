@echo off
chcp 936 >nul
cd /d "%~dp0"
title SimulTranslate - Install Dependencies
where python >nul 2>&1
if errorlevel 1 (
  echo [ERROR] Python not found. Install Python 3.10-3.12 and add it to PATH.
  pause
  exit /b 1
)
if not exist ".venv" (
  echo Creating venv .venv ...
  python -m venv .venv
)
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
echo.
echo Dependencies installed. Next: run download-models script.
pause
