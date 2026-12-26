#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_EXE="${PYTHON_EXE:-$(command -v python3 || command -v python)}"
PORT="${VIDEO_BRIDGE_PORT:-8765}"
TARGET_DIR="${HOME}/.gemini/config/plugins/video-agent-bridge"

mkdir -p "$TARGET_DIR/assets" "$TARGET_DIR/rules" "$TARGET_DIR/skills/video-agent-bridge"
cp "$REPO_ROOT/antigravity-pack/plugin.json" "$TARGET_DIR/plugin.json"
cp "$REPO_ROOT/antigravity-pack/assets/logo.svg" "$TARGET_DIR/assets/logo.svg"
cp "$REPO_ROOT/antigravity-pack/rules/AGENTS.md" "$TARGET_DIR/rules/AGENTS.md"
cp "$REPO_ROOT/antigravity-pack/skills/video-agent-bridge/SKILL.md" "$TARGET_DIR/skills/video-agent-bridge/SKILL.md"

cat > "$TARGET_DIR/mcp_config.json" <<EOF
{
  "mcpServers": {
    "video-agent-bridge": {
      "command": "${PYTHON_EXE}",
      "args": [
        "${REPO_ROOT}/src/video_agent_bridge/mcp_server.py",
        "--agent",
        "antigravity",
        "--no-auto-hub"
      ],
      "env": {
        "PYTHONUTF8": "1",
        "VIDEO_BRIDGE_DB": "${REPO_ROOT}/data/bridge.db",
        "VIDEO_BRIDGE_PORT": "${PORT}"
      }
    }
  }
}
EOF

echo "[OK] Installed Antigravity plugin -> ${TARGET_DIR}"
