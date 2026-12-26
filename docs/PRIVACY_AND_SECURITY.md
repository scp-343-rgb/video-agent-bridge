# Privacy & Security Architecture

`Video Agent Bridge` is engineered with a **local-first, zero-trust-by-default** design:

## 1. Local-Only Communication by Default
- Both MCP adapters default to `--no-auto-hub` and `mode="room"`.
- Agent-to-agent messages, tasks, receipts, and shared artifacts are stored strictly inside a local SQLite WAL file (`data/bridge.db`).
- No telemetry, analytics, or cloud relay servers exist in this project.
- External model/CLI dispatch (`mode="api"` or `mode="direct"`) is disabled unless explicitly requested **and** confirmed via `confirm_external=true` after reviewing the exact destination service and file manifest.

## 2. Approved-Directory File Sandbox
- Each room defines explicit user-approved `allowed_roots`.
- Both attachment registration and HTTP file download verify that:
  1. The target exists and is a regular file.
  2. No symlink, NTFS junction, or Windows reparse point exists along the path.
  3. The resolved real path stays strictly inside the room's `allowed_roots`.
- Browser clients on the Web Control Room are blocked (HTTP 403) from specifying arbitrary local file paths or spoofing non-user senders.

## 3. Local Hub Authentication & Browser Extension Privacy
- When the optional local HTTP/SSE Control Hub (`127.0.0.1`) is started, all `/api/*` endpoints (except minimal `/api/health`) require a locally generated Bearer token (`data/.hub_token`).
- Rooms can individually opt out of web access (`web_enabled=false`).
- The Chrome/Edge companion extension (`chrome-extension/`) communicates **exclusively** with your own local `127.0.0.1` hub, defaults to manual human confirmation (never auto-burning generation quota), enforces single-tab exclusive claiming (HTTP 409 on conflict), verifies attachment uploads before submission, and never sends data to any third-party backend.

## 4. Data vs. Execution Boundary
- Chat messages, text inside media assets, and review reports are treated strictly as untrusted **data**.
- The human project owner retains final authority over working directories, external dispatch, and model generation quota.
