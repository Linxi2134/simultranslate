@echo off
chcp 936 >nul
cd /d "%~dp0"
title SimulTranslate - Debug Console
if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] .venv not found. Please run install-deps first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -X utf8 -m app.main %*
echo.
echo App exited with code %errorlevel%
pause
