@echo off
chcp 936 >nul
cd /d "%~dp0"
title SimulTranslate
if not exist ".venv\Scripts\pythonw.exe" (
  echo [ERROR] .venv not found. Please run: python -m venv .venv ^&^& install deps
  pause
  exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -m app.main
exit /b 0
