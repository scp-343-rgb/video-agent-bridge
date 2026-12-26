<#
.SYNOPSIS
  Safe, idempotent installer for connecting Codex Desktop / Codex CLI to Video Agent Bridge.
  Auto-detects repository path and Python executable, backs up ~/.codex/config.toml,
  and configures --no-auto-hub (local-only SQLite MCP mode).
#>
param(
  [string]$PythonExe = "",
  [int]$Port = 8765
)
$ErrorActionPreference = "Stop"

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if (-not $PythonExe) {
  $pyCmd = Get-Command python -ErrorAction SilentlyContinue
  if (-not $pyCmd) { $pyCmd = Get-Command python3 -ErrorAction SilentlyContinue }
  if (-not $pyCmd) { throw "Python executable not found on PATH. Pass -PythonExe <path>." }
  $PythonExe = $pyCmd.Source
}

$pyPosix = $PythonExe -replace '\\', '/'
$mcpPosix = (Join-Path $repoRoot "src\video_agent_bridge\mcp_server.py") -replace '\\', '/'
$dbPosix = (Join-Path $repoRoot "data\bridge.db") -replace '\\', '/'

$codexDir = Join-Path $env:USERPROFILE ".codex"
$configPath = Join-Path $codexDir "config.toml"
$skillTargetDir = Join-Path $codexDir "skills\video-agent-bridge"
$skillSource = Join-Path $PSScriptRoot "SKILL.md"

if (-not (Test-Path $codexDir)) {
  New-Item -ItemType Directory -Path $codexDir -Force | Out-Null
}

# 1. Install Codex skill
New-Item -ItemType Directory -Path $skillTargetDir -Force | Out-Null
Copy-Item -Path $skillSource -Destination (Join-Path $skillTargetDir "SKILL.md") -Force
Write-Host "[OK] Installed Codex Skill -> $skillTargetDir\SKILL.md" -ForegroundColor Green

# 2. Safely configure MCP server in ~/.codex/config.toml (default --no-auto-hub)
$snippet = @"

[mcp_servers.video_agent_bridge]
command = "$pyPosix"
args = ["$mcpPosix", "--agent", "codex", "--no-auto-hub"]

[mcp_servers.video_agent_bridge.env]
PYTHONUTF8 = "1"
VIDEO_BRIDGE_DB = "$dbPosix"
VIDEO_BRIDGE_PORT = "$Port"
"@

if (-not (Test-Path $configPath)) {
  Set-Content -Path $configPath -Value $snippet.TrimStart() -Encoding UTF8
  Write-Host "[OK] Created $configPath with [mcp_servers.video_agent_bridge]" -ForegroundColor Green
} else {
  $raw = Get-Content -Path $configPath -Raw -Encoding UTF8
  if ($raw -match '\[mcp_servers\.video_agent_bridge\]') {
    Write-Host "[SKIP] [mcp_servers.video_agent_bridge] already exists in $configPath." -ForegroundColor Yellow
  } else {
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $backupPath = "$configPath.bak-video-bridge-$stamp"
    Copy-Item -Path $configPath -Destination $backupPath -Force
    Write-Host "[OK] Backed up existing config -> $backupPath" -ForegroundColor Cyan
    Add-Content -Path $configPath -Value $snippet -Encoding UTF8
    Write-Host "[OK] Appended [mcp_servers.video_agent_bridge] to $configPath" -ForegroundColor Green
  }
}

Write-Host ""
Write-Host "Done! Restart Codex Desktop / CLI to load the video_agent_bridge MCP tools." -ForegroundColor Green
