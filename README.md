<p align="center">
  <img src="docs/assets/banner.svg" alt="Video Agent Bridge Banner" width="100%" />
</p>

<p align="center">
  <a href="https://github.com/scp-343-rgb/video-agent-bridge/actions/workflows/ci.yml"><img src="https://github.com/scp-343-rgb/video-agent-bridge/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT" /></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.10%2B-3776AB.svg" alt="Python 3.10+" /></a>
  <a href="https://github.com/scp-343-rgb/video-agent-bridge/tags"><img src="https://img.shields.io/badge/Version-v0.4.0-6366F1.svg" alt="v0.4.0" /></a>
</p>

<p align="center">
  <strong>English</strong> · <a href="README_ZH.md">中文文档 (README_ZH.md)</a> · <a href="china-models-pack/README.md">国产模型接入指南</a> · <a href="docs/PRIVACY_AND_SECURITY.md">Security &amp; Privacy</a>
</p>

---

**Stop copy-pasting long prompts, storyboards, and review reports between AI windows.**

**Video Agent Bridge** is a **local-first, zero-cloud multi-agent MCP collaboration bridge** built for AI video production and multi-agent engineering. It lets **Codex**, **Google Antigravity**, **Claude Code**, **Cursor**, **Gemini**, **Seedance (即梦 / Dreamina)**, **Kling (可灵)**, **Hailuo (海螺)**, **Vidu**, **DeepSeek**, **Qwen**, **Doubao**, **Kimi**, and **GLM** exchange tasks, receipts, versioned artifacts, and verified local media files through a single **SQLite WAL** hub on your machine.

---

## Visual Overview

### Architecture
<p align="center">
  <img src="docs/assets/architecture.svg" alt="Video Agent Bridge Architecture" width="100%" />
</p>

### Studio Control Room & Multi-AI Web Companion
<p align="center">
  <img src="docs/assets/control-room-preview.svg" alt="Control Room and Web Companion Preview" width="100%" />
</p>

---

## Why Video Agent Bridge?

| Pain Point | Manual Copy-Paste | Headless Browser Scrapers | **Video Agent Bridge** |
| :--- | :---: | :---: | :---: |
| Cross-agent handoffs (Codex / Antigravity / Claude / Cursor) | Repetitive & error-prone | Not supported | **Native Stdio MCP over shared SQLite WAL** |
| Missed / out-of-order messages across restarts | Easy to lose track | N/A | **Per-message `message_acks` + contiguous cursor** |
| Duplicate execution & multi-round rework | Manual tracking | Risk of double-spend | **Atomic `claim_task` + per-round dedup rework notices** |
| Gemini / Seedance / Kling web sessions | Manual upload/paste | Fragile, ToS/anti-bot risk | **Human-in-the-loop MV3 companion (1-click disconnect, single-tab lock)** |
| Local file & quota safety | Manual checking | High blast radius | **Approved-root sandbox + symlink/junction block + `confirm_external=true` gate** |
| Generated image/video quality gate | Manual open & inspect | Text only | **Pillow image + FFmpeg frame-1 decode + SHA-256 verification** |

---

## Supported Agents & Default Roles

All roles are customizable per project room via `bridge_create_room(..., roles={...})`:

| Agent / Platform | Default Role | Integration |
| :--- | :--- | :--- |
| **Codex** | **Chief Commander** — shot planning, prompts, task dispatch, rework & final approval | Stdio MCP (`codex-pack/`) |
| **Antigravity** | **Review & Production Engineer** — independent review, quantitative measurement, authorized repair, archiving | Antigravity Plugin (`antigravity-pack/`) |
| **Claude Code** | **Script & Refactoring Specialist** — long-context script polish, complex code refactoring | Stdio MCP (`claude-pack/`) |
| **Cursor** | **IDE Builder** — fast in-editor implementation, UI/script iteration | Stdio MCP (`cursor-pack/`) |
| **Gemini / Seedance (即梦) / Kling (可灵) / Hailuo (海螺) / Vidu** | **Image & Video Generators** — generate stills/clips from approved prompts & ordered keyframes | Human-confirmed MV3 Extension + Confirmed Seedance/Gemini API |
| **DeepSeek / Qwen / Doubao / Kimi / GLM** | **Chinese LLMs & Reasoning** — script reasoning, Chinese prompt refinement, long-context synthesis | Web Companion + Confirmed OpenAI-compatible APIs |

---

## Quick Start

### 1. Clone & Install
```bash
git clone https://github.com/scp-343-rgb/video-agent-bridge.git
cd video-agent-bridge
pip install -e ".[video]"
```
*(Pure Stdio MCP for desktop agent collaboration requires only Python 3.10+ standard library + SQLite. `fastapi`, `uvicorn`, `pillow`, and `imageio-ffmpeg` power the optional local Control Hub and media decode verification.)*

### 2. Connect Your Agents (All Default to Local-Only `--no-auto-hub`)

- **Antigravity**:
  - Windows: `powershell -ExecutionPolicy Bypass -File ".\antigravity-pack\install_antigravity.ps1"`
  - macOS / Linux: `bash ./antigravity-pack/install_antigravity.sh`
- **Codex Desktop / CLI** (backs up `~/.codex/config.toml` automatically):
  - Windows: `powershell -ExecutionPolicy Bypass -File ".\codex-pack\install_codex.ps1"`
  - Manual TOML: [`codex-pack/codex_mcp_snippet.toml`](codex-pack/codex_mcp_snippet.toml)
- **Claude Code** (backs up `~/.claude.json` automatically):
  - Windows: `powershell -ExecutionPolicy Bypass -File ".\claude-pack\install_claude.ps1"`
  - macOS / Linux: `bash ./claude-pack/install_claude.sh`
- **Cursor IDE** (backs up `~/.cursor/mcp.json` automatically):
  - Windows: `powershell -ExecutionPolicy Bypass -File ".\cursor-pack\install_cursor.ps1"`
  - macOS / Linux: `bash ./cursor-pack/install_cursor.sh`
- **China AI Video & LLMs (Seedance / 可灵 / 海螺 / Vidu / DeepSeek / Qwen / Doubao / Kimi / GLM)**:
  - See [`china-models-pack/README.md`](china-models-pack/README.md) and [`china-models-pack/.env.example`](china-models-pack/.env.example).

### 3. Optional: Launch the Local Control Room & Multi-AI Browser Extension
1. Start the authenticated loopback hub (`127.0.0.1:8765`):
   - **Windows**: double-click `start_hub.bat`
   - **macOS / Linux**: `bash scripts/start_hub.sh`
2. Load `chrome-extension/` in Chrome/Edge (`chrome://extensions/` → **Developer mode** → **Load unpacked**).
3. Paste the local token from `data/.hub_token` into the extension popup.
4. Open Gemini, AI Studio, Seedance/即梦, Kling, Hailuo, Vidu, DeepSeek, Qwen, or Kimi—the floating Trusted-Types-safe companion appears automatically with a 1-click **Disconnect / Reconnect** button.

---

## Verification & Testing

Run the full isolated acceptance test suite (7 suites, temporary directories only):

```bash
python -X utf8 -B tests/test_bridge.py
```

1. Legacy v0.1 DB non-destructive migration & project-level role overrides
2. Codex ↔ Antigravity offline dispatch, deduplication, crash/restart recovery & reply-before-wait
3. SQL recipient pagination, approved-root & NTFS junction escape blocking, and external confirmation gate
4. HTTP Bearer auth, room web isolation, single-tab claiming, Pillow PNG + FFmpeg MP4 decode verification
5. Out-of-order per-message acks, claim state guards (`review` / `needs_verification` / `done`), and multi-round rework notifications
6. Claude Code ↔ Cursor first-class MCP collaboration
7. China AI video & LLM agents (Seedance Ark & DeepSeek confirmation gate, generic `/api/web-bridge/{agent_id}/*`, disconnect)

---

## Security, Privacy & License

- Full security architecture: [`docs/PRIVACY_AND_SECURITY.md`](docs/PRIVACY_AND_SECURITY.md)
- Contributing guide: [`CONTRIBUTING.md`](CONTRIBUTING.md)
- Changelog: [`CHANGELOG.md`](CHANGELOG.md)
- **Disclaimer**: The optional browser companion runs solely as a human-in-the-loop helper inside your own visible browser session and communicates exclusively with `127.0.0.1`. Users are responsible for complying with the Terms of Service of any third-party sites they visit.
- Licensed under the [MIT License](LICENSE).
