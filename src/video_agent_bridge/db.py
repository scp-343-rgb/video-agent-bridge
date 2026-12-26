"""SQLite (WAL) persistence layer for Video Agent Bridge.

Key guarantees:
- Non-destructive migration of existing databases.
- Project-level role config & approved local file roots (no path traversal / symlink escape).
- Per-(agent, room) persistent read/ack cursors so offline/restarted agents never miss messages or replies.
- Database-level recipient filtering (message_recipients) before SQL LIMIT pagination.
- Atomic task creation + notification with request_id deduplication.
- Atomic single-consumer task claiming & message claiming (prevents duplicate execution / quota burn).
- Clear separation of: stored (queued), target_listening, claimed, answered, needs_verification.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .security import guess_mime_type, validate_approved_file, verify_media_file

DEFAULT_PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = DEFAULT_PROJECT_ROOT / "data" / "bridge.db"

DIRECTED_AGENTS = (
    "antigravity",
    "codex",
    "gemini",
    "claude",
    "cursor",
    # China AI Video / Image Generation platforms
    "seedance",
    "kling",
    "hailuo",
    "vidu",
    # China LLMs / Reasoning models
    "deepseek",
    "qwen",
    "doubao",
    "kimi",
    "glm",
)
VALID_AGENTS = (*DIRECTED_AGENTS, "user", "system")
VALID_STAGES = ("planning", "prompts", "generation", "coding", "review", "archive", "general")
VALID_TASK_STATUSES = ("todo", "in_progress", "review", "changes_requested", "needs_verification", "done")
ACTIONABLE_KINDS = ("question", "review", "handoff", "task_assign")
QUEUED_STATUSES = ("queued", "pending")
CLAIMED_STATUSES = ("claimed", "processing")

DEFAULT_PROJECT_ROLES: dict[str, str] = {
    "codex": "总指挥：决定镜头方案、写提示词、派发任务、决定返工和定稿",
    "antigravity": "独立审片、量化测量、按授权剪辑或修复、D 盘归档、提交验收报告",
    "gemini": "根据批准的提示词与指定素材生成图片或视频（人工确认）",
    "claude": "剧本打磨、代码重构、长文本分析与跨模块审查（Claude Code）",
    "cursor": "IDE 内快速编辑、前端/脚本开发与交互调试（Cursor）",
    "seedance": "即梦 / Seedance / Seedream：按批准的提示词与首尾帧生成高清视频或图像（人工确认）",
    "kling": "可灵 Kling：按批准的提示词与关键帧生成视频或图像（人工确认）",
    "hailuo": "海螺 Hailuo（MiniMax）：按批准提示词生成 AI 视频片段（人工确认）",
    "vidu": "Vidu：按参考主体与首尾帧生成一致性视频（人工确认）",
    "deepseek": "DeepSeek（V3/R1）：深度剧本推理、分镜逻辑推演、中文提示词与脚本编写",
    "qwen": "通义千问 Qwen：中文文案创作、多模态理解与工程脚本辅助",
    "doubao": "豆包 Doubao：中文创意发散、配音旁白台词与火山引擎生态协同",
    "kimi": "Kimi（Moonshot）：超长剧本/参考资料汇总与一致性核查",
    "glm": "智谱 GLM：中文内容审校、结构化分镜整理与脚本开发",
    "user": "项目拥有者：保留工作范围、外发与生成额度的最终决定权",
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def resolve_db_path(db_path: str | Path | None = None) -> Path:
    if db_path is not None:
        return Path(db_path).expanduser().resolve()
    env_path = os.environ.get("VIDEO_BRIDGE_DB")
    if env_path:
        return Path(env_path).expanduser().resolve()
    return DEFAULT_DB_PATH


def normalize_agent_id(agent: str) -> str:
    a = (agent or "").strip().lower().lstrip("@")
    aliases = {
        "agy": "antigravity",
        "anti": "antigravity",
        "antigravity": "antigravity",
        "codex": "codex",
        "openai": "codex",
        "commander": "codex",
        "gemini": "gemini",
        "gemini-web": "gemini",
        "gemini-api": "gemini",
        "claude": "claude",
        "claude-code": "claude",
        "claudecode": "claude",
        "anthropic": "claude",
        "cursor": "cursor",
        "cursor-ide": "cursor",
        "seedance": "seedance",
        "seedream": "seedance",
        "jimeng": "seedance",
        "dreamina": "seedance",
        "即梦": "seedance",
        "kling": "kling",
        "klingai": "kling",
        "keling": "kling",
        "可灵": "kling",
        "hailuo": "hailuo",
        "minimax": "hailuo",
        "海螺": "hailuo",
        "vidu": "vidu",
        "deepseek": "deepseek",
        "deepseek-r1": "deepseek",
        "deepseek-v3": "deepseek",
        "ds": "deepseek",
        "qwen": "qwen",
        "tongyi": "qwen",
        "千问": "qwen",
        "通义千问": "qwen",
        "doubao": "doubao",
        "豆包": "doubao",
        "kimi": "kimi",
        "moonshot": "kimi",
        "glm": "glm",
        "zhipu": "glm",
        "智谱": "glm",
        "user": "user",
        "director": "user",
        "human": "user",
        "all": "all",
        "everyone": "all",
    }
    return aliases.get(a, a or "user")


SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 10000;

CREATE TABLE IF NOT EXISTS rooms (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    workspace_dir TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    allowed_roots_json TEXT NOT NULL DEFAULT '[]',
    roles_json TEXT NOT NULL DEFAULT '{}',
    web_enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agents (
    agent_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT '',
    transport TEXT NOT NULL DEFAULT 'mcp',
    status TEXT NOT NULL DEFAULT 'online',
    listener_state TEXT NOT NULL DEFAULT 'offline',
    listener_room_id TEXT NOT NULL DEFAULT '',
    listener_pid INTEGER,
    active_room_id TEXT NOT NULL DEFAULT 'default',
    last_seen_at TEXT NOT NULL,
    meta_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT 'general',
    description TEXT NOT NULL DEFAULT '',
    assignee TEXT NOT NULL DEFAULT 'all',
    created_by TEXT NOT NULL DEFAULT 'user',
    status TEXT NOT NULL DEFAULT 'todo',
    priority TEXT NOT NULL DEFAULT 'normal',
    shot_ref TEXT NOT NULL DEFAULT '',
    result_summary TEXT NOT NULL DEFAULT '',
    review_feedback TEXT NOT NULL DEFAULT '',
    request_id TEXT,
    claimed_by TEXT NOT NULL DEFAULT '',
    claimed_at TEXT NOT NULL DEFAULT '',
    claim_token TEXT NOT NULL DEFAULT '',
    notification_message_id INTEGER,
    rework_round INTEGER NOT NULL DEFAULT 0,
    deliverable_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    sender TEXT NOT NULL,
    recipients_json TEXT NOT NULL DEFAULT '["all"]',
    kind TEXT NOT NULL DEFAULT 'chat',
    content TEXT NOT NULL,
    reply_to INTEGER,
    task_id INTEGER,
    status TEXT NOT NULL DEFAULT 'sent',
    request_id TEXT,
    claimed_by TEXT NOT NULL DEFAULT '',
    claimed_at TEXT NOT NULL DEFAULT '',
    claim_token TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS message_recipients (
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    recipient TEXT NOT NULL,
    PRIMARY KEY (message_id, recipient)
);

-- A rework request may have no message, and its task can move on before a retry.
CREATE TABLE IF NOT EXISTS task_rework_requests (
    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    request_id TEXT NOT NULL,
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    actor TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    implicit_id INTEGER NOT NULL,
    rework_round INTEGER NOT NULL,
    message_id INTEGER REFERENCES messages(id) ON DELETE SET NULL,
    PRIMARY KEY (room_id, request_id)
);
CREATE INDEX IF NOT EXISTS idx_task_rework_history ON task_rework_requests(task_id, actor, implicit_id);

CREATE TABLE IF NOT EXISTS agent_cursors (
    agent_id TEXT NOT NULL,
    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    last_acked_message_id INTEGER NOT NULL DEFAULT 0,
    last_seen_message_id INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (agent_id, room_id)
);

CREATE TABLE IF NOT EXISTS message_acks (
    agent_id TEXT NOT NULL,
    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    acked_at TEXT NOT NULL,
    PRIMARY KEY (agent_id, room_id, message_id)
);

CREATE TABLE IF NOT EXISTS attachments (
    id TEXT PRIMARY KEY,
    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    message_id INTEGER,
    task_id INTEGER,
    artifact_key TEXT,
    file_path TEXT NOT NULL,
    filename TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    slot_label TEXT NOT NULL DEFAULT '',
    slot_order INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL DEFAULT '',
    verified INTEGER NOT NULL DEFAULT 0,
    media_info_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS artifacts (
    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    key TEXT NOT NULL,
    title TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'general',
    content TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    updated_by TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (room_id, key)
);

CREATE TABLE IF NOT EXISTS artifact_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id TEXT NOT NULL,
    key TEXT NOT NULL,
    version INTEGER NOT NULL,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_room_id ON messages(room_id, id);
CREATE INDEX IF NOT EXISTS idx_messages_reply_to ON messages(reply_to);
CREATE INDEX IF NOT EXISTS idx_msg_recip_lookup ON message_recipients(recipient, message_id);
CREATE INDEX IF NOT EXISTS idx_message_acks_lookup ON message_acks(agent_id, room_id, message_id);
CREATE INDEX IF NOT EXISTS idx_tasks_room ON tasks(room_id, status);
CREATE INDEX IF NOT EXISTS idx_attachments_msg ON attachments(message_id);
CREATE INDEX IF NOT EXISTS idx_attachments_task ON attachments(task_id);
CREATE INDEX IF NOT EXISTS idx_events_seq ON events(seq);
"""


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


class BridgeDB:
    """Thread-safe and multi-process-safe SQLite store for Video Agent Bridge."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = resolve_db_path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("PRAGMA busy_timeout = 10000;")
            yield conn
        except Exception:
            try:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            # Non-destructive column upgrades for v0.1.0 databases
            _ensure_column(conn, "rooms", "allowed_roots_json", "TEXT NOT NULL DEFAULT '[]'")
            _ensure_column(conn, "rooms", "roles_json", "TEXT NOT NULL DEFAULT '{}'")
            _ensure_column(conn, "rooms", "web_enabled", "INTEGER NOT NULL DEFAULT 1")

            _ensure_column(conn, "agents", "listener_state", "TEXT NOT NULL DEFAULT 'offline'")
            _ensure_column(conn, "agents", "listener_room_id", "TEXT NOT NULL DEFAULT ''")
            _ensure_column(conn, "agents", "listener_pid", "INTEGER")

            _ensure_column(conn, "tasks", "request_id", "TEXT")
            _ensure_column(conn, "tasks", "claimed_by", "TEXT NOT NULL DEFAULT ''")
            _ensure_column(conn, "tasks", "claimed_at", "TEXT NOT NULL DEFAULT ''")
            _ensure_column(conn, "tasks", "claim_token", "TEXT NOT NULL DEFAULT ''")
            _ensure_column(conn, "tasks", "notification_message_id", "INTEGER")
            _ensure_column(conn, "tasks", "rework_round", "INTEGER NOT NULL DEFAULT 0")
            _ensure_column(conn, "tasks", "deliverable_json", "TEXT NOT NULL DEFAULT '{}'")

            _ensure_column(conn, "messages", "request_id", "TEXT")
            _ensure_column(conn, "messages", "claimed_by", "TEXT NOT NULL DEFAULT ''")
            _ensure_column(conn, "messages", "claimed_at", "TEXT NOT NULL DEFAULT ''")
            _ensure_column(conn, "messages", "claim_token", "TEXT NOT NULL DEFAULT ''")

            _ensure_column(conn, "attachments", "slot_label", "TEXT NOT NULL DEFAULT ''")
            _ensure_column(conn, "attachments", "slot_order", "INTEGER NOT NULL DEFAULT 0")
            _ensure_column(conn, "attachments", "sha256", "TEXT NOT NULL DEFAULT ''")
            _ensure_column(conn, "attachments", "verified", "INTEGER NOT NULL DEFAULT 0")
            _ensure_column(conn, "attachments", "media_info_json", "TEXT NOT NULL DEFAULT '{}'")

            # Unique indexes for request_id deduplication
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_room_req ON messages(room_id, request_id) "
                "WHERE request_id IS NOT NULL AND request_id != ''"
            )
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_room_req ON tasks(room_id, request_id) "
                "WHERE request_id IS NOT NULL AND request_id != ''"
            )

            # Backfill message_recipients for any legacy rows from v0.1.0
            legacy = conn.execute(
                """
                SELECT m.id, m.recipients_json
                FROM messages m
                WHERE NOT EXISTS (SELECT 1 FROM message_recipients mr WHERE mr.message_id = m.id)
                """
            ).fetchall()
            for r in legacy:
                recips = json.loads(r["recipients_json"] or '["all"]')
                for rc in recips:
                    conn.execute(
                        "INSERT OR IGNORE INTO message_recipients (message_id, recipient) VALUES (?, ?)",
                        (int(r["id"]), normalize_agent_id(rc)),
                    )

            now = utc_now_iso()
            conn.execute(
                """
                INSERT OR IGNORE INTO rooms (id, name, workspace_dir, description, allowed_roots_json, roles_json, web_enabled, created_at, updated_at)
                VALUES ('default', '默认视频项目室', '', 'Codex(总指挥) × Antigravity(审片/测量/修复/归档) × Gemini(按批准提示词生成)', '[]', ?, 1, ?, ?)
                """,
                (json.dumps(DEFAULT_PROJECT_ROLES, ensure_ascii=False), now, now),
            )

    def _emit_event(self, conn: sqlite3.Connection, room_id: str, event_type: str, payload: dict[str, Any]) -> int:
        cur = conn.execute(
            "INSERT INTO events (room_id, event_type, payload_json, created_at) VALUES (?, ?, ?, ?)",
            (room_id, event_type, json.dumps(payload, ensure_ascii=False), utc_now_iso()),
        )
        return int(cur.lastrowid)

    # ------------------------------------------------------------------
    # Rooms & Project-Level Roles / Approved Roots
    # ------------------------------------------------------------------
    def _format_room(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["allowed_roots"] = json.loads(d.pop("allowed_roots_json", "[]") or "[]")
        raw_roles = json.loads(d.pop("roles_json", "{}") or "{}")
        merged_roles = dict(DEFAULT_PROJECT_ROLES)
        merged_roles.update(raw_roles)
        d["roles"] = merged_roles
        d["web_enabled"] = bool(d.get("web_enabled", 1))
        return d

    def create_room(
        self,
        room_id: str,
        name: str | None = None,
        workspace_dir: str = "",
        description: str = "",
        allowed_roots: list[str] | None = None,
        roles: dict[str, str] | None = None,
        web_enabled: bool | None = None,
    ) -> dict[str, Any]:
        rid = (room_id or "").strip().lower().replace(" ", "-")
        if not rid:
            rid = f"project-{uuid.uuid4().hex[:6]}"
        now = utc_now_iso()
        display_name = (name or rid).strip()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute("SELECT * FROM rooms WHERE id = ?", (rid,)).fetchone()
            if existing:
                old_roots = json.loads(existing["allowed_roots_json"] or "[]")
                new_roots = allowed_roots if allowed_roots is not None else old_roots
                old_roles = json.loads(existing["roles_json"] or "{}")
                merged_roles = dict(DEFAULT_PROJECT_ROLES)
                merged_roles.update(old_roles)
                if roles:
                    merged_roles.update(roles)
                new_web = int(web_enabled) if web_enabled is not None else int(existing["web_enabled"])
                conn.execute(
                    """
                    UPDATE rooms
                    SET name = ?,
                        workspace_dir = COALESCE(NULLIF(?, ''), workspace_dir),
                        description = COALESCE(NULLIF(?, ''), description),
                        allowed_roots_json = ?,
                        roles_json = ?,
                        web_enabled = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        display_name,
                        workspace_dir,
                        description,
                        json.dumps(new_roots, ensure_ascii=False),
                        json.dumps(merged_roles, ensure_ascii=False),
                        new_web,
                        now,
                        rid,
                    ),
                )
            else:
                init_roots = list(allowed_roots) if allowed_roots is not None else ([workspace_dir] if workspace_dir.strip() else [])
                init_roles = dict(DEFAULT_PROJECT_ROLES)
                if roles:
                    init_roles.update(roles)
                conn.execute(
                    """
                    INSERT INTO rooms (id, name, workspace_dir, description, allowed_roots_json, roles_json, web_enabled, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rid,
                        display_name,
                        workspace_dir,
                        description,
                        json.dumps(init_roots, ensure_ascii=False),
                        json.dumps(init_roles, ensure_ascii=False),
                        1 if web_enabled is None else int(web_enabled),
                        now,
                        now,
                    ),
                )
            row = self._format_room(conn.execute("SELECT * FROM rooms WHERE id = ?", (rid,)).fetchone())
            self._emit_event(conn, rid, "room_updated", row)
            conn.execute("COMMIT")
        return row

    def get_room(self, room_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM rooms WHERE id = ?", (room_id,)).fetchone()
        return self._format_room(row) if row else None

    def ensure_room(self, room_id: str) -> dict[str, Any]:
        rid = (room_id or "default").strip() or "default"
        found = self.get_room(rid)
        if found:
            return found
        return self.create_room(rid, name=rid)

    def list_rooms(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT r.*,
                       (SELECT COUNT(*) FROM messages m WHERE m.room_id = r.id) AS message_count,
                       (SELECT COUNT(*) FROM tasks t WHERE t.room_id = r.id AND t.status != 'done') AS open_task_count,
                       (SELECT COUNT(*) FROM artifacts a WHERE a.room_id = r.id) AS artifact_count
                FROM rooms r
                ORDER BY r.updated_at DESC
                """
            ).fetchall()
        return [self._format_room(r) for r in rows]

    # ------------------------------------------------------------------
    # Agents / Presence & Listener State
    # ------------------------------------------------------------------
    def heartbeat_agent(
        self,
        agent_id: str,
        display_name: str | None = None,
        role: str = "",
        transport: str = "mcp",
        status: str = "online",
        listener_state: str | None = None,
        listener_room_id: str | None = None,
        active_room_id: str = "default",
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        aid = normalize_agent_id(agent_id)
        defaults = {
            "codex": ("Codex 总指挥", DEFAULT_PROJECT_ROLES["codex"]),
            "antigravity": ("Antigravity 审片/归档", DEFAULT_PROJECT_ROLES["antigravity"]),
            "gemini": ("Gemini 生成端", DEFAULT_PROJECT_ROLES["gemini"]),
            "claude": ("Claude Code", DEFAULT_PROJECT_ROLES["claude"]),
            "cursor": ("Cursor IDE", DEFAULT_PROJECT_ROLES["cursor"]),
            "seedance": ("Seedance / 即梦", DEFAULT_PROJECT_ROLES["seedance"]),
            "kling": ("可灵 Kling", DEFAULT_PROJECT_ROLES["kling"]),
            "hailuo": ("海螺 Hailuo", DEFAULT_PROJECT_ROLES["hailuo"]),
            "vidu": ("Vidu", DEFAULT_PROJECT_ROLES["vidu"]),
            "deepseek": ("DeepSeek", DEFAULT_PROJECT_ROLES["deepseek"]),
            "qwen": ("通义千问 Qwen", DEFAULT_PROJECT_ROLES["qwen"]),
            "doubao": ("豆包 Doubao", DEFAULT_PROJECT_ROLES["doubao"]),
            "kimi": ("Kimi", DEFAULT_PROJECT_ROLES["kimi"]),
            "glm": ("智谱 GLM", DEFAULT_PROJECT_ROLES["glm"]),
            "user": ("项目拥有者 (你)", DEFAULT_PROJECT_ROLES["user"]),
        }
        d_name, d_role = defaults.get(aid, (aid.title(), ""))
        now = utc_now_iso()
        l_state = listener_state or ("listening" if status == "watching" else "connected")
        l_room = listener_room_id if listener_room_id is not None else (active_room_id or "default")
        pid = os.getpid()

        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT INTO agents (agent_id, display_name, role, transport, status, listener_state, listener_room_id, listener_pid, active_room_id, last_seen_at, meta_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(agent_id) DO UPDATE SET
                    display_name = COALESCE(NULLIF(excluded.display_name, ''), agents.display_name),
                    role = COALESCE(NULLIF(excluded.role, ''), agents.role),
                    transport = excluded.transport,
                    status = excluded.status,
                    listener_state = excluded.listener_state,
                    listener_room_id = excluded.listener_room_id,
                    listener_pid = excluded.listener_pid,
                    active_room_id = excluded.active_room_id,
                    last_seen_at = excluded.last_seen_at,
                    meta_json = excluded.meta_json
                """,
                (
                    aid,
                    display_name or d_name,
                    role or d_role,
                    transport,
                    status,
                    l_state,
                    l_room,
                    pid,
                    active_room_id or "default",
                    now,
                    json.dumps(meta or {}, ensure_ascii=False),
                ),
            )
            row = self._format_agent(conn.execute("SELECT * FROM agents WHERE agent_id = ?", (aid,)).fetchone())
            self._emit_event(conn, active_room_id or "default", "agent_heartbeat", row)
            conn.execute("COMMIT")
        return row

    def _format_agent(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["meta"] = json.loads(d.pop("meta_json", "{}") or "{}")
        try:
            dt = datetime.fromisoformat(d["last_seen_at"])
            age = (datetime.now(timezone.utc) - dt).total_seconds()
            d["seconds_since_seen"] = round(max(0.0, age), 1)
            d["is_live"] = bool(age < 90 and d.get("status") != "offline" and d.get("listener_state") != "offline")
            d["is_listening"] = bool(age < 25 and d.get("listener_state") == "listening" and d.get("status") != "offline")
            if not d["is_live"]:
                d["effective_state"] = "offline"
            elif d["is_listening"]:
                d["effective_state"] = "listening"
            else:
                d["effective_state"] = "connected"
        except Exception:
            d["seconds_since_seen"] = None
            d["is_live"] = False
            d["is_listening"] = False
            d["effective_state"] = "offline"
        return d

    def list_agents(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM agents ORDER BY agent_id ASC").fetchall()
        return [self._format_agent(r) for r in rows]

    def get_agent_presence(self, agent_id: str) -> dict[str, Any]:
        aid = normalize_agent_id(agent_id)
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM agents WHERE agent_id = ?", (aid,)).fetchone()
        if not row:
            return {
                "agent_id": aid,
                "is_live": False,
                "is_listening": False,
                "effective_state": "offline",
                "listener_room_id": "",
            }
        return self._format_agent(row)

    # ------------------------------------------------------------------
    # Persistent Per-(Agent, Room) Cursors & Per-Message Acknowledgements
    # ------------------------------------------------------------------
    def get_cursor(self, agent_id: str, room_id: str) -> dict[str, Any]:
        aid = normalize_agent_id(agent_id)
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM agent_cursors WHERE agent_id = ? AND room_id = ?", (aid, room_id)
            ).fetchone()
        if not row:
            return {
                "agent_id": aid,
                "room_id": room_id,
                "last_acked_message_id": 0,
                "last_seen_message_id": 0,
            }
        return dict(row)

    def _advance_contiguous_cursor_tx(self, conn: sqlite3.Connection, agent_id: str, room_id: str) -> dict[str, Any]:
        """Advance last_acked_message_id ONLY across a contiguous prefix of acked messages
        addressed to agent_id (excluding self-sent messages). Never skips earlier un-acked messages!
        """
        aid = normalize_agent_id(agent_id)
        now = utc_now_iso()
        cur_row = conn.execute(
            "SELECT last_acked_message_id, last_seen_message_id FROM agent_cursors WHERE agent_id = ? AND room_id = ?",
            (aid, room_id),
        ).fetchone()
        watermark = int(cur_row["last_acked_message_id"]) if cur_row else 0
        seen = int(cur_row["last_seen_message_id"]) if cur_row else 0

        rows = conn.execute(
            """
            SELECT DISTINCT m.id,
                   CASE WHEN ma.message_id IS NOT NULL THEN 1 ELSE 0 END AS is_acked
            FROM messages m
            JOIN message_recipients mr ON mr.message_id = m.id
            LEFT JOIN message_acks ma
                   ON ma.agent_id = ? AND ma.room_id = m.room_id AND ma.message_id = m.id
            WHERE m.room_id = ?
              AND mr.recipient IN (?, 'all')
              AND m.sender != ?
              AND m.id > ?
            ORDER BY m.id ASC
            """,
            (aid, room_id, aid, aid, watermark),
        ).fetchall()

        new_watermark = watermark
        for r in rows:
            if int(r["is_acked"]) == 1:
                new_watermark = int(r["id"])
            else:
                break

        conn.execute(
            """
            INSERT INTO agent_cursors (agent_id, room_id, last_acked_message_id, last_seen_message_id, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(agent_id, room_id) DO UPDATE SET
                last_acked_message_id = MAX(agent_cursors.last_acked_message_id, excluded.last_acked_message_id),
                last_seen_message_id = MAX(agent_cursors.last_seen_message_id, excluded.last_seen_message_id),
                updated_at = excluded.updated_at
            """,
            (aid, room_id, new_watermark, max(seen, new_watermark), now),
        )
        return dict(
            conn.execute(
                "SELECT * FROM agent_cursors WHERE agent_id = ? AND room_id = ?", (aid, room_id)
            ).fetchone()
        )

    def _ack_single_message_tx(self, conn: sqlite3.Connection, agent_id: str, room_id: str, message_id: int) -> dict[str, Any]:
        aid = normalize_agent_id(agent_id)
        now = utc_now_iso()
        conn.execute(
            """
            INSERT OR IGNORE INTO message_acks (agent_id, room_id, message_id, acked_at)
            VALUES (?, ?, ?, ?)
            """,
            (aid, room_id, int(message_id), now),
        )
        self._mark_seen_tx(conn, aid, room_id, int(message_id))
        return self._advance_contiguous_cursor_tx(conn, aid, room_id)

    def ack_message(self, agent_id: str, room_id: str, message_id: int) -> dict[str, Any]:
        """Acknowledge ONE specific message without skipping earlier un-acked messages."""
        self.ensure_room(room_id)
        aid = normalize_agent_id(agent_id)
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT id, room_id FROM messages WHERE id = ?", (int(message_id),)).fetchone()
            if not row:
                conn.execute("COMMIT")
                raise ValueError(f"消息 #{message_id} 不存在")
            target_room = row["room_id"]
            cursor = self._ack_single_message_tx(conn, aid, target_room, int(message_id))
            conn.execute("COMMIT")
        return cursor

    def ack_messages(self, agent_id: str, room_id: str, up_to_message_id: int) -> dict[str, Any]:
        """Explicit cumulative acknowledgement up to `up_to_message_id` (inclusive)."""
        self.ensure_room(room_id)
        aid = normalize_agent_id(agent_id)
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            # Record per-message acks for all messages addressed to this agent up to up_to_message_id
            mrows = conn.execute(
                """
                SELECT DISTINCT m.id
                FROM messages m
                JOIN message_recipients mr ON mr.message_id = m.id
                WHERE m.room_id = ?
                  AND mr.recipient IN (?, 'all')
                  AND m.sender != ?
                  AND m.id <= ?
                """,
                (room_id, aid, aid, int(up_to_message_id)),
            ).fetchall()
            for r in mrows:
                conn.execute(
                    "INSERT OR IGNORE INTO message_acks (agent_id, room_id, message_id, acked_at) VALUES (?, ?, ?, ?)",
                    (aid, room_id, int(r["id"]), now),
                )
            conn.execute(
                """
                INSERT INTO agent_cursors (agent_id, room_id, last_acked_message_id, last_seen_message_id, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(agent_id, room_id) DO UPDATE SET
                    last_acked_message_id = MAX(agent_cursors.last_acked_message_id, excluded.last_acked_message_id),
                    last_seen_message_id = MAX(agent_cursors.last_seen_message_id, excluded.last_seen_message_id),
                    updated_at = excluded.updated_at
                """,
                (aid, room_id, int(up_to_message_id), int(up_to_message_id), now),
            )
            row = self._advance_contiguous_cursor_tx(conn, aid, room_id)
            conn.execute("COMMIT")
        return row

    def _mark_seen_tx(self, conn: sqlite3.Connection, agent_id: str, room_id: str, max_id: int) -> None:
        if max_id <= 0:
            return
        aid = normalize_agent_id(agent_id)
        now = utc_now_iso()
        conn.execute(
            """
            INSERT INTO agent_cursors (agent_id, room_id, last_acked_message_id, last_seen_message_id, updated_at)
            VALUES (?, ?, 0, ?, ?)
            ON CONFLICT(agent_id, room_id) DO UPDATE SET
                last_seen_message_id = MAX(agent_cursors.last_seen_message_id, excluded.last_seen_message_id),
                updated_at = excluded.updated_at
            """,
            (aid, room_id, int(max_id), now),
        )

    # ------------------------------------------------------------------
    # Attachments (Strictly validated inside room's approved directories)
    # ------------------------------------------------------------------
    def _parse_attachment_spec(self, item: Any, index: int) -> tuple[str, str, int]:
        if isinstance(item, dict):
            path = str(item.get("path") or item.get("file_path") or "").strip()
            slot = str(item.get("slot") or item.get("slot_label") or "").strip()
            order = int(item.get("order", index))
            return path, slot, order
        return str(item).strip(), "", index

    def _register_attachments_tx(
        self,
        conn: sqlite3.Connection,
        room: dict[str, Any],
        file_specs: list[Any] | None,
        *,
        message_id: int | None = None,
        task_id: int | None = None,
        artifact_key: str | None = None,
        verify_media: bool = False,
    ) -> list[dict[str, Any]]:
        if not file_specs:
            return []
        registered: list[dict[str, Any]] = []
        now = utc_now_iso()
        allowed_roots = room.get("allowed_roots") or []
        workspace_dir = room.get("workspace_dir") or ""

        for idx, spec in enumerate(file_specs):
            raw_path, slot_label, slot_order = self._parse_attachment_spec(spec, idx)
            if not raw_path:
                continue
            # Strictly reject nonexistent, outside-root, or symlink-redirected files!
            real_path = validate_approved_file(raw_path, allowed_roots, workspace_dir)
            size = real_path.stat().st_size
            mime = guess_mime_type(real_path)
            sha = ""
            verified = 0
            media_info: dict[str, Any] = {}
            if verify_media:
                v = verify_media_file(real_path)
                if not v.get("ok"):
                    raise ValueError(f"媒体文件校验未通过（{real_path.name}）：{v.get('error')}")
                sha = v.get("sha256", "")
                verified = 1
                media_info = v

            att_id = uuid.uuid4().hex[:16]
            conn.execute(
                """
                INSERT INTO attachments (
                    id, room_id, message_id, task_id, artifact_key,
                    file_path, filename, mime_type, size_bytes,
                    slot_label, slot_order, sha256, verified, media_info_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    att_id,
                    room["id"],
                    message_id,
                    task_id,
                    artifact_key,
                    str(real_path),
                    real_path.name,
                    mime,
                    size,
                    slot_label,
                    slot_order,
                    sha,
                    verified,
                    json.dumps(media_info, ensure_ascii=False),
                    now,
                ),
            )
            registered.append(
                {
                    "id": att_id,
                    "filename": real_path.name,
                    "file_path": str(real_path),
                    "mime_type": mime,
                    "size_bytes": size,
                    "slot_label": slot_label,
                    "slot_order": slot_order,
                    "sha256": sha,
                    "verified": bool(verified),
                    "media_info": media_info,
                    "exists": True,
                    "url": f"/api/files/{att_id}",
                }
            )
        return registered

    def get_attachment(self, attachment_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM attachments WHERE id = ?", (attachment_id,)).fetchone()
        return dict(row) if row else None

    def validate_attachment_for_download(self, attachment_id: str) -> tuple[dict[str, Any], Path]:
        att = self.get_attachment(attachment_id)
        if not att:
            raise FileNotFoundError("Attachment not registered")
        room = self.get_room(att["room_id"])
        if not room:
            raise PermissionError("Room not found")
        real_path = validate_approved_file(
            att["file_path"],
            room.get("allowed_roots") or [],
            room.get("workspace_dir") or "",
        )
        return att, real_path

    def _format_attachment_row(self, r: sqlite3.Row) -> dict[str, Any]:
        d = dict(r)
        p = Path(d["file_path"])
        return {
            "id": d["id"],
            "filename": d["filename"],
            "file_path": d["file_path"],
            "mime_type": d["mime_type"],
            "size_bytes": d["size_bytes"],
            "slot_label": d.get("slot_label", ""),
            "slot_order": d.get("slot_order", 0),
            "sha256": d.get("sha256", ""),
            "verified": bool(d.get("verified", 0)),
            "media_info": json.loads(d.get("media_info_json") or "{}"),
            "exists": p.exists() and p.is_file(),
            "url": f"/api/files/{d['id']}",
        }

    def _hydrate_attachments(
        self,
        conn: sqlite3.Connection,
        *,
        message_ids: list[int] | None = None,
        task_ids: list[int] | None = None,
    ) -> dict[int, list[dict[str, Any]]]:
        result: dict[int, list[dict[str, Any]]] = {}
        if message_ids:
            placeholders = ",".join("?" for _ in message_ids)
            rows = conn.execute(
                f"SELECT * FROM attachments WHERE message_id IN ({placeholders}) ORDER BY slot_order ASC, created_at ASC",
                message_ids,
            ).fetchall()
            for r in rows:
                result.setdefault(int(r["message_id"]), []).append(self._format_attachment_row(r))
        if task_ids:
            placeholders = ",".join("?" for _ in task_ids)
            rows = conn.execute(
                f"SELECT * FROM attachments WHERE task_id IN ({placeholders}) ORDER BY slot_order ASC, created_at ASC",
                task_ids,
            ).fetchall()
            for r in rows:
                result.setdefault(int(r["task_id"]), []).append(self._format_attachment_row(r))
        return result

    # ------------------------------------------------------------------
    # Messages (Unified Lifecycle + Request-ID Deduplication + SQL Filtering)
    # ------------------------------------------------------------------
    def _compute_initial_status(self, recipients: list[str], kind: str, reply_to: int | None, requested_status: str | None) -> str:
        if requested_status and requested_status != "auto":
            # Normalize legacy status names
            if requested_status == "pending":
                return "queued"
            if requested_status == "processing":
                return "claimed"
            return requested_status
        if reply_to is not None:
            return "sent"
        has_directed_agent = any(r in DIRECTED_AGENTS for r in recipients)
        if has_directed_agent and kind in ACTIONABLE_KINDS:
            return "queued"
        return "sent"

    def post_message(
        self,
        room_id: str,
        sender: str,
        content: str,
        recipients: list[str] | None = None,
        kind: str = "chat",
        reply_to: int | None = None,
        task_id: int | None = None,
        attachments: list[Any] | None = None,
        status: str = "auto",
        request_id: str | None = None,
        meta: dict[str, Any] | None = None,
        verify_media: bool = False,
    ) -> dict[str, Any]:
        room = self.ensure_room(room_id)
        rid = room["id"]
        norm_sender = normalize_agent_id(sender)
        norm_recips = list(dict.fromkeys(normalize_agent_id(r) for r in (recipients or ["all"]) if r))
        if not norm_recips:
            norm_recips = ["all"]
        clean_req_id = (request_id or "").strip() or None
        final_status = self._compute_initial_status(norm_recips, kind or "chat", reply_to, status)
        now = utc_now_iso()

        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            # Idempotency check by (room_id, request_id)
            if clean_req_id:
                dup = conn.execute(
                    "SELECT * FROM messages WHERE room_id = ? AND request_id = ?", (rid, clean_req_id)
                ).fetchone()
                if dup:
                    msg = self._format_messages(conn, [dup])[0]
                    msg["deduplicated"] = True
                    conn.execute("COMMIT")
                    return msg

            cur = conn.execute(
                """
                INSERT INTO messages (
                    room_id, sender, recipients_json, kind, content,
                    reply_to, task_id, status, request_id, meta_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rid,
                    norm_sender,
                    json.dumps(norm_recips, ensure_ascii=False),
                    kind or "chat",
                    content,
                    reply_to,
                    task_id,
                    final_status,
                    clean_req_id,
                    json.dumps(meta or {}, ensure_ascii=False),
                    now,
                ),
            )
            msg_id = int(cur.lastrowid)
            for rc in norm_recips:
                conn.execute(
                    "INSERT OR IGNORE INTO message_recipients (message_id, recipient) VALUES (?, ?)",
                    (msg_id, rc),
                )

            if reply_to is not None:
                conn.execute("UPDATE messages SET status = 'answered' WHERE id = ?", (reply_to,))
                # Only ack the exact replied message — never skip earlier un-acked messages!
                self._ack_single_message_tx(conn, norm_sender, rid, int(reply_to))

            atts = self._register_attachments_tx(
                conn, room, attachments, message_id=msg_id, verify_media=verify_media
            )
            conn.execute("UPDATE rooms SET updated_at = ? WHERE id = ?", (now, rid))
            msg = {
                "id": msg_id,
                "room_id": rid,
                "sender": norm_sender,
                "recipients": norm_recips,
                "kind": kind or "chat",
                "content": content,
                "reply_to": reply_to,
                "task_id": task_id,
                "status": final_status,
                "request_id": clean_req_id,
                "claimed_by": "",
                "claimed_at": "",
                "claim_token": "",
                "meta": meta or {},
                "attachments": atts,
                "created_at": now,
                "deduplicated": False,
            }
            self._emit_event(conn, rid, "message_created", msg)
            conn.execute("COMMIT")
        return msg

    def _format_messages(self, conn: sqlite3.Connection, rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
        if not rows:
            return []
        ids = [int(r["id"]) for r in rows]
        att_map = self._hydrate_attachments(conn, message_ids=ids)
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            mid = int(d["id"])
            out.append(
                {
                    "id": mid,
                    "room_id": d["room_id"],
                    "sender": d["sender"],
                    "recipients": json.loads(d["recipients_json"] or '["all"]'),
                    "kind": d["kind"],
                    "content": d["content"],
                    "reply_to": d["reply_to"],
                    "task_id": d["task_id"],
                    "status": d["status"],
                    "request_id": d.get("request_id"),
                    "claimed_by": d.get("claimed_by", ""),
                    "claimed_at": d.get("claimed_at", ""),
                    "claim_token": d.get("claim_token", ""),
                    "meta": json.loads(d.get("meta_json") or "{}"),
                    "attachments": att_map.get(mid, []),
                    "created_at": d["created_at"],
                }
            )
        return out

    def get_message(self, message_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
            if not row:
                return None
            return self._format_messages(conn, [row])[0]

    def get_replies(self, message_id: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM messages WHERE reply_to = ? ORDER BY id ASC", (int(message_id),)
            ).fetchall()
            return self._format_messages(conn, rows)

    def read_messages(
        self,
        room_id: str = "default",
        since_id: int | None = None,
        limit: int = 50,
        for_agent: str | None = None,
        exclude_sender: str | None = None,
        only_queued: bool = False,
        reply_to: int | None = None,
        unread_only: bool = False,
    ) -> list[dict[str, Any]]:
        """Read messages with SQL-level recipient filtering BEFORE LIMIT pagination."""
        limit = max(1, min(int(limit), 200))
        target = normalize_agent_id(for_agent) if for_agent else None
        excl = normalize_agent_id(exclude_sender) if exclude_sender else None

        effective_since = since_id
        if unread_only and target:
            cursor = self.get_cursor(target, room_id)
            effective_since = max(int(effective_since or 0), int(cursor["last_acked_message_id"]))

        joins = ""
        clauses = ["m.room_id = ?"]
        params: list[Any] = [room_id]

        if target:
            joins = "JOIN message_recipients mr ON mr.message_id = m.id"
            clauses.append("mr.recipient IN (?, 'all')")
            params.append(target)
        if unread_only and target:
            clauses.append(
                "NOT EXISTS (SELECT 1 FROM message_acks ma WHERE ma.agent_id = ? AND ma.room_id = m.room_id AND ma.message_id = m.id)"
            )
            params.append(target)
        if excl:
            clauses.append("m.sender != ?")
            params.append(excl)
        if only_queued:
            clauses.append("m.status IN ('queued', 'pending')")
        if reply_to is not None:
            clauses.append("m.reply_to = ?")
            params.append(int(reply_to))
        if effective_since is not None and effective_since > 0:
            clauses.append("m.id > ?")
            params.append(int(effective_since))

        where_sql = " AND ".join(clauses)
        with self.connect() as conn:
            if effective_since is not None and effective_since >= 0 and (effective_since > 0 or unread_only):
                rows = conn.execute(
                    f"SELECT DISTINCT m.* FROM messages m {joins} WHERE {where_sql} ORDER BY m.id ASC LIMIT ?",
                    [*params, limit],
                ).fetchall()
            else:
                rows = list(
                    reversed(
                        conn.execute(
                            f"SELECT DISTINCT m.* FROM messages m {joins} WHERE {where_sql} ORDER BY m.id DESC LIMIT ?",
                            [*params, limit],
                        ).fetchall()
                    )
                )
            msgs = self._format_messages(conn, rows)
            if target and msgs:
                self._mark_seen_tx(conn, target, room_id, msgs[-1]["id"])
        return msgs

    def get_pending_for_agent(self, agent_id: str, room_id: str | None = None) -> list[dict[str, Any]]:
        target = normalize_agent_id(agent_id)
        clauses = ["m.status IN ('queued', 'pending')", "mr.recipient IN (?, 'all')", "m.sender != ?"]
        params: list[Any] = [target, target]
        if room_id:
            clauses.append("m.room_id = ?")
            params.append(room_id)
        sql = (
            f"SELECT DISTINCT m.* FROM messages m "
            f"JOIN message_recipients mr ON mr.message_id = m.id "
            f"WHERE {' AND '.join(clauses)} ORDER BY m.id ASC"
        )
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return self._format_messages(conn, rows)

    def get_unread_for_agent(self, agent_id: str, room_id: str, limit: int = 50) -> list[dict[str, Any]]:
        return self.read_messages(
            room_id=room_id,
            for_agent=agent_id,
            exclude_sender=agent_id,
            unread_only=True,
            limit=limit,
        )

    def claim_message(
        self,
        message_id: int,
        claimer_id: str,
        claim_token: str | None = None,
    ) -> dict[str, Any]:
        """Atomically claim a queued message (enforces single tab / single consumer)."""
        claimer = normalize_agent_id(claimer_id)
        token = (claim_token or uuid.uuid4().hex[:12]).strip()
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (int(message_id),)).fetchone()
            if not row:
                conn.execute("COMMIT")
                return {"ok": False, "error": f"消息 #{message_id} 不存在", "not_found": True}
            status = row["status"]
            if status == "answered":
                msg = self._format_messages(conn, [row])[0]
                conn.execute("COMMIT")
                return {"ok": False, "conflict": True, "already_answered": True, "error": "该消息已回执结单", "message": msg}
            if status in CLAIMED_STATUSES:
                msg = self._format_messages(conn, [row])[0]
                if row["claimed_by"] == claimer and (not claim_token or row["claim_token"] == claim_token):
                    conn.execute("COMMIT")
                    return {"ok": True, "already_claimed_by_me": True, "claim_token": row["claim_token"], "message": msg}
                conn.execute("COMMIT")
                return {
                    "ok": False,
                    "conflict": True,
                    "error": f"消息 #{message_id} 已被 {row['claimed_by']} (token={row['claim_token']}) 领取，禁止重复执行。",
                    "message": msg,
                }
            conn.execute(
                "UPDATE messages SET status = 'claimed', claimed_by = ?, claimed_at = ?, claim_token = ? WHERE id = ?",
                (claimer, now, token, int(message_id)),
            )
            updated = conn.execute("SELECT * FROM messages WHERE id = ?", (int(message_id),)).fetchone()
            msg = self._format_messages(conn, [updated])[0]
            self._emit_event(conn, msg["room_id"], "message_updated", msg)
            conn.execute("COMMIT")
        return {"ok": True, "already_claimed_by_me": False, "claim_token": token, "message": msg}

    def mark_message_status(self, message_id: int, status: str, meta_patch: dict[str, Any] | None = None) -> dict[str, Any] | None:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (int(message_id),)).fetchone()
            if not row:
                conn.execute("COMMIT")
                return None
            meta = json.loads(row["meta_json"] or "{}")
            if meta_patch:
                meta.update(meta_patch)
            conn.execute(
                "UPDATE messages SET status = ?, meta_json = ? WHERE id = ?",
                (status, json.dumps(meta, ensure_ascii=False), int(message_id)),
            )
            updated = conn.execute("SELECT * FROM messages WHERE id = ?", (int(message_id),)).fetchone()
            msg = self._format_messages(conn, [updated])[0]
            self._emit_event(conn, msg["room_id"], "message_updated", msg)
            conn.execute("COMMIT")
        return msg

    def wait_for_reply(
        self,
        request_message_id: int,
        timeout_seconds: float = 90.0,
        poll_interval: float = 0.25,
    ) -> dict[str, Any] | None:
        deadline = time.monotonic() + max(0.0, timeout_seconds)
        while True:
            replies = self.get_replies(request_message_id)
            if replies:
                return replies[-1]
            if time.monotonic() >= deadline:
                return None
            time.sleep(poll_interval)

    def wait_for_messages(
        self,
        room_id: str,
        for_agent: str,
        since_id: int | None = None,
        timeout_seconds: float = 60.0,
        poll_interval: float = 0.25,
        transport: str = "mcp-stdio",
    ) -> tuple[list[dict[str, Any]], int]:
        """Wait for unread messages using persisted per-(agent, room) cursor by default.
        Never skips replies or backlog that arrived before waiting started!
        """
        target = normalize_agent_id(for_agent)
        self.ensure_room(room_id)
        use_unread_mode = since_id is None or since_id < 0
        if use_unread_mode:
            cursor = self.get_cursor(target, room_id)
            effective_since = int(cursor["last_acked_message_id"])
        else:
            effective_since = int(since_id)

        deadline = time.monotonic() + max(0.0, timeout_seconds)
        last_hb = 0.0
        while True:
            now_mono = time.monotonic()
            if now_mono - last_hb >= 2.0:
                self.heartbeat_agent(
                    target,
                    transport=transport,
                    status="watching",
                    listener_state="listening",
                    listener_room_id=room_id,
                    active_room_id=room_id,
                )
                last_hb = now_mono

            msgs = self.read_messages(
                room_id=room_id,
                since_id=None if use_unread_mode else effective_since,
                for_agent=target,
                exclude_sender=target,
                unread_only=use_unread_mode,
                limit=50,
            )
            if msgs:
                self.heartbeat_agent(
                    target,
                    transport=transport,
                    status="online",
                    listener_state="connected",
                    listener_room_id=room_id,
                    active_room_id=room_id,
                )
                return msgs, effective_since
            if time.monotonic() >= deadline:
                self.heartbeat_agent(
                    target,
                    transport=transport,
                    status="online",
                    listener_state="connected",
                    listener_room_id=room_id,
                    active_room_id=room_id,
                )
                return [], effective_since
            time.sleep(poll_interval)

    # ------------------------------------------------------------------
    # Shared Artifacts
    # ------------------------------------------------------------------
    def set_artifact(
        self,
        room_id: str,
        key: str,
        content: str,
        updated_by: str,
        title: str | None = None,
        category: str = "general",
        attachments: list[Any] | None = None,
    ) -> dict[str, Any]:
        room = self.ensure_room(room_id)
        rid = room["id"]
        clean_key = (key or "").strip().lower().replace(" ", "_")
        if not clean_key:
            raise ValueError("Artifact key cannot be empty")
        now = utc_now_iso()
        author = normalize_agent_id(updated_by)
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT * FROM artifacts WHERE room_id = ? AND key = ?", (rid, clean_key)
            ).fetchone()
            version = (int(existing["version"]) + 1) if existing else 1
            final_title = (title or (existing["title"] if existing else clean_key)).strip()
            final_cat = category or (existing["category"] if existing else "general")
            conn.execute(
                """
                INSERT INTO artifacts (room_id, key, title, category, content, version, updated_by, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(room_id, key) DO UPDATE SET
                    title = excluded.title,
                    category = excluded.category,
                    content = excluded.content,
                    version = excluded.version,
                    updated_by = excluded.updated_by,
                    updated_at = excluded.updated_at
                """,
                (rid, clean_key, final_title, final_cat, content, version, author, now),
            )
            conn.execute(
                """
                INSERT INTO artifact_versions (room_id, key, version, title, content, updated_by, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (rid, clean_key, version, final_title, content, author, now),
            )
            atts = self._register_attachments_tx(conn, room, attachments, artifact_key=clean_key)
            conn.execute("UPDATE rooms SET updated_at = ? WHERE id = ?", (now, rid))
            art = {
                "room_id": rid,
                "key": clean_key,
                "title": final_title,
                "category": final_cat,
                "content": content,
                "version": version,
                "updated_by": author,
                "updated_at": now,
                "attachments": atts,
            }
            self._emit_event(conn, rid, "artifact_updated", art)
            conn.execute("COMMIT")
        return art

    def get_artifact(self, room_id: str, key: str) -> dict[str, Any] | None:
        clean_key = (key or "").strip().lower().replace(" ", "_")
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM artifacts WHERE room_id = ? AND key = ?", (room_id, clean_key)
            ).fetchone()
            if not row:
                return None
            d = dict(row)
            att_rows = conn.execute(
                "SELECT * FROM attachments WHERE room_id = ? AND artifact_key = ? ORDER BY slot_order ASC, created_at ASC",
                (room_id, clean_key),
            ).fetchall()
            d["attachments"] = [self._format_attachment_row(a) for a in att_rows]
        return d

    def list_artifacts(self, room_id: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM artifacts WHERE room_id = ? ORDER BY updated_at DESC", (room_id,)
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                att_rows = conn.execute(
                    "SELECT * FROM attachments WHERE room_id = ? AND artifact_key = ? ORDER BY slot_order ASC, created_at ASC",
                    (room_id, d["key"]),
                ).fetchall()
                d["attachments"] = [self._format_attachment_row(a) for a in att_rows]
                out.append(d)
        return out

    # ------------------------------------------------------------------
    # Tasks (Atomic Creation + Notification, Deduplication, Atomic Claiming)
    # ------------------------------------------------------------------
    def _format_task_row(self, conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["deliverable"] = json.loads(d.pop("deliverable_json", "{}") or "{}")
        d["attachments"] = self._hydrate_attachments(conn, task_ids=[int(d["id"])]).get(int(d["id"]), [])
        return d

    def get_task(self, task_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            if not row:
                return None
            return self._format_task_row(conn, row)

    def create_task(
        self,
        room_id: str,
        title: str,
        created_by: str,
        assignee: str = "all",
        stage: str = "general",
        description: str = "",
        priority: str = "normal",
        shot_ref: str = "",
        attachments: list[Any] | None = None,
        request_id: str | None = None,
        notify: bool = True,
    ) -> dict[str, Any]:
        """Atomically create a task (with request_id deduplication) and optionally post its task_assign notification."""
        room = self.ensure_room(room_id)
        rid = room["id"]
        now = utc_now_iso()
        norm_stage = stage if stage in VALID_STAGES else "general"
        norm_assignee = normalize_agent_id(assignee)
        norm_creator = normalize_agent_id(created_by)
        clean_req_id = (request_id or "").strip() or None

        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if clean_req_id:
                existing = conn.execute(
                    "SELECT * FROM tasks WHERE room_id = ? AND request_id = ?", (rid, clean_req_id)
                ).fetchone()
                if existing:
                    task = self._format_task_row(conn, existing)
                    notif = None
                    if task.get("notification_message_id"):
                        mrow = conn.execute(
                            "SELECT * FROM messages WHERE id = ?", (int(task["notification_message_id"]),)
                        ).fetchone()
                        if mrow:
                            notif = self._format_messages(conn, [mrow])[0]
                    conn.execute("COMMIT")
                    return {"task": task, "notification_message": notif, "deduplicated": True}

            cur = conn.execute(
                """
                INSERT INTO tasks (
                    room_id, title, stage, description, assignee, created_by,
                    status, priority, shot_ref, request_id, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'todo', ?, ?, ?, ?, ?)
                """,
                (
                    rid,
                    title.strip(),
                    norm_stage,
                    description,
                    norm_assignee,
                    norm_creator,
                    priority,
                    shot_ref,
                    clean_req_id,
                    now,
                    now,
                ),
            )
            task_id = int(cur.lastrowid)
            atts = self._register_attachments_tx(conn, room, attachments, task_id=task_id)

            notif_msg: dict[str, Any] | None = None
            if notify:
                recips = [norm_assignee] if norm_assignee != "all" else ["all"]
                msg_status = "queued" if norm_assignee in DIRECTED_AGENTS else "sent"
                msg_req_id = f"task_assign:{clean_req_id}" if clean_req_id else None
                shot_txt = f" [{shot_ref}]" if shot_ref else ""
                body = f"【任务派发 #{task_id}{shot_txt}】{title.strip()}\n阶段：{norm_stage}\n说明：{description or '（无补充说明）'}"
                mcur = conn.execute(
                    """
                    INSERT INTO messages (
                        room_id, sender, recipients_json, kind, content,
                        reply_to, task_id, status, request_id, meta_json, created_at
                    )
                    VALUES (?, ?, ?, 'task_assign', ?, NULL, ?, ?, ?, ?, ?)
                    """,
                    (
                        rid,
                        norm_creator,
                        json.dumps(recips, ensure_ascii=False),
                        body,
                        task_id,
                        msg_status,
                        msg_req_id,
                        json.dumps({"task_id": task_id, "shot_ref": shot_ref, "stage": norm_stage}, ensure_ascii=False),
                        now,
                    ),
                )
                notif_id = int(mcur.lastrowid)
                for rc in recips:
                    conn.execute(
                        "INSERT OR IGNORE INTO message_recipients (message_id, recipient) VALUES (?, ?)",
                        (notif_id, rc),
                    )
                # Mirror attachments onto the notification message so receivers & Gemini Web see them immediately
                notif_atts = self._register_attachments_tx(conn, room, attachments, message_id=notif_id)
                conn.execute("UPDATE tasks SET notification_message_id = ? WHERE id = ?", (notif_id, task_id))
                notif_msg = {
                    "id": notif_id,
                    "room_id": rid,
                    "sender": norm_creator,
                    "recipients": recips,
                    "kind": "task_assign",
                    "content": body,
                    "reply_to": None,
                    "task_id": task_id,
                    "status": msg_status,
                    "request_id": msg_req_id,
                    "claimed_by": "",
                    "claimed_at": "",
                    "claim_token": "",
                    "meta": {"task_id": task_id, "shot_ref": shot_ref, "stage": norm_stage},
                    "attachments": notif_atts,
                    "created_at": now,
                }
                self._emit_event(conn, rid, "message_created", notif_msg)

            conn.execute("UPDATE rooms SET updated_at = ? WHERE id = ?", (now, rid))
            task_row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            task = self._format_task_row(conn, task_row)
            task["attachments"] = atts
            self._emit_event(conn, rid, "task_created", task)
            conn.execute("COMMIT")
        return {"task": task, "notification_message": notif_msg, "deduplicated": False}

    def claim_task(self, task_id: int, agent_id: str, claim_token: str | None = None) -> dict[str, Any]:
        """Atomically claim a task for execution; idempotent for same agent, rejects concurrent rival claims."""
        claimer = normalize_agent_id(agent_id)
        token = (claim_token or uuid.uuid4().hex[:12]).strip()
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            if not row:
                conn.execute("COMMIT")
                return {"ok": False, "error": f"任务 #{task_id} 不存在", "not_found": True}

            assignee = row["assignee"]
            if assignee not in ("all", claimer) and claimer not in ("codex", "user"):
                task = self._format_task_row(conn, row)
                conn.execute("COMMIT")
                return {
                    "ok": False,
                    "forbidden": True,
                    "error": f"任务 #{task_id} 指派给 {assignee}，{claimer} 无权越权领取。",
                    "task": task,
                }

            status = row["status"]
            if status == "done":
                task = self._format_task_row(conn, row)
                conn.execute("COMMIT")
                return {
                    "ok": False,
                    "conflict": True,
                    "already_done": True,
                    "status": "done",
                    "error": "任务已完成（done），禁止重复执行。",
                    "task": task,
                }

            if status == "review":
                task = self._format_task_row(conn, row)
                conn.execute("COMMIT")
                return {
                    "ok": False,
                    "conflict": True,
                    "status": "review",
                    "error": "任务已提交审核（review），禁止重复领取，需等待指挥方定稿或明确发起返工。",
                    "task": task,
                }

            if status == "needs_verification":
                task = self._format_task_row(conn, row)
                conn.execute("COMMIT")
                return {
                    "ok": False,
                    "conflict": True,
                    "status": "needs_verification",
                    "error": "任务处于待核对状态（needs_verification），禁止重复领取，请先人工核对或由指挥方明确发起返工。",
                    "task": task,
                }

            if status == "in_progress":
                task = self._format_task_row(conn, row)
                if row["claimed_by"] == claimer:
                    conn.execute("COMMIT")
                    return {"ok": True, "already_claimed_by_me": True, "claim_token": row["claim_token"], "task": task}
                conn.execute("COMMIT")
                return {
                    "ok": False,
                    "conflict": True,
                    "status": "in_progress",
                    "error": f"任务 #{task_id} 已被 {row['claimed_by']} 领取执行中。",
                    "task": task,
                }

            if status not in ("todo", "changes_requested"):
                task = self._format_task_row(conn, row)
                conn.execute("COMMIT")
                return {
                    "ok": False,
                    "conflict": True,
                    "status": status,
                    "error": f"任务当前状态为 `{status}`，仅允许从 `todo` 或 `changes_requested` 开始新一轮领取。",
                    "task": task,
                }

            conn.execute(
                """
                UPDATE tasks
                SET status = 'in_progress', claimed_by = ?, claimed_at = ?, claim_token = ?, updated_at = ?
                WHERE id = ?
                """,
                (claimer, now, token, now, int(task_id)),
            )
            if row["notification_message_id"]:
                conn.execute(
                    "UPDATE messages SET status = 'claimed', claimed_by = ?, claimed_at = ?, claim_token = ? "
                    "WHERE id = ? AND status IN ('queued', 'pending')",
                    (claimer, now, token, int(row["notification_message_id"])),
                )
            updated = conn.execute("SELECT * FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            task = self._format_task_row(conn, updated)
            self._emit_event(conn, task["room_id"], "task_updated", task)
            conn.execute("COMMIT")
        return {"ok": True, "already_claimed_by_me": False, "claim_token": token, "task": task}

    def _rework_replay_tx(
        self, conn: sqlite3.Connection, task: sqlite3.Row, actor: str,
        key: str, payload: str, implicit: bool,
    ) -> dict[str, Any] | None:
        """Resolve a retry before changing claims, registering files or emitting events."""
        rid, tid = task["room_id"], task["id"]
        conflict = {"ok": False, "conflict": True,
                    "error": "返工请求 ID 已有其他用途或内容不同，请核对原请求。"}
        prior = conn.execute(
            "SELECT * FROM task_rework_requests WHERE room_id=? AND request_id=?", (rid, key)
        ).fetchone()
        if implicit and (prior is None or prior["payload_json"] != payload):
            # Without a caller key, identical feedback may be a delayed retry.
            # Intentional repeated feedback in a new round needs a fresh explicit ID.
            prior = conn.execute(
                """SELECT * FROM task_rework_requests WHERE task_id=? AND actor=?
                   AND implicit_id=1 AND payload_json=? ORDER BY rework_round DESC LIMIT 1""",
                (tid, actor, payload),
            ).fetchone() or prior
        if prior is not None:
            if prior["task_id"] != tid or prior["actor"] != actor or prior["payload_json"] != payload:
                return conflict
            msg = conn.execute("SELECT * FROM messages WHERE id=?", (prior["message_id"],)).fetchone()
            original_round = prior["rework_round"]
        else:
            # v0.2.1 installations may already contain a handoff without a request record.
            msg = conn.execute(
                "SELECT * FROM messages WHERE room_id=? AND request_id=?", (rid, key)
            ).fetchone()
            request = json.loads(payload)
            if not msg and implicit and task["rework_round"]:
                previous = conn.execute(
                    """SELECT m.* FROM messages m WHERE room_id=? AND task_id=? AND sender=?
                       AND kind='handoff' AND request_id LIKE ? AND NOT EXISTS (
                         SELECT 1 FROM task_rework_requests r
                         WHERE r.room_id=m.room_id AND r.request_id=m.request_id
                       ) ORDER BY id DESC""",
                    (rid, tid, actor, f"task_rework:{tid}:round:%"),
                )
                for row in previous:
                    meta = json.loads(row["meta_json"])
                    if (row["request_id"] == f"task_rework:{tid}:round:{meta.get('rework_round')}"
                            and meta.get("review_feedback") == (request["feedback"] or "")):
                        msg = row
                        break
            if not msg:
                return None
            meta = json.loads(msg["meta_json"])
            original_round = meta.get("rework_round")
            if (msg["kind"] != "handoff" or msg["sender"] != actor or msg["task_id"] != tid
                    or not original_round or not request["notify"]
                    or meta.get("review_feedback") != (request["feedback"] or "")
                    or (request["assignee"] and request["assignee"] not in json.loads(msg["recipients_json"]))):
                return conflict
        result = {"ok": True, "deduplicated": True, "task": self._format_task_row(conn, task),
                  "rework_round": task["rework_round"], "original_rework_round": original_round}
        if msg:
            result["notification_message"] = self._format_messages(conn, [msg])[0]
        return result

    def update_task(
        self,
        task_id: int,
        *,
        actor: str = "user",
        status: str | None = None,
        assignee: str | None = None,
        result_summary: str | None = None,
        review_feedback: str | None = None,
        description: str | None = None,
        attachments: list[Any] | None = None,
        deliverable: dict[str, Any] | None = None,
        verify_media: bool = False,
        request_id: str | None = None,
        notify_on_rework: bool = True,
    ) -> dict[str, Any]:
        norm_actor = normalize_agent_id(actor)
        now = utc_now_iso()
        if status is not None and status not in VALID_TASK_STATUSES:
            return {"ok": False, "error": f"无效任务状态：{status}"}

        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute("SELECT * FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            if not existing:
                conn.execute("COMMIT")
                return {"ok": False, "not_found": True, "error": f"任务 #{task_id} 不存在"}

            allowed_actors = {
                existing["assignee"],
                existing["claimed_by"],
                existing["created_by"],
                "codex",
                "user",
            }
            if existing["assignee"] != "all" and norm_actor not in allowed_actors:
                conn.execute("COMMIT")
                return {
                    "ok": False,
                    "forbidden": True,
                    "error": f"{norm_actor} 无权修改属于 {existing['assignee']} 的任务 #{task_id}。",
                }

            old_status = existing["status"]
            new_status = status if status is not None else old_status
            is_commander = norm_actor in ("codex", "user", existing["created_by"])

            # A metadata-only edit on a pending task isn't a new request.
            rework = status == "changes_requested"
            if rework:
                if not is_commander:
                    conn.execute("COMMIT")
                    return {"ok": False, "forbidden": True, "error": "只有指挥方可发起返工。"}
                request_key = (request_id or "").strip()
                implicit = not request_key
                next_round = int(existing["rework_round"] or 0) + (old_status != "changes_requested")
                rework_req_id = request_key or f"task_rework:{task_id}:round:{max(1, next_round)}"
                payload = json.dumps({
                    "feedback": review_feedback, "assignee": normalize_agent_id(assignee) if assignee else None,
                    "summary": result_summary, "description": description, "notify": bool(notify_on_rework),
                    "deliverable": deliverable, "verify_media": bool(verify_media),
                    "attachments": [self._parse_attachment_spec(a, i) for i, a in enumerate(attachments or [])],
                }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                replay = self._rework_replay_tx(conn, existing, norm_actor, rework_req_id, payload, implicit)
                if replay is not None:
                    conn.execute("COMMIT")
                    return replay
                if old_status == "changes_requested":
                    conn.execute("COMMIT")
                    return {"ok": False, "conflict": True, "error": "上一轮返工仍待领取，请先核对当前通知。"}

            # Guard state transitions so update_task cannot bypass claim_task or self-approve
            if new_status != old_status:
                if new_status == "done" and not is_commander:
                    conn.execute("COMMIT")
                    return {
                        "ok": False,
                        "forbidden": True,
                        "error": f"仅总指挥（codex）、任务创建者或用户可将任务置为 `{new_status}`。",
                    }
                if old_status == "done" and new_status not in ("changes_requested", "todo"):
                    conn.execute("COMMIT")
                    return {
                        "ok": False,
                        "conflict": True,
                        "error": f"已完成任务不可直接转为 `{new_status}`，如需返工请由指挥方置为 `changes_requested`。",
                    }
                if new_status == "in_progress" and old_status in ("review", "needs_verification", "done"):
                    conn.execute("COMMIT")
                    return {
                        "ok": False,
                        "conflict": True,
                        "error": f"任务当前为 `{old_status}`，禁止直接切换回 `in_progress`，需先明确发起返工（`changes_requested`）再重新领取。",
                    }

            room = self.get_room(existing["room_id"])
            assert room is not None

            new_assignee = normalize_agent_id(assignee) if assignee else existing["assignee"]
            new_result = result_summary if result_summary is not None else existing["result_summary"]
            new_feedback = review_feedback if review_feedback is not None else existing["review_feedback"]
            new_desc = description if description is not None else existing["description"]
            old_deliv = json.loads(existing["deliverable_json"] or "{}")
            if deliverable:
                old_deliv.update(deliverable)

            # Reset claim when returning task to todo / changes_requested for a rework cycle
            claimed_by = existing["claimed_by"]
            claimed_at = existing["claimed_at"]
            claim_token = existing["claim_token"]
            rework_round = int(existing["rework_round"] or 0)
            notif_id = existing["notification_message_id"]
            rework_notif: dict[str, Any] | None = None

            if status == "todo" or rework:
                claimed_by = ""
                claimed_at = ""
                claim_token = ""

            if rework:
                rework_round += 1
                notif_id = None

            self._register_attachments_tx(
                conn, room, attachments, task_id=int(task_id), verify_media=verify_media
            )

            # Atomically post per-round deduplicated rework notification inside the SAME transaction
            if rework:
                if notify_on_rework:
                    recips = [new_assignee] if new_assignee != "all" else ["all"]
                    msg_status = "queued" if new_assignee in DIRECTED_AGENTS else "sent"
                    shot_txt = f" [{existing['shot_ref']}]" if existing["shot_ref"] else ""
                    body = (
                        f"【返工通知 #{task_id} · 第 {rework_round} 轮{shot_txt}】{existing['title']}\n"
                        f"返工意见：{new_feedback or '请按要求返工'}"
                    )
                    mcur = conn.execute(
                        """
                        INSERT INTO messages (
                            room_id, sender, recipients_json, kind, content,
                            reply_to, task_id, status, request_id, meta_json, created_at
                        )
                        VALUES (?, ?, ?, 'handoff', ?, NULL, ?, ?, ?, ?, ?)
                        """,
                        (
                            existing["room_id"],
                            norm_actor,
                            json.dumps(recips, ensure_ascii=False),
                            body,
                            int(task_id),
                            msg_status,
                            rework_req_id,
                            json.dumps(
                                {
                                    "task_id": int(task_id),
                                    "rework_round": rework_round,
                                    "shot_ref": existing["shot_ref"],
                                    "review_feedback": new_feedback,
                                },
                                ensure_ascii=False,
                            ),
                            now,
                        ),
                    )
                    new_mid = int(mcur.lastrowid)
                    for rc in recips:
                        conn.execute(
                            "INSERT OR IGNORE INTO message_recipients (message_id, recipient) VALUES (?, ?)",
                            (new_mid, rc),
                        )
                    rework_atts = self._register_attachments_tx(
                        conn, room, attachments, message_id=new_mid, verify_media=verify_media
                    )
                    notif_id = new_mid
                    rework_notif = {
                        "id": new_mid,
                        "room_id": existing["room_id"],
                        "sender": norm_actor,
                        "recipients": recips,
                        "kind": "handoff",
                        "content": body,
                        "reply_to": None,
                        "task_id": int(task_id),
                        "status": msg_status,
                        "request_id": rework_req_id,
                        "claimed_by": "",
                        "claimed_at": "",
                        "claim_token": "",
                        "meta": {
                            "task_id": int(task_id),
                            "rework_round": rework_round,
                            "shot_ref": existing["shot_ref"],
                            "review_feedback": new_feedback,
                        },
                        "attachments": rework_atts,
                        "created_at": now,
                    }
                    self._emit_event(conn, existing["room_id"], "message_created", rework_notif)
                conn.execute(
                    """INSERT INTO task_rework_requests
                       (room_id, request_id, task_id, actor, payload_json, implicit_id, rework_round, message_id)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (existing["room_id"], rework_req_id, task_id, norm_actor, payload, int(implicit),
                     rework_round, notif_id),
                )

            conn.execute(
                """
                UPDATE tasks
                SET status = ?, assignee = ?, result_summary = ?, review_feedback = ?, description = ?,
                    claimed_by = ?, claimed_at = ?, claim_token = ?, rework_round = ?,
                    notification_message_id = ?, deliverable_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_status,
                    new_assignee,
                    new_result,
                    new_feedback,
                    new_desc,
                    claimed_by,
                    claimed_at,
                    claim_token,
                    rework_round,
                    notif_id,
                    json.dumps(old_deliv, ensure_ascii=False),
                    now,
                    int(task_id),
                ),
            )
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            task = self._format_task_row(conn, row)
            self._emit_event(conn, task["room_id"], "task_updated", task)
            conn.execute("COMMIT")
        res: dict[str, Any] = {"ok": True, "task": task, "rework_round": rework_round}
        if rework_notif is not None:
            res["notification_message"] = rework_notif
        if rework:
            res["deduplicated"] = False
        return res

    def list_tasks(
        self,
        room_id: str = "default",
        assignee: str | None = None,
        stage: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["room_id = ?"]
        params: list[Any] = [room_id]
        if assignee:
            clauses.append("assignee = ?")
            params.append(normalize_agent_id(assignee))
        if stage:
            clauses.append("stage = ?")
            params.append(stage)
        if status:
            clauses.append("status = ?")
            params.append(status)
        sql = f"SELECT * FROM tasks WHERE {' AND '.join(clauses)} ORDER BY id DESC"
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [self._format_task_row(conn, r) for r in rows]

    # ------------------------------------------------------------------
    # Verified Media Output Delivery (Gemini / Antigravity Output Gate)
    # ------------------------------------------------------------------
    def deliver_verified_media(
        self,
        *,
        room_id: str,
        sender: str,
        file_path: str,
        reply_to: int | None = None,
        task_id: int | None = None,
        summary: str = "",
        recipients: list[str] | None = None,
    ) -> dict[str, Any]:
        """Verify that a generated image/video exists inside approved roots and actually decodes,
        then register it and deliver receipt/task update. Rejects and marks needs_verification on failure.
        """
        room = self.ensure_room(room_id)
        try:
            real_path = validate_approved_file(
                file_path, room.get("allowed_roots") or [], room.get("workspace_dir") or ""
            )
        except Exception as exc:
            if reply_to is not None:
                self.mark_message_status(reply_to, "needs_verification", {"verify_error": str(exc)})
            if task_id is not None:
                self.update_task(task_id, actor=sender, status="needs_verification", review_feedback=str(exc))
            return {"ok": False, "status": "needs_verification", "error": str(exc)}

        v = verify_media_file(real_path)
        if not v.get("ok"):
            err = v.get("error", "媒体解码校验失败")
            if reply_to is not None:
                self.mark_message_status(reply_to, "needs_verification", {"verify_error": err})
            if task_id is not None:
                self.update_task(task_id, actor=sender, status="needs_verification", review_feedback=err)
            return {"ok": False, "status": "needs_verification", "error": err, "verification": v}

        # Resolve target recipients / task_id from original message if replying
        final_recips = recipients
        final_task_id = task_id
        if reply_to is not None:
            orig = self.get_message(reply_to)
            if orig:
                room_id = orig["room_id"]
                if not final_recips:
                    final_recips = [orig["sender"]]
                if final_task_id is None:
                    final_task_id = orig.get("task_id")

        body = summary.strip() or (
            f"已验证并回传生成媒体：`{real_path.name}`"
            f"（{v.get('width', '?')}x{v.get('height', '?')}, {v.get('size_bytes')} bytes, sha256={v.get('sha256', '')[:12]}）"
        )
        msg = self.post_message(
            room_id=room_id,
            sender=sender,
            content=body,
            recipients=final_recips or ["codex", "antigravity"],
            kind="handoff",
            reply_to=reply_to,
            task_id=final_task_id,
            attachments=[str(real_path)],
            status="sent",
            meta={"verified_media": v},
            verify_media=True,
        )

        updated_task = None
        if final_task_id is not None:
            t_res = self.update_task(
                final_task_id,
                actor=sender,
                status="review",
                result_summary=body,
                attachments=[str(real_path)],
                deliverable={"verified_media": v, "message_id": msg["id"]},
                verify_media=True,
            )
            updated_task = t_res.get("task") if t_res.get("ok") else None

        return {
            "ok": True,
            "status": "delivered",
            "verification": v,
            "message": msg,
            "task": updated_task,
        }

    # ------------------------------------------------------------------
    # Events (SSE)
    # ------------------------------------------------------------------
    def get_latest_event_seq(self) -> int:
        with self.connect() as conn:
            row = conn.execute("SELECT COALESCE(MAX(seq), 0) AS m FROM events").fetchone()
        return int(row["m"]) if row else 0

    def get_events_since(self, since_seq: int, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM events WHERE seq > ? ORDER BY seq ASC LIMIT ?",
                (since_seq, limit),
            ).fetchall()
        return [
            {
                "seq": int(r["seq"]),
                "room_id": r["room_id"],
                "event_type": r["event_type"],
                "payload": json.loads(r["payload_json"] or "{}"),
                "created_at": r["created_at"],
            }
            for r in rows
        ]
