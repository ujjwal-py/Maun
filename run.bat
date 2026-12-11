@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo Missing .venv - run setup.bat first.
  exit /b 1
)

".venv\Scripts\python.exe" -u -m sonar_ai %*
