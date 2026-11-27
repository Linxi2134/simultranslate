@echo off
chcp 936 >nul
cd /d "%~dp0"
title SimulTranslate - Enable GPU (DirectML) for OCR
if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] .venv not found. Please run install-deps first.
  pause
  exit /b 1
)
echo Installing onnxruntime-directml for AMD/Intel GPU OCR acceleration...
".venv\Scripts\python.exe" -m pip uninstall -y onnxruntime
".venv\Scripts\python.exe" -m pip install --upgrade onnxruntime-directml
echo.
echo Available providers:
".venv\Scripts\python.exe" -c "import onnxruntime as o; print(o.get_available_providers())"
echo.
echo Done. Restart SimulTranslate to use GPU OCR.
pause
