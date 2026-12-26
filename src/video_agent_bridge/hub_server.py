"""Hardened FastAPI + SSE local Control Hub & Gemini Web Bridge server (127.0.0.1:8765).

Security controls:
- Cryptographic Bearer token auth on all /api/* routes (stored in data/.hub_token or VIDEO_BRIDGE_TOKEN).
- Per-room web authorization (room.web_enabled + optional VIDEO_BRIDGE_ALLOWED_ROOMS allowlist).
- Tightened CORS (exact loopback origin + gemini.google.com / aistudio.google.com; no localhost:* wildcard).
- Browser clients cannot spoof codex/antigravity senders or specify arbitrary local file paths.
- Single-tab exclusive claim (HTTP 409 on conflict) and verified media delivery (PIL/FFmpeg decode gate).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import secrets
import sys
import uuid
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
import uvicorn

_SRC_ROOT = Path(__file__).resolve().parents[1]
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

from video_agent_bridge import __version__
from video_agent_bridge.db import BridgeDB, DEFAULT_PROJECT_ROOT, DIRECTED_AGENTS, normalize_agent_id, resolve_db_path
from video_agent_bridge.runners import DEFAULT_HUB_HOST, DEFAULT_HUB_PORT
from video_agent_bridge.security import (
    load_or_create_hub_token,
    normalize_approved_roots,
    sanitize_filename,
)


class CreateRoomReq(BaseModel):
    room_id: str
    name: str | None = None
    workspace_dir: str = ""
    allowed_roots: list[str] | None = None
    roles: dict[str, str] | None = None
    web_enabled: bool | None = None
    description: str = ""


class WebPostMessageReq(BaseModel):
    content: str
    recipients: list[str] = Field(default_factory=lambda: ["all"])
    kind: str = "chat"
    reply_to: int | None = None
    task_id: int | None = None
    request_id: str | None = None
    attachments: list[Any] = Field(default_factory=list)


class WebSetArtifactReq(BaseModel):
    title: str | None = None
    category: str = "general"
    content: str


class WebCreateTaskReq(BaseModel):
    title: str
    assignee: str = "all"
    stage: str = "general"
    description: str = ""
    priority: str = "normal"
    shot_ref: str = ""
    request_id: str | None = None
    notify: bool = True
    attachments: list[Any] = Field(default_factory=list)


class WebUpdateTaskReq(BaseModel):
    status: str | None = None
    assignee: str | None = None
    result_summary: str | None = None
    review_feedback: str | None = None
    description: str | None = None
    request_id: str | None = None
    notify_on_rework: bool = True
    attachments: list[Any] | None = None


class GeminiClaimReq(BaseModel):
    tab_id: str


class GeminiNeedsVerificationReq(BaseModel):
    reason: str
    tab_id: str = ""
    detail: dict[str, Any] = Field(default_factory=dict)


class GeminiReplyReq(BaseModel):
    room_id: str = "default"
    content: str
    reply_to: int | None = None
    recipients: list[str] | None = None
    tab_id: str = ""
    source_url: str = ""
    request_id: str | None = None


class GeminiDeliverMediaReq(BaseModel):
    room_id: str = "default"
    reply_to: int | None = None
    task_id: int | None = None
    tab_id: str = ""
    summary: str = ""
    file_path: str | None = None
    filename: str | None = None
    base64_data: str | None = None


def create_app(
    db_path: str | Path | None = None,
    *,
    auth_token: str | None = None,
    port: int = DEFAULT_HUB_PORT,
    allowed_rooms: set[str] | None = None,
) -> FastAPI:
    resolved_db = resolve_db_path(db_path)
    db = BridgeDB(resolved_db)
    token = auth_token or load_or_create_hub_token(resolved_db)
    web_dir = DEFAULT_PROJECT_ROOT / "web"

    env_allowed_rooms = os.environ.get("VIDEO_BRIDGE_ALLOWED_ROOMS", "").strip()
    room_allowlist: set[str] | None = allowed_rooms
    if room_allowlist is None and env_allowed_rooms:
        room_allowlist = {r.strip() for r in env_allowed_rooms.split(",") if r.strip()}

    app = FastAPI(title="Video Agent Bridge Hub", version=__version__)
    app.state.db = db
    app.state.auth_token = token
    app.state.room_allowlist = room_allowlist

    cors_origins = [
        f"http://127.0.0.1:{port}",
        f"http://localhost:{port}",
        "https://gemini.google.com",
        "https://aistudio.google.com",
        "https://jimeng.jianying.com",
        "https://dreamina.capcut.com",
        "https://app.klingai.com",
        "https://klingai.com",
        "https://hailuoai.com",
        "https://hailuoai.video",
        "https://www.vidu.cn",
        "https://www.vidu.com",
        "https://chat.deepseek.com",
        "https://chat.qwen.ai",
        "https://kimi.moonshot.cn",
    ]
    ext_id = os.environ.get("VIDEO_BRIDGE_EXTENSION_ID", "").strip()
    if ext_id:
        cors_origins.append(f"chrome-extension://{ext_id}")

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Bridge-Token"],
    )

    if web_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(web_dir)), name="static")

    def require_auth(
        request: Request,
        authorization: str | None = Header(default=None),
        x_bridge_token: str | None = Header(default=None),
        token_q: str | None = Query(default=None, alias="token"),
    ) -> str:
        candidate = ""
        if authorization and authorization.lower().startswith("bearer "):
            candidate = authorization[7:].strip()
        elif x_bridge_token:
            candidate = x_bridge_token.strip()
        elif token_q and request.method == "GET":
            # Query token allowed ONLY for GET SSE & media preview tags
            candidate = token_q.strip()

        if not candidate or not secrets.compare_digest(candidate, token):
            raise HTTPException(status_code=401, detail="缺少或无效的本地 Hub 访问令牌（Authorization: Bearer <token>）")
        return candidate

    def ensure_room_authorized(room_id: str) -> dict[str, Any]:
        if room_allowlist is not None and room_id not in room_allowlist:
            raise HTTPException(status_code=403, detail=f"房间 `{room_id}` 不在网页端授权白名单内")
        room = db.get_room(room_id)
        if not room:
            if room_id == "default":
                room = db.ensure_room("default")
            else:
                raise HTTPException(status_code=404, detail=f"房间 `{room_id}` 不存在")
        if not room.get("web_enabled", True):
            raise HTTPException(status_code=403, detail=f"房间 `{room_id}` 已关闭网页端访问")
        return room

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        idx = web_dir / "index.html"
        if not idx.is_file():
            return HTMLResponse("<h1>Video Agent Bridge Hub</h1><p>Web UI not found.</p>")
        return HTMLResponse(idx.read_text(encoding="utf-8"))

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        # Minimal unauthenticated health check (does NOT leak rooms, messages, or paths)
        return {"ok": True, "version": __version__, "auth_required": True}

    @app.get("/api/overview", dependencies=[Depends(require_auth)])
    def overview(room_id: str = Query(default="default")) -> dict[str, Any]:
        room = ensure_room_authorized(room_id)
        rooms = [
            r
            for r in db.list_rooms()
            if r.get("web_enabled", True) and (room_allowlist is None or r["id"] in room_allowlist)
        ]
        return {
            "active_room": room,
            "rooms": rooms,
            "agents": db.list_agents(),
            "messages": db.read_messages(room_id=room["id"], limit=100),
            "artifacts": db.list_artifacts(room["id"]),
            "tasks": db.list_tasks(room["id"]),
            "latest_seq": db.get_latest_event_seq(),
        }

    # Rooms
    @app.get("/api/rooms", dependencies=[Depends(require_auth)])
    def list_rooms() -> dict[str, Any]:
        rooms = [
            r
            for r in db.list_rooms()
            if r.get("web_enabled", True) and (room_allowlist is None or r["id"] in room_allowlist)
        ]
        return {"rooms": rooms}

    @app.post("/api/rooms", dependencies=[Depends(require_auth)])
    def create_room(req: CreateRoomReq) -> dict[str, Any]:
        if room_allowlist is not None and req.room_id not in room_allowlist:
            raise HTTPException(status_code=403, detail="当前网页端无权创建白名单之外的房间")
        room = db.create_room(
            room_id=req.room_id,
            name=req.name,
            workspace_dir=req.workspace_dir,
            description=req.description,
            allowed_roots=req.allowed_roots,
            roles=req.roles,
            web_enabled=req.web_enabled,
        )
        return {"ok": True, "room": room}

    # Messages (Web UI is strictly 'user' and CANNOT specify raw local paths!)
    @app.get("/api/rooms/{room_id}/messages", dependencies=[Depends(require_auth)])
    def get_messages(
        room_id: str,
        since_id: int | None = None,
        limit: int = 80,
        for_agent: str | None = None,
        reply_to: int | None = None,
    ) -> dict[str, Any]:
        ensure_room_authorized(room_id)
        return {
            "room_id": room_id,
            "messages": db.read_messages(
                room_id=room_id,
                since_id=since_id,
                limit=limit,
                for_agent=for_agent,
                reply_to=reply_to,
            ),
        }

    @app.post("/api/rooms/{room_id}/messages", dependencies=[Depends(require_auth)])
    def post_message(room_id: str, req: WebPostMessageReq) -> dict[str, Any]:
        ensure_room_authorized(room_id)
        if req.attachments:
            raise HTTPException(
                status_code=403,
                detail="安全限制：网页端禁止自行指定任意本地文件路径，请由已授权的本机智能体在批准目录内注册附件。",
            )
        recips = [normalize_agent_id(r) for r in req.recipients]
        msg = db.post_message(
            room_id=room_id,
            sender="user",
            content=req.content,
            recipients=recips,
            kind=req.kind,
            reply_to=req.reply_to,
            task_id=req.task_id,
            status="auto",
            request_id=req.request_id,
        )
        return {"ok": True, "message": msg}

    # Artifacts
    @app.get("/api/rooms/{room_id}/artifacts", dependencies=[Depends(require_auth)])
    def list_artifacts(room_id: str) -> dict[str, Any]:
        ensure_room_authorized(room_id)
        return {"room_id": room_id, "artifacts": db.list_artifacts(room_id)}

    @app.get("/api/rooms/{room_id}/artifacts/{key}", dependencies=[Depends(require_auth)])
    def get_artifact(room_id: str, key: str) -> dict[str, Any]:
        ensure_room_authorized(room_id)
        art = db.get_artifact(room_id, key)
        if not art:
            raise HTTPException(status_code=404, detail="Artifact not found")
        return {"artifact": art}

    @app.put("/api/rooms/{room_id}/artifacts/{key}", dependencies=[Depends(require_auth)])
    def put_artifact(room_id: str, key: str, req: WebSetArtifactReq) -> dict[str, Any]:
        ensure_room_authorized(room_id)
        art = db.set_artifact(
            room_id=room_id,
            key=key,
            content=req.content,
            updated_by="user",
            title=req.title,
            category=req.category,
        )
        return {"ok": True, "artifact": art}

    # Tasks
    @app.get("/api/rooms/{room_id}/tasks", dependencies=[Depends(require_auth)])
    def list_tasks(
        room_id: str,
        assignee: str | None = None,
        stage: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        ensure_room_authorized(room_id)
        return {"room_id": room_id, "tasks": db.list_tasks(room_id=room_id, assignee=assignee, stage=stage, status=status)}

    @app.post("/api/rooms/{room_id}/tasks", dependencies=[Depends(require_auth)])
    def create_task(room_id: str, req: WebCreateTaskReq) -> dict[str, Any]:
        ensure_room_authorized(room_id)
        if req.attachments:
            raise HTTPException(
                status_code=403,
                detail="安全限制：网页端禁止自行指定任意本地文件路径。",
            )
        res = db.create_task(
            room_id=room_id,
            title=req.title,
            created_by="user",
            assignee=req.assignee,
            stage=req.stage,
            description=req.description,
            priority=req.priority,
            shot_ref=req.shot_ref,
            request_id=req.request_id,
            notify=req.notify,
        )
        return {"ok": True, **res}

    @app.patch("/api/tasks/{task_id}", dependencies=[Depends(require_auth)])
    def patch_task(task_id: int, req: WebUpdateTaskReq) -> dict[str, Any]:
        existing = db.get_task(task_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Task not found")
        ensure_room_authorized(existing["room_id"])
        if req.attachments:
            raise HTTPException(status_code=403, detail="安全限制：网页端禁止自行指定任意本地文件路径。")
        res = db.update_task(
            task_id,
            actor="user",
            status=req.status,
            assignee=req.assignee,
            result_summary=req.result_summary,
            review_feedback=req.review_feedback,
            description=req.description,
            request_id=req.request_id,
            notify_on_rework=req.notify_on_rework,
        )
        if not res.get("ok"):
            if res.get("not_found"):
                code = 404
            elif res.get("conflict"):
                code = 409
            elif res.get("forbidden"):
                code = 403
            else:
                code = 400
            raise HTTPException(status_code=code, detail=res.get("error", "Update failed"))
        return res

    # Multi-Platform Web Companion Bridge Endpoints (Gemini, Seedance/即梦, Kling, Hailuo, Vidu, DeepSeek, Qwen, Kimi, etc.)
    WEB_BRIDGE_AGENTS = {"gemini", "seedance", "kling", "hailuo", "vidu", "deepseek", "qwen", "doubao", "kimi", "glm"}

    def _validate_web_agent(agent_id: str) -> str:
        norm = normalize_agent_id(agent_id)
        if norm not in WEB_BRIDGE_AGENTS:
            raise HTTPException(status_code=403, detail=f"不支持通过网页伴侣桥接代理身份 `{agent_id}`")
        return norm

    def _web_bridge_pending(agent_id: str, room_id: str, source_url: str, tab_id: str) -> dict[str, Any]:
        aid = _validate_web_agent(agent_id)
        ensure_room_authorized(room_id)
        db.heartbeat_agent(
            aid,
            transport="chrome-extension",
            status="watching",
            listener_state="listening",
            listener_room_id=room_id,
            active_room_id=room_id,
            meta={"source_url": source_url, "tab_id": tab_id},
        )
        pending = db.get_pending_for_agent(aid, room_id=room_id)
        rooms = [
            r
            for r in db.list_rooms()
            if r.get("web_enabled", True) and (room_allowlist is None or r["id"] in room_allowlist)
        ]
        return {"ok": True, "agent_id": aid, "pending": pending, "rooms": rooms}

    def _web_bridge_disconnect(agent_id: str, room_id: str, tab_id: str) -> dict[str, Any]:
        aid = _validate_web_agent(agent_id)
        ensure_room_authorized(room_id)
        agent = db.heartbeat_agent(
            aid,
            transport="chrome-extension",
            status="offline",
            listener_state="offline",
            listener_room_id="",
            active_room_id=room_id,
            meta={"disconnected_by_user": True, "tab_id": tab_id},
        )
        return {"ok": True, "agent": agent}

    def _web_bridge_claim(agent_id: str, message_id: int, req: GeminiClaimReq) -> dict[str, Any]:
        aid = _validate_web_agent(agent_id)
        orig = db.get_message(message_id)
        if not orig:
            raise HTTPException(status_code=404, detail="Message not found")
        ensure_room_authorized(orig["room_id"])
        if aid not in orig["recipients"] and "all" not in orig["recipients"]:
            raise HTTPException(status_code=403, detail=f"该消息不是发给 {aid} 的，禁止领取")
        res = db.claim_message(message_id, claimer_id=aid, claim_token=req.tab_id)
        if not res.get("ok"):
            if res.get("conflict"):
                raise HTTPException(status_code=409, detail=res.get("error", "已被其他标签页领取"))
            raise HTTPException(status_code=404, detail=res.get("error", "Claim failed"))
        return res

    def _web_bridge_needs_verification(agent_id: str, message_id: int, req: GeminiNeedsVerificationReq) -> dict[str, Any]:
        aid = _validate_web_agent(agent_id)
        orig = db.get_message(message_id)
        if not orig:
            raise HTTPException(status_code=404, detail="Message not found")
        ensure_room_authorized(orig["room_id"])
        updated = db.mark_message_status(
            message_id,
            "needs_verification",
            meta_patch={"needs_verification_reason": req.reason, "tab_id": req.tab_id, "detail": req.detail},
        )
        if orig.get("task_id"):
            db.update_task(
                int(orig["task_id"]),
                actor=aid,
                status="needs_verification",
                review_feedback=f"{aid} 网页端标记待核对：{req.reason}",
            )
        return {"ok": True, "message": updated}

    def _web_bridge_reply(agent_id: str, req: GeminiReplyReq) -> dict[str, Any]:
        aid = _validate_web_agent(agent_id)
        room_id = req.room_id or "default"
        recipients = req.recipients
        task_id = None
        if req.reply_to is not None:
            orig = db.get_message(req.reply_to)
            if not orig:
                raise HTTPException(status_code=404, detail="原消息不存在")
            room_id = orig["room_id"]
            ensure_room_authorized(room_id)
            if aid not in orig["recipients"] and "all" not in orig["recipients"]:
                raise HTTPException(status_code=403, detail=f"原消息并非发给 {aid}，拒绝越权回执")
            if orig.get("claim_token") and req.tab_id and orig["claim_token"] != req.tab_id:
                raise HTTPException(status_code=409, detail="该消息已由另一个标签页领取，当前标签页禁止提交回执")
            task_id = orig.get("task_id")
            if not recipients:
                recipients = [orig["sender"]]
        else:
            ensure_room_authorized(room_id)

        msg = db.post_message(
            room_id=room_id,
            sender=aid,
            content=req.content,
            recipients=recipients or ["codex", "antigravity"],
            kind="chat",
            reply_to=req.reply_to,
            task_id=task_id,
            status="sent",
            request_id=req.request_id,
            meta={"via": f"{aid}_web_extension", "source_url": req.source_url, "tab_id": req.tab_id},
        )
        return {"ok": True, "message": msg}

    def _web_bridge_deliver_media(agent_id: str, req: GeminiDeliverMediaReq) -> dict[str, Any]:
        aid = _validate_web_agent(agent_id)
        room_id = req.room_id or "default"
        task_id = req.task_id
        if req.reply_to is not None:
            orig = db.get_message(req.reply_to)
            if not orig:
                raise HTTPException(status_code=404, detail="原消息不存在")
            room_id = orig["room_id"]
            if orig.get("claim_token") and req.tab_id and orig["claim_token"] != req.tab_id:
                raise HTTPException(status_code=409, detail="该消息已由另一个标签页领取")
            if task_id is None:
                task_id = orig.get("task_id")

        room = ensure_room_authorized(room_id)
        target_path: Path | None = None

        if req.base64_data:
            roots = normalize_approved_roots(room.get("allowed_roots") or [], room.get("workspace_dir") or "")
            if not roots:
                raise HTTPException(status_code=403, detail="该项目室尚未配置批准目录，无法保存生成媒体文件")
            out_dir = roots[0] / f"{aid}_outputs"
            out_dir.mkdir(parents=True, exist_ok=True)
            safe_name = sanitize_filename(req.filename or f"{aid}_{uuid.uuid4().hex[:8]}.bin")
            candidate = out_dir / f"{uuid.uuid4().hex[:6]}_{safe_name}"
            try:
                raw_bytes = base64.b64decode(req.base64_data, validate=True)
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"base64 数据无效：{exc}")
            candidate.write_bytes(raw_bytes)
            target_path = candidate
        elif req.file_path:
            target_path = Path(req.file_path)
        else:
            raise HTTPException(status_code=400, detail="必须提供批准目录内的 file_path 或 base64_data")

        res = db.deliver_verified_media(
            room_id=room_id,
            sender=aid,
            file_path=str(target_path),
            reply_to=req.reply_to,
            task_id=task_id,
            summary=req.summary,
        )
        if not res.get("ok"):
            if req.base64_data and target_path and target_path.exists():
                try:
                    target_path.unlink()
                except OSError:
                    pass
            raise HTTPException(status_code=422, detail=res.get("error", "媒体解码校验失败"))
        return res

    # Generic multi-platform web bridge routes
    @app.get("/api/web-bridge/{agent_id}/pending", dependencies=[Depends(require_auth)])
    def web_bridge_pending(agent_id: str, room_id: str = Query(default="default"), source_url: str = "", tab_id: str = "") -> dict[str, Any]:
        return _web_bridge_pending(agent_id, room_id, source_url, tab_id)

    @app.post("/api/web-bridge/{agent_id}/disconnect", dependencies=[Depends(require_auth)])
    def web_bridge_disconnect(agent_id: str, room_id: str = Query(default="default"), tab_id: str = "") -> dict[str, Any]:
        return _web_bridge_disconnect(agent_id, room_id, tab_id)

    @app.post("/api/web-bridge/{agent_id}/claim/{message_id}", dependencies=[Depends(require_auth)])
    def web_bridge_claim(agent_id: str, message_id: int, req: GeminiClaimReq) -> dict[str, Any]:
        return _web_bridge_claim(agent_id, message_id, req)

    @app.post("/api/web-bridge/{agent_id}/needs-verification/{message_id}", dependencies=[Depends(require_auth)])
    def web_bridge_needs_verification(agent_id: str, message_id: int, req: GeminiNeedsVerificationReq) -> dict[str, Any]:
        return _web_bridge_needs_verification(agent_id, message_id, req)

    @app.post("/api/web-bridge/{agent_id}/reply", dependencies=[Depends(require_auth)])
    def web_bridge_reply(agent_id: str, req: GeminiReplyReq) -> dict[str, Any]:
        return _web_bridge_reply(agent_id, req)

    @app.post("/api/web-bridge/{agent_id}/deliver-media", dependencies=[Depends(require_auth)])
    def web_bridge_deliver_media(agent_id: str, req: GeminiDeliverMediaReq) -> dict[str, Any]:
        return _web_bridge_deliver_media(agent_id, req)

    # Backward-compatible /api/gemini-bridge/* routes
    @app.get("/api/gemini-bridge/pending", dependencies=[Depends(require_auth)])
    def gemini_pending(room_id: str = Query(default="default"), source_url: str = "", tab_id: str = "") -> dict[str, Any]:
        return _web_bridge_pending("gemini", room_id, source_url, tab_id)

    @app.post("/api/gemini-bridge/disconnect", dependencies=[Depends(require_auth)])
    def gemini_disconnect(room_id: str = Query(default="default"), tab_id: str = "") -> dict[str, Any]:
        return _web_bridge_disconnect("gemini", room_id, tab_id)

    @app.post("/api/gemini-bridge/claim/{message_id}", dependencies=[Depends(require_auth)])
    def gemini_claim(message_id: int, req: GeminiClaimReq) -> dict[str, Any]:
        return _web_bridge_claim("gemini", message_id, req)

    @app.post("/api/gemini-bridge/needs-verification/{message_id}", dependencies=[Depends(require_auth)])
    def gemini_needs_verification(message_id: int, req: GeminiNeedsVerificationReq) -> dict[str, Any]:
        return _web_bridge_needs_verification("gemini", message_id, req)

    @app.post("/api/gemini-bridge/reply", dependencies=[Depends(require_auth)])
    def gemini_reply(req: GeminiReplyReq) -> dict[str, Any]:
        return _web_bridge_reply("gemini", req)

    @app.post("/api/gemini-bridge/deliver-media", dependencies=[Depends(require_auth)])
    def gemini_deliver_media(req: GeminiDeliverMediaReq) -> dict[str, Any]:
        return _web_bridge_deliver_media("gemini", req)

    # Secure registered attachment serving (Auth + Room Web Auth + Approved Root + No Symlink)
    @app.get("/api/files/{attachment_id}", dependencies=[Depends(require_auth)])
    def get_registered_file(attachment_id: str) -> FileResponse:
        att_row = db.get_attachment(attachment_id)
        if not att_row:
            raise HTTPException(status_code=404, detail="Attachment not registered")
        ensure_room_authorized(att_row["room_id"])
        try:
            att, real_path = db.validate_attachment_for_download(attachment_id)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="Local file not found on disk")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        return FileResponse(path=str(real_path), media_type=att["mime_type"], filename=att["filename"])

    # Live SSE Event Stream (Authenticated + Room-Filtered)
    @app.get("/api/events", dependencies=[Depends(require_auth)])
    async def sse_events(
        room_id: str = Query(default="default"),
        since_seq: int = Query(default=0),
    ) -> StreamingResponse:
        ensure_room_authorized(room_id)

        async def generator():
            cursor = since_seq if since_seq > 0 else db.get_latest_event_seq()
            yield f"event: ready\ndata: {json.dumps({'seq': cursor})}\n\n"
            ticks = 0
            while True:
                events = db.get_events_since(cursor, limit=50)
                if events:
                    for ev in events:
                        cursor = ev["seq"]
                        if ev["room_id"] != room_id and ev["event_type"] != "room_updated":
                            continue
                        yield f"id: {ev['seq']}\nevent: {ev['event_type']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"
                    ticks = 0
                else:
                    ticks += 1
                    if ticks >= 30:
                        yield ": keepalive\n\n"
                        ticks = 0
                await asyncio.sleep(0.35)

        return StreamingResponse(
            generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    return app


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Video Agent Bridge HTTP/SSE Control Hub")
    parser.add_argument("--host", default=DEFAULT_HUB_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_HUB_PORT)
    parser.add_argument("--db", default=None)
    ns = parser.parse_args(argv)

    app = create_app(ns.db, port=ns.port)
    print(f"[Video Agent Bridge] Hub running at http://{ns.host}:{ns.port}", flush=True)
    print(f"[Video Agent Bridge] Token file: {app.state.db.db_path.parent / '.hub_token'}", flush=True)
    uvicorn.run(app, host=ns.host, port=ns.port, log_level="warning")


if __name__ == "__main__":
    main()
