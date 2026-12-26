# Changelog

## v0.4.0 (2026-12-26)
- **China AI Video/Image & LLM ecosystem support**:
  - Added first-class agents & aliases for **Seedance / 即梦 / Seedream** (`seedance`), **Kling 可灵** (`kling`), **Hailuo 海螺** (`hailuo`), **Vidu** (`vidu`), **DeepSeek V3/R1** (`deepseek`), **Qwen 通义千问** (`qwen`), **Doubao 豆包** (`doubao`), **Kimi** (`kimi`), and **Zhipu GLM** (`glm`).
  - Added explicit confirmation-gated API runners in `runners.py` for **Volcengine Ark Seedance Video API** (`ARK_API_KEY`) and **OpenAI-compatible Chinese LLMs** (`DEEPSEEK_API_KEY`, `DASHSCOPE_API_KEY`, `ARK_API_KEY`, `MOONSHOT_API_KEY`, `ZHIPU_API_KEY`).
  - Generalized HTTP hub endpoints to `/api/web-bridge/{agent_id}/*` (preserving `/api/gemini-bridge/*` compatibility) and extended the Chrome/Edge MV3 companion extension to auto-detect and support **即梦/Dreamina、可灵、海螺、Vidu、DeepSeek、通义千问、Kimi** web portals with the same human-in-the-loop, single-tab claiming, Trusted-Types-safe DOM, and 1-click disconnect controls.
  - Added `china-models-pack/` guide and `.env.example`.

## v0.3.0 (2026-12-26)
- **First-class Claude Code & Cursor support**: Added `claude` and `cursor` to core `DIRECTED_AGENTS`, MCP tool enums, default room roles, and the Web Control Room (presence pills, `@claude`/`@cursor` composer, task assignee selector, and distinct sender badges).
- **Installer packs for Claude Code & Cursor**: Added `claude-pack/` (`install_claude.ps1`, `install_claude.sh`, `claude_mcp_snippet.json`, `CLAUDE.md`) and `cursor-pack/` (`install_cursor.ps1`, `install_cursor.sh`, `cursor_mcp_snippet.json`, `video-agent-bridge.mdc`).
- **Gemini Web Extension hardening**: Replaced all `.innerHTML` usage in `content.js` with pure Trusted-Types-safe DOM construction (fixing Google Trusted Types CSP blocking on `gemini.google.com`), and added a 1-click **Disconnect / Reconnect** button (backed by `POST /api/gemini-bridge/disconnect`) in both the floating dock and extension popup.

## v0.2.1 (2026-12-26)
- **Per-message acknowledgement (`message_acks`) & contiguous watermark cursor**: Replying to a newer message (e.g., Task B) no longer hides earlier unread messages (e.g., Task A) across restarts or default `bridge_wait_for_messages`. Added single-message `bridge_ack_message(message_id=...)` alongside explicit cumulative `up_to_message_id`.
- **Strict task claim & state transition guards**: `bridge_claim_task` only starts a new execution round from `todo` or `changes_requested`; resuming own `in_progress` preserves original `claimed_at` and `claim_token`; `review`, `needs_verification`, and `done` reject re-claiming and preserve state. `bridge_update_task` blocks direct transitions from `review`/`needs_verification`/`done` back to `in_progress`.
- **Atomic per-round rework notifications**: Updating a task to `changes_requested` atomically posts a directed `handoff` notification with `task_id` deduplicated per rework round (`task_rework:{task_id}:round:{round}`), while preserving prior round replies.
- **Open-source readiness**: Removed hardcoded local paths, added cross-platform installers (`antigravity-pack/`, `codex-pack/`, `scripts/start_hub.sh`), `pyproject.toml`, MIT `LICENSE`, Chrome extension PNG icons, GitHub Actions CI, and bilingual documentation.

## v0.2.0 (2026-12-26)
- Added persistent per-(agent, room) cursors, SQL-level `message_recipients` filtering before pagination, atomic task creation + notification, `request_id` deduplication, and atomic claiming.
- Added approved-directory file sandbox (rejecting symlinks/NTFS junctions and outside paths), explicit external-dispatch confirmation preview, local Bearer token authentication, and per-room `web_enabled` authorization.
- Added verified media delivery (`bridge_deliver_media` / `/api/gemini-bridge/deliver-media`) with real PIL image and FFmpeg frame-1 video decode verification + SHA-256 hashing.
- Hardened Gemini Web extension with single-tab exclusive claiming (HTTP 409), ordered frame-slot verification, and `needs_verification` timeout handling.

## v0.1.0 (2026-12-26)
- Initial local SQLite WAL MCP server, FastAPI + SSE Control Room dashboard, Antigravity plugin bundle, Codex MCP pack, and Gemini Web MV3 extension.
