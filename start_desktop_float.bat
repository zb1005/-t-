@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONPATH=%cd%\src

if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" "scripts\run_float.py" --host 127.0.0.1 --port 8050
) else if exist ".venv\Scripts\python.exe" (
    start "" ".venv\Scripts\python.exe" "scripts\run_float.py" --host 127.0.0.1 --port 8050
) else (
    start "" pythonw "scripts\run_float.py" --host 127.0.0.1 --port 8050
)
