@echo off
chcp 936 >nul
cd /d "%~dp0"
title SimulTranslate - Build EXE
if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] .venv not found. Run install-deps first.
  pause
  exit /b 1
)
echo Installing PyInstaller...
".venv\Scripts\python.exe" -m pip install -r requirements-build.txt
if errorlevel 1 goto fail
echo Building EXE (one folder, models not included)...
".venv\Scripts\pyinstaller.exe" --noconfirm --clean SimulTranslate.spec
if errorlevel 1 goto fail
echo.
echo Build OK: dist\SimulTranslate\SimulTranslate.exe
echo Models are downloaded on first run (or run tools\fetch_models.py --all).
pause
exit /b 0
:fail
echo.
echo Build FAILED. Check the log above.
pause
exit /b 1
