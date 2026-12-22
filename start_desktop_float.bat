@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONPATH=%cd%\src

if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" "scripts\run_float.py" --host 127.0.0.1 --port 8050
    exit /b 0
)

where pythonw >nul 2>&1
if %errorlevel%==0 (
    start "" pythonw "scripts\run_float.py" --host 127.0.0.1 --port 8050
    exit /b 0
)

if exist ".venv\Scripts\python.exe" (
    start "" /B ".venv\Scripts\python.exe" "scripts\run_float.py" --host 127.0.0.1 --port 8050
) else (
    start "" /B python "scripts\run_float.py" --host 127.0.0.1 --port 8050
)

