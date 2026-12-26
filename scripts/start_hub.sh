#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_EXE="${PYTHON_EXE:-python3}"
PORT="${VIDEO_BRIDGE_PORT:-8765}"
DB_PATH="${VIDEO_BRIDGE_DB:-$ROOT_DIR/data/bridge.db}"

export PYTHONUTF8=1
export PYTHONPATH="$ROOT_DIR/src"
export VIDEO_BRIDGE_DB="$DB_PATH"
export VIDEO_BRIDGE_PORT="$PORT"

HUB_TOKEN="$("$PYTHON_EXE" -c "import os; from pathlib import Path; from video_agent_bridge.security import load_or_create_hub_token; print(load_or_create_hub_token(Path(os.environ['VIDEO_BRIDGE_DB'])))")"
URL="http://127.0.0.1:${PORT}/#token=${HUB_TOKEN}"

echo "Starting Video Agent Bridge Control Hub at http://127.0.0.1:${PORT}"
echo "Token file: $(dirname "$DB_PATH")/.hub_token"
echo "Dashboard URL (with token): ${URL}"

exec "$PYTHON_EXE" -m video_agent_bridge.hub_server --host 127.0.0.1 --port "$PORT" --db "$DB_PATH"
