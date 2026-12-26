# Changelog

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
