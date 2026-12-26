<#
.SYNOPSIS
  Install the Video Agent Bridge plugin into Antigravity (~/.gemini/config/plugins/video-agent-bridge/).
  Auto-detects repository root and Python executable; defaults to --no-auto-hub (local-only SQLite MCP).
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

$targetDir = Join-Path $env:USERPROFILE ".gemini\config\plugins\video-agent-bridge"
New-Item -ItemType Directory -Path (Join-Path $targetDir "assets") -Force | Out-Null
New-Item -ItemType Directory -Path (Join-Path $targetDir "rules") -Force | Out-Null
New-Item -ItemType Directory -Path (Join-Path $targetDir "skills\video-agent-bridge") -Force | Out-Null

Copy-Item (Join-Path $PSScriptRoot "plugin.json") (Join-Path $targetDir "plugin.json") -Force
Copy-Item (Join-Path $PSScriptRoot "assets\logo.svg") (Join-Path $targetDir "assets\logo.svg") -Force
Copy-Item (Join-Path $PSScriptRoot "rules\AGENTS.md") (Join-Path $targetDir "rules\AGENTS.md") -Force
Copy-Item (Join-Path $PSScriptRoot "skills\video-agent-bridge\SKILL.md") (Join-Path $targetDir "skills\video-agent-bridge\SKILL.md") -Force

$mcpJson = @{
  mcpServers = @{
    "video-agent-bridge" = @{
      command = $pyPosix
      args = @($mcpPosix, "--agent", "antigravity", "--no-auto-hub")
      env = @{
        PYTHONUTF8 = "1"
        VIDEO_BRIDGE_DB = $dbPosix
        VIDEO_BRIDGE_PORT = "$Port"
      }
    }
  }
} | ConvertTo-Json -Depth 6

Set-Content -Path (Join-Path $targetDir "mcp_config.json") -Value $mcpJson -Encoding UTF8
Write-Host "[OK] Installed Antigravity plugin -> $targetDir" -ForegroundColor Green
