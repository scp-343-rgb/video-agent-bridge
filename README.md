# Video Agent Bridge

[![CI](https://github.com/scp-343-rgb/video-agent-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/scp-343-rgb/video-agent-bridge/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](pyproject.toml)

> **Language:** English | [中文文档 (README_ZH.md)](README_ZH.md)

**Video Agent Bridge** is a **local-first, zero-cloud multi-agent MCP collaboration bridge** built for AI video production workflows. It connects **Codex**, **Google Antigravity** (and any standard Stdio MCP client such as Claude Code / Cursor), and **Gemini Web / AI Studio** (via a human-in-the-loop Chrome/Edge companion extension) through a shared **SQLite WAL** hub—eliminating manual copy-pasting of long prompts, shot plans, review reports, and asset paths.

---

## Why Video Agent Bridge?

Multi-agent AI video production usually splits across specialized tools that cannot talk to each other:

| Agent | Default Role (customizable per project room) |
| :--- | :--- |
| **Codex** | **Chief Commander** — shot planning, prompt authoring, task dispatching, rework & final approval |
| **Antigravity** | **Review & Production Engineer** — independent review, quantitative measurement, authorized editing/repair, local archiving, acceptance reports |
| **Claude Code** | **Script & Refactoring Specialist** — long-context script polish, complex code refactoring, cross-module review |
| **Cursor** | **IDE Builder** — fast in-editor implementation, UI/script iteration, interactive debugging |
| **Gemini / Seedance (即梦) / Kling (可灵) / Hailuo (海螺) / Vidu** | **Image & Video Generators** — generate stills or clips from approved prompts & ordered keyframes (human-confirmed via Web Companion or confirmed Volcengine Ark Seedance API) |
| **DeepSeek / Qwen (通义千问) / Doubao (豆包) / Kimi / GLM** | **Chinese LLMs & Reasoning Models** — script reasoning, Chinese prompt refinement, long-context synthesis via Web Companion or confirmed OpenAI-compatible APIs |

Instead of running brittle headless scrapers or cloud relays, **Video Agent Bridge** coordinates everything cleanly on your own machine:

```text
┌───────────────────┐     Stdio MCP (--no-auto-hub)     ┌─────────────────────────┐
│  Codex Desktop /  │ ◄───────────────────────────────► │  Local SQLite WAL Hub   │
│  CLI / Claude     │                                   │    (data/bridge.db)     │
└───────────────────┘                                   │  • Rooms & Roles        │
                                                        │  • Per-Msg Ack Cursors  │
┌───────────────────┐     Stdio MCP (--no-auto-hub)     │  • Atomic Task Claims   │
│    Antigravity    │ ◄───────────────────────────────► │  • Versioned Artifacts  │
└───────────────────┘                                   │  • Approved-Root Check  │
                                                        └───────────┬─────────────┘
                                                                    │ Optional local HTTP/SSE
                                                                    │ (127.0.0.1 + Bearer Token)
                                                        ┌───────────▼─────────────┐
                                                        │   Control Room Web UI   │
                                                        │  + Gemini Web Extension │
                                                        │ (Human-in-the-Loop MV3) │
                                                        └─────────────────────────┘
```

---

## Key Features (v0.2.1)

- **Local-First & Isolated by Default**: Both MCP clients default to `--no-auto-hub` and `mode="room"`. Desktop agents communicate reliably over SQLite WAL without starting a web server or calling external APIs. External dispatch (`mode="api"` / `mode="direct"`) requires an explicit preview + `confirm_external=true`.
- **Zero Missed Messages & Out-of-Order Recovery**:
  - `message_acks` tracks per-(agent, room, message) acknowledgements and advances the contiguous watermark cursor only when earlier messages are handled—replying to Task B never hides earlier unread Task A across restarts.
  - `message_recipients` filters recipients in SQL **before** `LIMIT` pagination.
  - `bridge_get_replies(message_id)` and cursor-backed `bridge_wait_for_messages` eliminate "replied before waiting" races.
- **Atomic Task Dispatch, Claiming & Multi-Round Rework**:
  - `bridge_create_task(..., notify=True, request_id=...)` atomically writes the task and its notification with idempotent deduplication.
  - `bridge_claim_task` enforces single-consumer locking: only `todo` and `changes_requested` start a new round; `review`, `needs_verification`, and `done` reject re-claiming and preserve state.
  - Updating a task to `changes_requested` atomically posts a per-round deduplicated rework notification while preserving prior round replies.
- **Approved-Directory File Sandbox & Verified Media Delivery**:
  - Every room enforces user-approved `allowed_roots`. Nonexistent files, outside paths, symlinks, and Windows NTFS junctions are rejected on both registration and download.
  - `bridge_deliver_media` / `/api/gemini-bridge/deliver-media` validates images with Pillow and decodes frame 1 of videos with FFmpeg + SHA-256 before marking delivery (corrupt files are rejected and flagged `needs_verification`).
- **Hardened Optional Web Control Room & Gemini Web Extension**:
  - Bearer token authentication (`data/.hub_token`), per-room `web_enabled` switch, tightened CORS, and web-side local-path lockout.
  - Chrome/Edge MV3 companion extension (`chrome-extension/`) with single-tab exclusive claiming (HTTP 409), ordered `first_frame` / `last_frame` upload verification, `needs_verification` timeout guard, and manual confirmation before spending generation quota.

---

## Quick Start

### 1. Install Dependencies
```bash
git clone https://github.com/scp-343-rgb/video-agent-bridge.git
cd video-agent-bridge
pip install -e ".[video]"
```
*(Note: The pure Stdio MCP server for Codex ↔ Antigravity text/task collaboration uses only Python standard library + SQLite. `fastapi`, `uvicorn`, `pillow`, and `imageio-ffmpeg` are used for the optional Web Control Hub and media decode verification.)*

### 2. Connect Antigravity
- **Windows (PowerShell):**
  ```powershell
  powershell -ExecutionPolicy Bypass -File ".\antigravity-pack\install_antigravity.ps1"
  ```
- **macOS / Linux:**
  ```bash
  bash ./antigravity-pack/install_antigravity.sh
  ```

### 3. Connect Codex Desktop / CLI
- **Windows (PowerShell — backs up `~/.codex/config.toml` automatically):**
  ```powershell
  powershell -ExecutionPolicy Bypass -File ".\codex-pack\install_codex.ps1"
  ```
- **Manual TOML (`~/.codex/config.toml`):** see [`codex-pack/codex_mcp_snippet.toml`](codex-pack/codex_mcp_snippet.toml).

### 4. Connect Claude Code (CLI / Desktop)
- **Windows (PowerShell — backs up `~/.claude.json` automatically):**
  ```powershell
  powershell -ExecutionPolicy Bypass -File ".\claude-pack\install_claude.ps1"
  ```
- **macOS / Linux:**
  ```bash
  bash ./claude-pack/install_claude.sh
  ```
- **Manual JSON / Guide:** [`claude-pack/claude_mcp_snippet.json`](claude-pack/claude_mcp_snippet.json) & [`claude-pack/CLAUDE.md`](claude-pack/CLAUDE.md).

### 5. Connect Cursor IDE
- **Windows (PowerShell — backs up `~/.cursor/mcp.json` automatically):**
  ```powershell
  powershell -ExecutionPolicy Bypass -File ".\cursor-pack\install_cursor.ps1"
  ```
- **macOS / Linux:**
  ```bash
  bash ./cursor-pack/install_cursor.sh
  ```
- **Manual JSON / Rule:** [`cursor-pack/cursor_mcp_snippet.json`](cursor-pack/cursor_mcp_snippet.json) & [`cursor-pack/video-agent-bridge.mdc`](cursor-pack/video-agent-bridge.mdc) (drop into `.cursor/rules/`).

### 6. Connect China AI Video & LLM Providers (Seedance / 可灵 / 海螺 / Vidu / DeepSeek / Qwen / Doubao / Kimi / GLM)
- See [`china-models-pack/README.md`](china-models-pack/README.md) and [`china-models-pack/.env.example`](china-models-pack/.env.example).
- Works both via the **Multi-AI Chrome/Edge Companion Extension** (auto-detects `jimeng.jianying.com`, `dreamina.capcut.com`, `klingai.com`, `hailuoai.com`, `vidu.cn`, `chat.deepseek.com`, `chat.qwen.ai`, `kimi.moonshot.cn`, `gemini.google.com`, `aistudio.google.com`) **and** via explicit confirmation-gated APIs (`ARK_API_KEY` for Seedance/Doubao, `DEEPSEEK_API_KEY`, `DASHSCOPE_API_KEY`, `MOONSHOT_API_KEY`, `ZHIPU_API_KEY`).

### 7. Optional: Start the Local Control Room & Load Multi-AI Web Extension
1. Start the authenticated local hub (`127.0.0.1:8765`):
   - **Windows:** double-click `start_hub.bat`
   - **macOS / Linux:** `bash scripts/start_hub.sh`
2. Load the Chrome/Edge extension:
   - Open `chrome://extensions/` (or `edge://extensions/`) → enable **Developer mode** → **Load unpacked** → select `chrome-extension/`.
   - Click the extension icon and paste the local token from `data/.hub_token`.
   - Open `https://gemini.google.com` or `https://aistudio.google.com` to see the floating human-in-the-loop companion dock.

---

## Verification & Tests

Run the full isolated acceptance test suite (uses temporary directories only):
```bash
python -X utf8 -B tests/test_bridge.py
```

Covers:
1. Legacy DB non-destructive migration & project-level roles
2. Codex ↔ Antigravity offline dispatch, deduplication, crash/restart recovery & reply-before-wait
3. SQL recipient pagination, approved-root & NTFS junction escape blocking, and external dispatch confirmation gate
4. HTTP Bearer auth, room isolation, single-tab Gemini claiming, Pillow PNG + FFmpeg MP4 decode verification
5. Out-of-order per-message acks, claim state guards (`review` / `needs_verification` / `done`), and multi-round rework notifications

---

## Security, Privacy & Disclaimer

- See [`docs/PRIVACY_AND_SECURITY.md`](docs/PRIVACY_AND_SECURITY.md) for the full security model.
- **Disclaimer**: The optional browser companion extension is designed strictly as a human-in-the-loop local UI helper running inside your own visible browser session. Users are responsible for complying with the Terms of Service of any third-party websites they access.

## License

[MIT](LICENSE)
