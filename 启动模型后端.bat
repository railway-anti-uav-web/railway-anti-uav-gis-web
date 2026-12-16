@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Please set up .venv first. See backend\README.md
  pause
  exit /b 1
)
echo Monitor: http://127.0.0.1:8000/monitor
echo Local model API: http://127.0.0.1:8000/docs
".venv\Scripts\python.exe" -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload
if errorlevel 1 pause
