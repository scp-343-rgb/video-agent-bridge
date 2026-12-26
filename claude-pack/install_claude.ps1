<#
.SYNOPSIS
  Safe, idempotent installer for connecting Claude Code (CLI / Desktop) to Video Agent Bridge.
  Auto-detects repository root and Python executable, backs up ~/.claude.json, and merges
  mcpServers["video-agent-bridge"] with --no-auto-hub (local-only SQLite MCP).
#>
param(
  [string]$PythonExe = "",
  [int]$Port = 8765,
  [string]$ConfigPath = ""
)
$ErrorActionPreference = "Stop"

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if (-not $PythonExe) {
  $pyCmd = Get-Command python -ErrorAction SilentlyContinue
  if (-not $pyCmd) { $pyCmd = Get-Command python3 -ErrorAction SilentlyContinue }
  if (-not $pyCmd) { throw "Python executable not found on PATH. Pass -PythonExe <path>." }
  $PythonExe = $pyCmd.Source
}
if (-not $ConfigPath) {
  $ConfigPath = Join-Path $env:USERPROFILE ".claude.json"
}

$pyPosix = $PythonExe -replace '\\', '/'
$mcpPosix = (Join-Path $repoRoot "src\video_agent_bridge\mcp_server.py") -replace '\\', '/'
$dbPosix = (Join-Path $repoRoot "data\bridge.db") -replace '\\', '/'

if (Test-Path $ConfigPath) {
  $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
  $backup = "$ConfigPath.bak-video-bridge-$stamp"
  Copy-Item -Path $ConfigPath -Destination $backup -Force
  Write-Host "[OK] Backed up existing Claude config -> $backup" -ForegroundColor Cyan
}

& $PythonExe -c @"
import json
from pathlib import Path

cfg_path = Path(r'$ConfigPath')
data = {}
if cfg_path.is_file():
    text = cfg_path.read_text(encoding='utf-8').strip()
    if text:
        data = json.loads(text)

servers = data.setdefault('mcpServers', {})
servers['video-agent-bridge'] = {
    'command': '$pyPosix',
    'args': ['$mcpPosix', '--agent', 'claude', '--no-auto-hub'],
    'env': {
        'PYTHONUTF8': '1',
        'VIDEO_BRIDGE_DB': '$dbPosix',
        'VIDEO_BRIDGE_PORT': '$Port',
    },
}
cfg_path.parent.mkdir(parents=True, exist_ok=True)
cfg_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
print('[OK] Updated Claude Code MCP config ->', cfg_path)
"@

Write-Host ""
Write-Host "Tip: You can also copy claude-pack\CLAUDE.md into your project root or ~/.claude/CLAUDE.md." -ForegroundColor Gray
Write-Host "Done! Restart Claude Code to load the video-agent-bridge MCP tools." -ForegroundColor Green
