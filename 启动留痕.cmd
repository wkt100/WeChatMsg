@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m memotrace.launcher
) else (
    python -m memotrace.launcher
)
if errorlevel 1 pause
