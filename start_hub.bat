@echo off
chcp 65001 >nul
setlocal

set "ROOT_DIR=%~dp0"
if "%ROOT_DIR:~-1%"=="\" set "ROOT_DIR=%ROOT_DIR:~0,-1%"

if "%PYTHON_EXE%"=="" set "PYTHON_EXE=python"
if "%VIDEO_BRIDGE_PORT%"=="" set "VIDEO_BRIDGE_PORT=8765"
if "%VIDEO_BRIDGE_DB%"=="" set "VIDEO_BRIDGE_DB=%ROOT_DIR%\data\bridge.db"

set "PYTHONUTF8=1"
set "PYTHONPATH=%ROOT_DIR%\src"

echo Initializing local auth token...
for /f "usebackq delims=" %%T in (`"%PYTHON_EXE%" -c "import os; from pathlib import Path; from video_agent_bridge.security import load_or_create_hub_token; print(load_or_create_hub_token(Path(os.environ['VIDEO_BRIDGE_DB'])))"`) do set "HUB_TOKEN=%%T"

if "%HUB_TOKEN%"=="" (
  echo [ERROR] Failed to initialize token. Ensure Python and FastAPI/Uvicorn are installed.
  pause
  exit /b 1
)

echo Starting Video Agent Bridge Control Hub at http://127.0.0.1:%VIDEO_BRIDGE_PORT%
echo Token file: %ROOT_DIR%\data\.hub_token
start "" "http://127.0.0.1:%VIDEO_BRIDGE_PORT%/#token=%HUB_TOKEN%"
"%PYTHON_EXE%" -m video_agent_bridge.hub_server --host 127.0.0.1 --port %VIDEO_BRIDGE_PORT% --db "%VIDEO_BRIDGE_DB%"
