#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_EXE="${PYTHON_EXE:-$(command -v python3 || command -v python)}"
PORT="${VIDEO_BRIDGE_PORT:-8765}"
CONFIG_PATH="${CURSOR_MCP_CONFIG:-$HOME/.cursor/mcp.json}"

if [ -f "$CONFIG_PATH" ]; then
  BACKUP="${CONFIG_PATH}.bak-video-bridge-$(date +%Y%m%d-%H%M%S)"
  cp "$CONFIG_PATH" "$BACKUP"
  echo "[OK] Backed up existing Cursor MCP config -> $BACKUP"
fi

"$PYTHON_EXE" - "$CONFIG_PATH" "$PYTHON_EXE" "$REPO_ROOT" "$PORT" <<'PY'
import json, sys
from pathlib import Path

cfg_path, py_exe, repo_root, port = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
data = {}
if cfg_path.is_file():
    text = cfg_path.read_text(encoding="utf-8").strip()
    if text:
        data = json.loads(text)

servers = data.setdefault("mcpServers", {})
servers["video-agent-bridge"] = {
    "command": py_exe,
    "args": [f"{repo_root}/src/video_agent_bridge/mcp_server.py", "--agent", "cursor", "--no-auto-hub"],
    "env": {
        "PYTHONUTF8": "1",
        "VIDEO_BRIDGE_DB": f"{repo_root}/data/bridge.db",
        "VIDEO_BRIDGE_PORT": str(port),
    },
}
cfg_path.parent.mkdir(parents=True, exist_ok=True)
cfg_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(f"[OK] Updated Cursor MCP config -> {cfg_path}")
PY

echo "Done! Restart Cursor IDE (or reload MCP servers in Cursor Settings) to use video-agent-bridge."
