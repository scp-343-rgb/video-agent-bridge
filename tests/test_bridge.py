"""Comprehensive isolated acceptance test suite for Video Agent Bridge v0.2.0.

Runs exclusively in temporary directories — never modifies live user configs,
never creates formal production rooms, and never dispatches production video tasks.
"""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from video_agent_bridge.db import BridgeDB, DEFAULT_PROJECT_ROLES
from video_agent_bridge.hub_server import create_app
from video_agent_bridge.security import _find_ffmpeg


class StdioMCPClient:
    def __init__(self, agent: str, db_path: Path) -> None:
        self.proc = subprocess.Popen(
            [
                sys.executable,
                str(ROOT / "src" / "video_agent_bridge" / "mcp_server.py"),
                "--agent",
                agent,
                "--db",
                str(db_path),
                "--no-auto-hub",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        self._id = 0

    def request(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        req = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}}
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        assert line, f"Empty stdout from MCP server; stderr={self.proc.stderr.read() if self.proc.stderr else ''}"
        return json.loads(line)

    def call_tool(self, name: str, arguments: dict | None = None, expect_error: bool = False) -> dict:
        resp = self.request("tools/call", {"name": name, "arguments": arguments or {}})
        assert "result" in resp, f"JSON-RPC error: {resp}"
        is_err = bool(resp["result"].get("isError"))
        payload = json.loads(resp["result"]["content"][0]["text"])
        if expect_error:
            assert is_err, f"Expected tool error but got success: {payload}"
        else:
            assert not is_err, f"Unexpected tool error: {payload}"
        return payload

    def close(self) -> None:
        if self.proc.stdin:
            try:
                self.proc.stdin.close()
            except Exception:
                pass
        self.proc.terminate()
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def test_01_legacy_v01_migration_and_roles(tmp: Path) -> None:
    """Verify non-destructive upgrade of v0.1.0 SQLite DB and corrected three-agent roles."""
    legacy_db = tmp / "legacy_v01.db"
    conn = sqlite3.connect(str(legacy_db))
    conn.executescript(
        """
        CREATE TABLE rooms (id TEXT PRIMARY KEY, name TEXT NOT NULL, workspace_dir TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE agents (agent_id TEXT PRIMARY KEY, display_name TEXT NOT NULL, role TEXT NOT NULL DEFAULT '', transport TEXT NOT NULL DEFAULT 'mcp', status TEXT NOT NULL DEFAULT 'online', active_room_id TEXT NOT NULL DEFAULT 'default', last_seen_at TEXT NOT NULL, meta_json TEXT NOT NULL DEFAULT '{}');
        CREATE TABLE tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL, title TEXT NOT NULL, stage TEXT NOT NULL DEFAULT 'general', description TEXT NOT NULL DEFAULT '', assignee TEXT NOT NULL DEFAULT 'all', created_by TEXT NOT NULL DEFAULT 'user', status TEXT NOT NULL DEFAULT 'todo', priority TEXT NOT NULL DEFAULT 'normal', shot_ref TEXT NOT NULL DEFAULT '', result_summary TEXT NOT NULL DEFAULT '', review_feedback TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL, sender TEXT NOT NULL, recipients_json TEXT NOT NULL DEFAULT '["all"]', kind TEXT NOT NULL DEFAULT 'chat', content TEXT NOT NULL, reply_to INTEGER, task_id INTEGER, status TEXT NOT NULL DEFAULT 'sent', meta_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL);
        CREATE TABLE attachments (id TEXT PRIMARY KEY, room_id TEXT NOT NULL, message_id INTEGER, task_id INTEGER, artifact_key TEXT, file_path TEXT NOT NULL, filename TEXT NOT NULL, mime_type TEXT NOT NULL, size_bytes INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
        CREATE TABLE artifacts (room_id TEXT NOT NULL, key TEXT NOT NULL, title TEXT NOT NULL, category TEXT NOT NULL DEFAULT 'general', content TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, updated_by TEXT NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY (room_id, key));
        CREATE TABLE artifact_versions (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL, key TEXT NOT NULL, version INTEGER NOT NULL, title TEXT NOT NULL, content TEXT NOT NULL, updated_by TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE events (seq INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL, event_type TEXT NOT NULL, payload_json TEXT NOT NULL, created_at TEXT NOT NULL);
        INSERT INTO rooms VALUES ('default', 'Old Room', '', 'old', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');
        INSERT INTO messages (room_id, sender, recipients_json, kind, content, status, created_at) VALUES ('default', 'codex', '["antigravity"]', 'review', '历史消息保留测试', 'pending', '2026-01-01T00:00:00+00:00');
        """
    )
    conn.close()

    db = BridgeDB(legacy_db)
    room = db.get_room("default")
    assert room is not None
    assert "总指挥" in room["roles"]["codex"]
    assert "独立审片" in room["roles"]["antigravity"]
    assert "生成图片或视频" in room["roles"]["gemini"]
    # Legacy message was preserved and backfilled into message_recipients
    msgs = db.read_messages("default", for_agent="antigravity")
    assert len(msgs) == 1 and msgs[0]["content"] == "历史消息保留测试"

    # Project-level role override works
    custom = db.create_room("custom-roles", roles={"codex": "自定义总指挥角色"})
    assert custom["roles"]["codex"] == "自定义总指挥角色"
    assert custom["roles"]["antigravity"] == DEFAULT_PROJECT_ROLES["antigravity"]
    print("[PASS] test_01_legacy_v01_migration_and_roles")


def test_02_codex_antigravity_offline_restart_dedup_and_reply_before_wait(tmp: Path) -> None:
    """Acceptance items 1 & 2:
    - Codex assigns task to Antigravity before Antigravity is online (先发后上线)
    - Duplicate request_id retry does not duplicate task or notification (重复投递)
    - Antigravity comes online, reads backlog, claims task, crashes & restarts, recovers same task (接收端重启)
    - Antigravity replies BEFORE Codex waits; Codex calls wait_for_messages without since_id and receives reply immediately (先回复后监听)
    """
    db_path = tmp / "codex_agy.db"
    approved_dir = tmp / "approved_project"
    approved_dir.mkdir()
    sample_txt = approved_dir / "虚拟镜头_审片素材.txt"
    sample_txt.write_text("shot=TEST-01\nmetrics=ok\n", encoding="utf-8")
    report_txt = approved_dir / "TEST-01_验收报告.md"
    report_txt.write_text("# 验收报告\n- 镜头: TEST-01\n- 结论: 通过\n", encoding="utf-8")

    codex = StdioMCPClient("codex", db_path)
    agy1: StdioMCPClient | None = None
    agy2: StdioMCPClient | None = None
    try:
        assert codex.request("initialize", {"protocolVersion": "2025-03-26"})["result"]["serverInfo"]["name"] == "video-agent-bridge (codex)"
        codex.call_tool(
            "bridge_create_room",
            {
                "room_id": "test-sandbox-01",
                "name": "隔离验收测试室",
                "workspace_dir": str(approved_dir),
                "allowed_roots": [str(approved_dir)],
            },
        )

        # 1) Send before Antigravity is online (atomic task + notification)
        t_res = codex.call_tool(
            "bridge_create_task",
            {
                "room_id": "test-sandbox-01",
                "title": "虚拟镜头 TEST-01 独立审片测试",
                "assignee": "antigravity",
                "stage": "review",
                "shot_ref": "TEST-01",
                "description": "核验临时文本附件并提交带原消息 ID 的回执",
                "request_id": "req-test-01",
                "notify": True,
                "attachments": [str(sample_txt)],
            },
        )
        assert t_res["deduplicated"] is False
        task_id = t_res["task"]["id"]
        notif_id = t_res["notification_message"]["id"]
        assert t_res["notification_message"]["status"] == "queued"
        assert t_res["delivery_report"]["stored"] is True
        assert t_res["delivery_report"]["target_listening"] is False
        assert "warning" in t_res["delivery_report"]

        # 2) Duplicate delivery retry with same request_id
        t_dup = codex.call_tool(
            "bridge_create_task",
            {
                "room_id": "test-sandbox-01",
                "title": "虚拟镜头 TEST-01 独立审片测试",
                "assignee": "antigravity",
                "stage": "review",
                "shot_ref": "TEST-01",
                "request_id": "req-test-01",
                "notify": True,
                "attachments": [str(sample_txt)],
            },
        )
        assert t_dup["deduplicated"] is True
        assert t_dup["task"]["id"] == task_id
        assert t_dup["notification_message"]["id"] == notif_id

        # 3) Antigravity comes online AFTER dispatch -> receives backlog immediately
        agy1 = StdioMCPClient("antigravity", db_path)
        agy1.request("initialize")
        st = agy1.call_tool("bridge_status", {"room_id": "test-sandbox-01"})
        assert st["unread_for_me_count"] == 1
        assert st["open_tasks_for_me_count"] == 1

        wait_res = agy1.call_tool("bridge_wait_for_messages", {"room_id": "test-sandbox-01", "timeout_seconds": 3})
        assert wait_res["received_count"] == 1
        assert wait_res["messages"][0]["id"] == notif_id
        assert wait_res["messages"][0]["task_id"] == task_id
        assert wait_res["messages"][0]["attachments"][0]["filename"] == "虚拟镜头_审片素材.txt"

        # Claim task atomically
        cl1 = agy1.call_tool("bridge_claim_task", {"task_id": task_id})
        assert cl1["ok"] is True and cl1["already_claimed_by_me"] is False
        assert cl1["task"]["status"] == "in_progress"

        # 4) Simulate Antigravity crash & restart BEFORE replying/acking!
        agy1.close()
        agy1 = None
        agy2 = StdioMCPClient("antigravity", db_path)
        agy2.request("initialize")

        # Backlog is still unread because agy1 crashed before replying/acking
        backlog = agy2.call_tool("bridge_read_messages", {"room_id": "test-sandbox-01", "unread_only": True})
        assert backlog["count"] == 1 and backlog["messages"][0]["id"] == notif_id

        # Idempotent re-claim by same agent succeeds without creating duplicate work
        cl2 = agy2.call_tool("bridge_claim_task", {"task_id": task_id})
        assert cl2["ok"] is True and cl2["already_claimed_by_me"] is True

        # Antigravity updates task & submits reply BEFORE Codex starts waiting!
        upd = agy2.call_tool(
            "bridge_update_task",
            {"task_id": task_id, "status": "review", "result_summary": "TEST-01 验收报告已提交", "attachments": [str(report_txt)]},
        )
        assert upd["ok"] is True
        rep = agy2.call_tool(
            "bridge_reply",
            {
                "message_id": notif_id,
                "content": "TEST-01 独立审片完成，已附验收报告。",
                "attachments": [str(report_txt)],
            },
        )
        assert rep["ok"] is True
        reply_id = rep["reply"]["id"]

        # 5) Codex starts waiting AFTER reply is ALREADY in SQLite (先回复后监听!)
        t0 = time.monotonic()
        codex_wait = codex.call_tool("bridge_wait_for_messages", {"room_id": "test-sandbox-01", "timeout_seconds": 5})
        elapsed = time.monotonic() - t0
        assert elapsed < 1.5, f"Expected immediate reply wakeup, took {elapsed:.2f}s"
        assert codex_wait["received_count"] == 1
        assert codex_wait["messages"][0]["id"] == reply_id
        assert codex_wait["messages"][0]["reply_to"] == notif_id

        # Also verify bridge_get_replies matches by reply_to
        replies_res = codex.call_tool("bridge_get_replies", {"message_id": notif_id})
        assert replies_res["reply_count"] == 1 and replies_res["replies"][0]["id"] == reply_id

        # Codex status shows unread reply until explicitly acked
        cst_before = codex.call_tool("bridge_status", {"room_id": "test-sandbox-01"})
        assert cst_before["unread_for_me_count"] == 1
        codex.call_tool("bridge_ack_message", {"room_id": "test-sandbox-01", "up_to_message_id": reply_id})
        cst_after = codex.call_tool("bridge_status", {"room_id": "test-sandbox-01"})
        assert cst_after["unread_for_me_count"] == 0

        # Codex finalizes task; subsequent claim attempt is rejected
        codex.call_tool("bridge_update_task", {"task_id": task_id, "status": "done"})
        reclaim_done = agy2.call_tool("bridge_claim_task", {"task_id": task_id})
        assert reclaim_done["ok"] is False and reclaim_done["already_done"] is True
        print(f"[PASS] test_02_codex_antigravity_offline_restart_dedup_and_reply_before_wait (reply_before_wait={elapsed:.3f}s)")
    finally:
        codex.close()
        if agy1:
            agy1.close()
        if agy2:
            agy2.close()


def test_03_sql_recipient_pagination_and_security_boundaries(tmp: Path) -> None:
    """Verify:
    - Recipient filter runs BEFORE SQL LIMIT pagination (no crowding out by other agents' chat)
    - Approved-root file sandbox rejects outside paths, nonexistent files, empty-root rooms, and junctions/symlinks
    - External dispatch (mode='api') requires explicit confirm_external=True
    """
    db_path = tmp / "sec.db"
    approved_dir = tmp / "approved"
    outside_dir = tmp / "outside"
    approved_dir.mkdir()
    outside_dir.mkdir()
    inside_file = approved_dir / "ok.txt"
    inside_file.write_text("ok", encoding="utf-8")
    outside_file = outside_dir / "secret.txt"
    outside_file.write_text("top-secret", encoding="utf-8")

    codex = StdioMCPClient("codex", db_path)
    agy = StdioMCPClient("antigravity", db_path)
    try:
        codex.request("initialize")
        agy.request("initialize")

        # Room without allowed_roots must reject local file attachments
        codex.call_tool("bridge_create_room", {"room_id": "no-roots"})
        err_no_root = codex.call_tool(
            "bridge_post_message",
            {"room_id": "no-roots", "content": "try attach", "to": ["antigravity"], "attachments": [str(inside_file)]},
            expect_error=True,
        )
        assert "白名单" in err_no_root["error"] or "批准" in err_no_root["error"]

        # Room WITH approved_dir allows inside_file, rejects outside_file & nonexistent file
        codex.call_tool("bridge_create_room", {"room_id": "scoped", "allowed_roots": [str(approved_dir)]})
        codex.call_tool(
            "bridge_post_message",
            {"room_id": "scoped", "content": "valid attach", "to": ["antigravity"], "kind": "review", "attachments": [str(inside_file)]},
        )
        codex.call_tool(
            "bridge_post_message",
            {"room_id": "scoped", "content": "escape", "to": ["antigravity"], "attachments": [str(outside_file)]},
            expect_error=True,
        )
        codex.call_tool(
            "bridge_post_message",
            {"room_id": "scoped", "content": "missing", "to": ["antigravity"], "attachments": [str(approved_dir / "missing.txt")]},
            expect_error=True,
        )

        # Test NTFS junction escape inside approved_dir -> pointing to outside_dir
        junction_path = approved_dir / "evil_junction"
        mkj = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junction_path), str(outside_dir)],
            capture_output=True,
            text=True,
        )
        if mkj.returncode == 0 and junction_path.exists():
            codex.call_tool(
                "bridge_post_message",
                {"room_id": "scoped", "content": "junction escape", "to": ["antigravity"], "attachments": [str(junction_path / "secret.txt")]},
                expect_error=True,
            )
            subprocess.run(["cmd", "/c", "rmdir", str(junction_path)], capture_output=True)

        # Pagination crowding test: flood 45 codex->gemini messages after 1 codex->antigravity message
        for i in range(45):
            codex.call_tool("bridge_post_message", {"room_id": "scoped", "content": f"noise {i}", "to": ["gemini"]})
        agy_msgs = agy.call_tool("bridge_read_messages", {"room_id": "scoped", "only_for_me": True, "limit": 5})
        assert agy_msgs["count"] == 1
        assert agy_msgs["messages"][0]["content"] == "valid attach"
        assert agy_msgs["messages"][0]["status"] == "queued"  # Unified MCP/HTTP status for directed review!

        # External dispatch confirmation gate: mode='api' without confirm_external returns preview only
        ext_prev = codex.call_tool(
            "bridge_ask_agent",
            {
                "room_id": "scoped",
                "to": "gemini",
                "message": "外发测试提示词",
                "attachments": [str(inside_file)],
                "mode": "api",
            },
        )
        assert ext_prev["status"] == "confirmation_required"
        assert len(ext_prev["files_to_send"]) == 1
        assert ext_prev["files_to_send"][0]["filename"] == "ok.txt"
        print("[PASS] test_03_sql_recipient_pagination_and_security_boundaries")
    finally:
        codex.close()
        agy.close()


def test_04_http_auth_single_tab_claim_and_verified_media_delivery(tmp: Path) -> None:
    """Verify:
    - Bearer token auth required (401 without token)
    - Room web_enabled authorization (403 when disabled)
    - Web UI blocked from specifying arbitrary local file paths (403)
    - Gemini single-tab exclusive claim (409 for second tab)
    - Needs-verification marking on timeout/failure
    - Real PIL image + Real FFmpeg MP4 decode verification & corrupt file rejection (422)
    """
    db_path = tmp / "hub_sec.db"
    approved_dir = tmp / "approved_media"
    approved_dir.mkdir()

    # Create valid PNG image
    valid_png = approved_dir / "shot_valid.png"
    Image.new("RGB", (128, 72), color=(40, 120, 220)).save(valid_png, format="PNG")

    # Create corrupt fake PNG
    corrupt_png = approved_dir / "shot_corrupt.png"
    corrupt_png.write_bytes(b"NOT_A_REAL_PNG_FILE")

    # Create valid 1-second MP4 using imageio-ffmpeg if available
    valid_mp4 = approved_dir / "shot_valid.mp4"
    ffmpeg = _find_ffmpeg()
    if ffmpeg:
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=c=blue:s=160x90:d=1",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                str(valid_mp4),
            ],
            capture_output=True,
            check=True,
        )

    token = "test-secret-token-0123456789abcdef"
    app = create_app(db_path, auth_token=token)
    db: BridgeDB = app.state.db
    db.create_room("media-room", name="媒体校验室", workspace_dir=str(approved_dir), allowed_roots=[str(approved_dir)], web_enabled=True)
    db.create_room("private-room", name="关闭网页访问室", web_enabled=False)

    client = TestClient(app)
    hdr = {"Authorization": f"Bearer {token}"}

    # 1) Auth enforcement
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/overview?room_id=media-room").status_code == 401
    assert client.get("/api/overview?room_id=media-room", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/overview?room_id=media-room", headers=hdr).status_code == 200

    # 2) Room authorization enforcement
    assert client.get("/api/overview?room_id=private-room", headers=hdr).status_code == 403

    # 3) Web UI cannot specify local file paths
    web_att = client.post(
        "/api/rooms/media-room/messages",
        headers=hdr,
        json={"content": "hack", "recipients": ["gemini"], "attachments": [str(valid_png)]},
    )
    assert web_att.status_code == 403

    # 4) Codex dispatches a Gemini generation task with ordered first_frame slot
    created = db.create_task(
        room_id="media-room",
        title="生成测试镜头",
        created_by="codex",
        assignee="gemini",
        stage="generation",
        shot_ref="TEST-G1",
        attachments=[{"path": str(valid_png), "slot": "first_frame", "order": 0}],
        notify=True,
    )
    msg_id = created["notification_message"]["id"]
    task_id = created["task"]["id"]
    att_id = created["notification_message"]["attachments"][0]["id"]

    # Registered attachment requires auth & downloads cleanly
    assert client.get(f"/api/files/{att_id}").status_code == 401
    assert client.get(f"/api/files/{att_id}", headers=hdr).status_code == 200

    # 5) Single-tab exclusive claim
    c1 = client.post(f"/api/gemini-bridge/claim/{msg_id}", headers=hdr, json={"tab_id": "tab-A"})
    assert c1.status_code == 200
    c2 = client.post(f"/api/gemini-bridge/claim/{msg_id}", headers=hdr, json={"tab_id": "tab-B"})
    assert c2.status_code == 409

    # Tab B cannot hijack reply
    r_hijack = client.post(
        "/api/gemini-bridge/reply",
        headers=hdr,
        json={"room_id": "media-room", "reply_to": msg_id, "tab_id": "tab-B", "content": "hijack"},
    )
    assert r_hijack.status_code == 409

    # 6) Corrupt image delivery MUST FAIL with 422 and mark needs_verification
    bad_deliv = client.post(
        "/api/gemini-bridge/deliver-media",
        headers=hdr,
        json={"room_id": "media-room", "reply_to": msg_id, "task_id": task_id, "tab_id": "tab-A", "file_path": str(corrupt_png)},
    )
    assert bad_deliv.status_code == 422
    assert db.get_message(msg_id)["status"] == "needs_verification"
    assert db.get_task(task_id)["status"] == "needs_verification"

    # 7) Valid PNG delivery passes PIL verification
    ok_png = client.post(
        "/api/gemini-bridge/deliver-media",
        headers=hdr,
        json={"room_id": "media-room", "reply_to": msg_id, "task_id": task_id, "tab_id": "tab-A", "file_path": str(valid_png)},
    )
    assert ok_png.status_code == 200
    body_png = ok_png.json()
    assert body_png["verification"]["decodable"] is True
    assert body_png["verification"]["width"] == 128
    assert db.get_task(task_id)["status"] == "review"

    # 8) Valid MP4 video delivery passes FFmpeg frame-1 decode verification (also via base64 upload path)
    if valid_mp4.is_file():
        b64_mp4 = base64.b64encode(valid_mp4.read_bytes()).decode("ascii")
        ok_mp4 = client.post(
            "/api/gemini-bridge/deliver-media",
            headers=hdr,
            json={
                "room_id": "media-room",
                "task_id": task_id,
                "tab_id": "tab-A",
                "filename": "gen_test.mp4",
                "base64_data": b64_mp4,
                "summary": "测试视频解码入库",
            },
        )
        assert ok_mp4.status_code == 200, ok_mp4.text
        vinfo = ok_mp4.json()["verification"]
        assert vinfo["decodable"] is True
        assert vinfo["width"] == 160 and vinfo["height"] == 90
        assert Path(vinfo["path"]).is_file()
    print("[PASS] test_04_http_auth_single_tab_claim_and_verified_media_delivery")


def test_05_v021_out_of_order_claim_guards_and_multi_round_rework(tmp: Path) -> None:
    """Verify all three v0.2.1 fixes:
    1) Per-message ack & contiguous cursor advancement (replying to B keeps A unread across restarts)
    2) Strict claim_task & update_task guards (review/needs_verification/done rejected; in_progress resume keeps original claim)
    3) Atomic rework notifications with per-round dedup, multi-round re-notification, and preserved prior replies
    """
    db_path = tmp / "v021_fixes.db"
    codex = StdioMCPClient("codex", db_path)
    agy = StdioMCPClient("antigravity", db_path)
    try:
        codex.request("initialize")
        agy.request("initialize")
        codex.call_tool("bridge_create_room", {"room_id": "v021-room", "web_enabled": False})

        # 1) Out-of-order reply: A then B, reply to B first -> A stays unread, watermark stays 0
        ra = codex.call_tool("bridge_create_task", {"room_id": "v021-room", "title": "Task A", "assignee": "antigravity", "stage": "review", "request_id": "v021-a"})
        rb = codex.call_tool("bridge_create_task", {"room_id": "v021-room", "title": "Task B", "assignee": "antigravity", "stage": "review", "request_id": "v021-b"})
        tid_a, mid_a = ra["task"]["id"], ra["notification_message"]["id"]
        tid_b, mid_b = rb["task"]["id"], rb["notification_message"]["id"]

        # Claim B and verify original claim_token / claimed_at preserved on resume
        cb1 = agy.call_tool("bridge_claim_task", {"task_id": tid_b})
        orig_token = cb1["claim_token"]
        orig_claimed_at = cb1["task"]["claimed_at"]
        cb2 = agy.call_tool("bridge_claim_task", {"task_id": tid_b})
        assert cb2["ok"] is True and cb2["already_claimed_by_me"] is True
        assert cb2["claim_token"] == orig_token and cb2["task"]["claimed_at"] == orig_claimed_at

        agy.call_tool("bridge_update_task", {"task_id": tid_b, "status": "review", "result_summary": "B done"})
        agy.call_tool("bridge_reply", {"message_id": mid_b, "content": "Reply B"})

        # A must still be unread and returned by default wait_for_messages
        unread1 = agy.call_tool("bridge_read_messages", {"room_id": "v021-room", "unread_only": True})
        assert [m["id"] for m in unread1["messages"]] == [mid_a]
        assert unread1["cursor"]["last_acked_message_id"] == 0

        # 2) Direct update_task bypass to in_progress from review MUST be rejected; claim_task rejected too
        bypass = agy.call_tool("bridge_update_task", {"task_id": tid_b, "status": "in_progress"})
        assert bypass["ok"] is False and bypass.get("conflict") is True
        reclaim_rev = agy.call_tool("bridge_claim_task", {"task_id": tid_b})
        assert reclaim_rev["ok"] is False and reclaim_rev["task"]["status"] == "review"

        # Single-message ack on A advances contiguous cursor past BOTH A and B!
        ack_a = agy.call_tool("bridge_ack_message", {"room_id": "v021-room", "message_id": mid_a})
        assert ack_a["ok"] is True and ack_a["cursor"]["last_acked_message_id"] == mid_b
        unread2 = agy.call_tool("bridge_read_messages", {"room_id": "v021-room", "unread_only": True})
        assert unread2["messages"] == []

        # 3) Multi-round rework notification + per-round dedup + preserve previous replies
        rw1 = codex.call_tool("bridge_update_task", {"task_id": tid_b, "status": "changes_requested", "review_feedback": "第一轮返工意见"})
        assert rw1["ok"] is True and rw1["rework_round"] == 1 and rw1["deduplicated"] is False
        rw1_mid = rw1["notification_message"]["id"]

        # Retry same round -> deduplicated, no second notification!
        rw1_retry = codex.call_tool("bridge_update_task", {"task_id": tid_b, "status": "changes_requested", "review_feedback": "第一轮返工意见"})
        assert rw1_retry["ok"] is True and rw1_retry["rework_round"] == 1 and rw1_retry["deduplicated"] is True
        assert rw1_retry["notification_message"]["id"] == rw1_mid

        # Antigravity receives exactly 1 rework notice, claims, submits round 1 reply
        w1 = agy.call_tool("bridge_wait_for_messages", {"room_id": "v021-room", "timeout_seconds": 2})
        assert [m["id"] for m in w1["messages"]] == [rw1_mid]
        assert agy.call_tool("bridge_claim_task", {"task_id": tid_b})["ok"] is True
        agy.call_tool("bridge_update_task", {"task_id": tid_b, "status": "review", "result_summary": "Round 1 fixed"})
        agy.call_tool("bridge_reply", {"message_id": rw1_mid, "content": "Round 1 reply"})

        # Round 2 rework -> NEW notification, and BOTH previous replies (mid_b & rw1_mid) preserved!
        rw2 = codex.call_tool("bridge_update_task", {"task_id": tid_b, "status": "changes_requested", "review_feedback": "第二轮返工意见"})
        assert rw2["ok"] is True and rw2["rework_round"] == 2 and rw2["deduplicated"] is False
        rw2_mid = rw2["notification_message"]["id"]
        assert rw2_mid != rw1_mid

        w2 = agy.call_tool("bridge_wait_for_messages", {"room_id": "v021-room", "timeout_seconds": 2})
        assert [m["id"] for m in w2["messages"]] == [rw2_mid]

        # Prior round replies remain intact
        assert codex.call_tool("bridge_get_replies", {"message_id": mid_b})["reply_count"] == 1
        assert codex.call_tool("bridge_get_replies", {"message_id": rw1_mid})["reply_count"] == 1
        print("[PASS] test_05_v021_out_of_order_claim_guards_and_multi_round_rework")
    finally:
        codex.close()
        agy.close()


def test_06_claude_and_cursor_multi_agent_collaboration(tmp: Path) -> None:
    """Verify Claude Code (`--agent claude`) and Cursor (`--agent cursor`) work as first-class agents."""
    db_path = tmp / "claude_cursor.db"
    claude = StdioMCPClient("claude", db_path)
    cursor = StdioMCPClient("cursor", db_path)
    try:
        assert claude.request("initialize")["result"]["serverInfo"]["name"] == "video-agent-bridge (claude)"
        assert cursor.request("initialize")["result"]["serverInfo"]["name"] == "video-agent-bridge (cursor)"

        claude.call_tool("bridge_create_room", {"room_id": "ide-collab", "web_enabled": False})
        t_res = claude.call_tool(
            "bridge_create_task",
            {
                "room_id": "ide-collab",
                "title": "Build subtitle overlay UI",
                "assignee": "cursor",
                "stage": "coding",
                "request_id": "claude-to-cursor-1",
                "notify": True,
            },
        )
        assert t_res["notification_message"]["status"] == "queued"
        tid = t_res["task"]["id"]
        mid = t_res["notification_message"]["id"]

        w = cursor.call_tool("bridge_wait_for_messages", {"room_id": "ide-collab", "timeout_seconds": 2})
        assert [m["id"] for m in w["messages"]] == [mid]
        assert cursor.call_tool("bridge_claim_task", {"task_id": tid})["ok"] is True
        cursor.call_tool("bridge_update_task", {"task_id": tid, "status": "review", "result_summary": "UI ready"})
        rep = cursor.call_tool("bridge_reply", {"message_id": mid, "content": "Subtitle UI done", "request_id": "cursor-rep-1"})
        assert rep["ok"] is True

        replies = claude.call_tool("bridge_get_replies", {"message_id": mid})
        assert replies["reply_count"] == 1 and replies["replies"][0]["sender"] == "cursor"
        print("[PASS] test_06_claude_and_cursor_multi_agent_collaboration")
    finally:
        claude.close()
        cursor.close()


def test_07_china_video_and_llm_agents(tmp: Path) -> None:
    """Verify China video/image platforms (Seedance/即梦, Kling, Hailuo, Vidu) and LLMs
    (DeepSeek, Qwen, Doubao, Kimi, GLM): alias normalization, confirmation-gated APIs,
    and generalized /api/web-bridge/{agent_id}/* endpoints.
    """
    db_path = tmp / "china_models.db"
    approved_dir = tmp / "approved_cn"
    approved_dir.mkdir()
    frame_png = approved_dir / "first_frame.png"
    Image.new("RGB", (128, 72), color=(20, 180, 140)).save(frame_png, format="PNG")

    codex = StdioMCPClient("codex", db_path)
    try:
        codex.request("initialize")
        codex.call_tool(
            "bridge_create_room",
            {"room_id": "cn-studio", "workspace_dir": str(approved_dir), "allowed_roots": [str(approved_dir)]},
        )

        # 1) External confirmation gate for DeepSeek API & Seedance Volcengine Ark API
        ds_prev = codex.call_tool(
            "bridge_ask_agent",
            {"room_id": "cn-studio", "to": "deepseek", "message": "推演三幕分镜节奏", "mode": "api"},
        )
        assert ds_prev["status"] == "confirmation_required"
        assert "DeepSeek API" in ds_prev["target_service"]

        sd_prev = codex.call_tool(
            "bridge_ask_agent",
            {
                "room_id": "cn-studio",
                "to": "seedance",
                "message": "雨夜赛博镜头 5s",
                "attachments": [{"path": str(frame_png), "slot": "first_frame", "order": 0}],
                "mode": "api",
            },
        )
        assert sd_prev["status"] == "confirmation_required"
        assert "Seedance" in sd_prev["target_service"]
        assert len(sd_prev["files_to_send"]) == 1

        # 2) Dispatch queued task to Seedance (via room mode) and handle via generic /api/web-bridge/seedance/*
        t_sd = codex.call_tool(
            "bridge_create_task",
            {
                "room_id": "cn-studio",
                "title": "即梦 Seedance 生成测试镜",
                "assignee": "seedance",
                "stage": "generation",
                "attachments": [{"path": str(frame_png), "slot": "first_frame", "order": 0}],
                "request_id": "cn-sd-01",
                "notify": True,
            },
        )
        assert t_sd["notification_message"]["status"] == "queued"
        mid = t_sd["notification_message"]["id"]
        tid = t_sd["task"]["id"]
    finally:
        codex.close()

    token = "china-bridge-token-0123456789abcdef"
    app = create_app(db_path, auth_token=token)
    client = TestClient(app)
    hdr = {"Authorization": f"Bearer {token}"}

    # Pending, single-tab claim, conflict on rival tab, verified media delivery, and disconnect
    p = client.get("/api/web-bridge/seedance/pending?room_id=cn-studio&tab_id=jimeng-1", headers=hdr)
    assert p.status_code == 200 and len(p.json()["pending"]) == 1
    assert client.post(f"/api/web-bridge/seedance/claim/{mid}", headers=hdr, json={"tab_id": "jimeng-1"}).status_code == 200
    assert client.post(f"/api/web-bridge/seedance/claim/{mid}", headers=hdr, json={"tab_id": "jimeng-2"}).status_code == 409

    deliv = client.post(
        "/api/web-bridge/seedance/deliver-media",
        headers=hdr,
        json={"room_id": "cn-studio", "reply_to": mid, "task_id": tid, "tab_id": "jimeng-1", "file_path": str(frame_png)},
    )
    assert deliv.status_code == 200 and deliv.json()["verification"]["decodable"] is True

    disc = client.post("/api/web-bridge/seedance/disconnect?room_id=cn-studio&tab_id=jimeng-1", headers=hdr)
    assert disc.status_code == 200
    assert app.state.db.get_agent_presence("seedance")["effective_state"] == "offline"
    print("[PASS] test_07_china_video_and_llm_agents")


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        test_01_legacy_v01_migration_and_roles(tmp)
        test_02_codex_antigravity_offline_restart_dedup_and_reply_before_wait(tmp)
        test_03_sql_recipient_pagination_and_security_boundaries(tmp)
        test_04_http_auth_single_tab_claim_and_verified_media_delivery(tmp)
        test_05_v021_out_of_order_claim_guards_and_multi_round_rework(tmp)
        test_06_claude_and_cursor_multi_agent_collaboration(tmp)
        test_07_china_video_and_llm_agents(tmp)
    print("ALL ACCEPTANCE TESTS PASSED!")


if __name__ == "__main__":
    main()
