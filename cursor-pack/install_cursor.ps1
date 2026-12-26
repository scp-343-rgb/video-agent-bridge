<#
.SYNOPSIS
  Safe, idempotent installer for connecting Cursor IDE to Video Agent Bridge.
  Auto-detects repository root and Python executable, backs up ~/.cursor/mcp.json,
  and merges mcpServers["video-agent-bridge"] with --no-auto-hub (local-only SQLite MCP).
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
  $ConfigPath = Join-Path $env:USERPROFILE ".cursor\mcp.json"
}

$pyPosix = $PythonExe -replace '\\', '/'
$mcpPosix = (Join-Path $repoRoot "src\video_agent_bridge\mcp_server.py") -replace '\\', '/'
$dbPosix = (Join-Path $repoRoot "data\bridge.db") -replace '\\', '/'

if (Test-Path $ConfigPath) {
  $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
  $backup = "$ConfigPath.bak-video-bridge-$stamp"
  Copy-Item -Path $ConfigPath -Destination $backup -Force
  Write-Host "[OK] Backed up existing Cursor MCP config -> $backup" -ForegroundColor Cyan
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
    'args': ['$mcpPosix', '--agent', 'cursor', '--no-auto-hub'],
    'env': {
        'PYTHONUTF8': '1',
        'VIDEO_BRIDGE_DB': '$dbPosix',
        'VIDEO_BRIDGE_PORT': '$Port',
    },
}
cfg_path.parent.mkdir(parents=True, exist_ok=True)
cfg_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
print('[OK] Updated Cursor MCP config ->', cfg_path)
"@

Write-Host ""
Write-Host "Tip: Copy cursor-pack\video-agent-bridge.mdc into your project's .cursor\rules\ folder to enable the Cursor collaboration rule." -ForegroundColor Gray
Write-Host "Done! Restart Cursor IDE (or reload MCP servers in Cursor Settings) to use video-agent-bridge." -ForegroundColor Green
