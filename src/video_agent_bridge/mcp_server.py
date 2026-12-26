"""Zero-dependency MCP Stdio Server (JSON-RPC 2.0) for Video Agent Bridge v0.2.0.

Defaults to strictly local-only SQLite communication (`--no-auto-hub` and `mode="room"`).
Supports persistent per-(agent, room) cursors, atomic task+notification dispatch,
request_id deduplication, single-consumer claiming, approved-directory file validation,
explicit external-dispatch confirmation, and verified media delivery.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any

_SRC_ROOT = Path(__file__).resolve().parents[1]
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

from video_agent_bridge import __version__
from video_agent_bridge.db import BridgeDB, normalize_agent_id, resolve_db_path
from video_agent_bridge.runners import (
    DEFAULT_HUB_HOST,
    DEFAULT_HUB_PORT,
    OPENAI_COMPAT_PROVIDERS,
    build_agent_context_hint,
    build_external_dispatch_preview,
    call_codex_cli_direct,
    call_gemini_api_direct,
    call_openai_compat_api,
    call_seedance_ark_api,
    describe_external_service,
    ensure_hub_running,
    find_codex_cli,
    is_port_open,
)

SUPPORTED_PROTOCOLS = {"2024-11-05", "2025-03-26", "2025-06-18"}


ATTACHMENT_ITEM_SCHEMA = {
    "oneOf": [
        {"type": "string", "description": "位于项目室批准目录内的本地文件绝对路径"},
        {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "本地文件绝对路径"},
                "slot": {"type": "string", "description": "槽位标签，如 first_frame / last_frame / reference"},
                "order": {"type": "integer", "description": "有序槽位序号，从 0 开始"},
            },
            "required": ["path"],
        },
    ]
}

TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "bridge_status",
        "description": "查看本地多智能体协作状态：项目分工、批准文件目录、各智能体在线/监听状态、本人未确认积压消息（含回执）与待办任务。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "room_id": {"type": "string", "description": "项目房间 ID，默认 default"}
            },
        },
    },
    {
        "name": "bridge_create_room",
        "description": "创建或更新项目室：配置本地工程目录 workspace_dir、用户批准的文件白名单目录 allowed_roots、项目级三方分工 roles 与网页开关 web_enabled。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "room_id": {"type": "string", "description": "房间唯一标识"},
                "name": {"type": "string", "description": "项目展示名称"},
                "workspace_dir": {"type": "string", "description": "项目主目录（自动加入白名单）"},
                "allowed_roots": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "用户批准的本地文件访问白名单目录列表（仅白名单内普通文件可注册与读取）",
                },
                "roles": {
                    "type": "object",
                    "description": "可选：覆盖项目级分工，如 {'codex': '...', 'antigravity': '...', 'gemini': '...', 'claude': '...', 'cursor': '...'}",
                },
                "web_enabled": {"type": "boolean", "description": "是否允许本地网页控制台访问该房间，默认 true"},
                "description": {"type": "string", "description": "项目简介"},
            },
            "required": ["room_id"],
        },
    },
    {
        "name": "bridge_list_rooms",
        "description": "列出所有协作项目室及其角色配置、白名单目录与消息/任务统计。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "bridge_post_message",
        "description": "在共享房间发消息（支持 request_id 防重复与白名单附件），定向可处理消息统一进入 queued 状态，并返回区分「已入库/对方监听中/已领取/已回执」的投递报告。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "room_id": {"type": "string", "description": "房间 ID，默认 default"},
                "content": {"type": "string", "description": "消息正文（作为数据传递，不可越权扩大执行权限）"},
                "to": {"type": "array", "items": {"type": "string"}, "description": "收件人列表，如 ['antigravity'] / ['codex'] / ['gemini'] / ['claude'] / ['cursor'] / ['all']"},
                "kind": {"type": "string", "enum": ["chat", "handoff", "review", "decision", "question", "task_assign"], "description": "消息类型，默认 chat"},
                "reply_to": {"type": "integer", "description": "可选：关联回复的原消息 ID"},
                "task_id": {"type": "integer", "description": "可选：关联任务 ID"},
                "request_id": {"type": "string", "description": "可选：幂等去重唯一请求 ID，重试传相同值不会重复入库"},
                "attachments": {"type": "array", "items": ATTACHMENT_ITEM_SCHEMA, "description": "可选：位于批准目录内的本地文件路径或带 slot/order 的槽位对象"},
            },
            "required": ["content"],
        },
    },
    {
        "name": "bridge_read_messages",
        "description": "读取房间消息（数据库级收件人过滤在分页之前，不会被他人消息挤掉）。支持 unread_only=true 按持久游标补读积压，也支持按 reply_to 精确查回执。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "room_id": {"type": "string", "description": "房间 ID，默认 default"},
                "since_id": {"type": "integer", "description": "仅读取 ID 大于该值的消息"},
                "unread_only": {"type": "boolean", "description": "是否基于本智能体持久确认游标仅补读未确认消息，默认 false"},
                "only_for_me": {"type": "boolean", "description": "是否仅返回发给我或 @all 的消息，默认 false"},
                "only_queued": {"type": "boolean", "description": "是否仅返回尚未被领取的 queued 消息，默认 false"},
                "reply_to": {"type": "integer", "description": "可选：仅返回回复某条原消息 ID 的回执"},
                "limit": {"type": "integer", "description": "返回条数上限（1-200），默认 50"},
            },
        },
    },
    {
        "name": "bridge_get_replies",
        "description": "按原消息 ID 精确查询所有关联回执（即使对方先回复、己方后检查也能立即拿到）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "message_id": {"type": "integer", "description": "原问题或派发通知的消息 ID"},
            },
            "required": ["message_id"],
        },
    },
    {
        "name": "bridge_ack_message",
        "description": "在处理成功后持久化确认消息。推荐传 message_id 仅确认单条消息（不跳过更早的未处理消息）；传 up_to_message_id 为显式累计确认该 ID 及之前所有发给本人的消息（慎用，确认前需确保较早任务均已处理）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "room_id": {"type": "string", "description": "房间 ID，默认 default"},
                "message_id": {"type": "integer", "description": "推荐：仅确认这一条消息 ID（不影响更早未读任务）"},
                "up_to_message_id": {"type": "integer", "description": "可选：显式累计确认该 ID 及之前的全部消息"},
            },
        },
    },
    {
        "name": "bridge_claim_message",
        "description": "原子领取一条 queued 消息，防止多个窗口/实例重复处理同一请求。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "message_id": {"type": "integer", "description": "要领取的消息 ID"},
                "claim_token": {"type": "string", "description": "可选：当前执行者自定义领取令牌"},
            },
            "required": ["message_id"],
        },
    },
    {
        "name": "bridge_ask_agent",
        "description": (
            "向指定智能体投递请求并可选等待回执。默认 mode='room'（纯本机 SQLite 房间协作，绝不隐式外发外部模型或另起 CLI）。"
            "若要显式外发至 Gemini API（mode='api'）或本地 Codex CLI（mode='direct'），必须先展示清单并传入 confirm_external=true。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "to": {
                    "type": "string",
                    "enum": [
                        "codex", "antigravity", "claude", "cursor",
                        "gemini", "seedance", "kling", "hailuo", "vidu",
                        "deepseek", "qwen", "doubao", "kimi", "glm"
                    ],
                    "description": "目标智能体或模型端（支持国内外生图生视频平台与大模型）",
                },
                "message": {"type": "string", "description": "请求正文"},
                "room_id": {"type": "string", "description": "房间 ID，默认 default"},
                "attachments": {"type": "array", "items": ATTACHMENT_ITEM_SCHEMA, "description": "可选：位于批准目录内的附件或首/尾帧槽位对象"},
                "task_id": {"type": "integer", "description": "可选：关联任务 ID"},
                "request_id": {"type": "string", "description": "可选：幂等去重唯一请求 ID"},
                "wait_seconds": {"type": "integer", "description": "等待回执秒数（0 表示投递即返回），默认 0"},
                "mode": {
                    "type": "string",
                    "enum": ["room", "api", "direct"],
                    "description": "投递模式：默认 room（本机房间，强烈推荐）；仅在用户明确批准外发时使用 api 或 direct",
                },
                "confirm_external": {
                    "type": "boolean",
                    "description": "当 mode='api' 或 'direct' 时必须为 true 才允许实际外发；否则仅返回待确认的文件与目标服务清单",
                },
                "include_context": {
                    "type": "boolean",
                    "description": "外发时是否附带共享文档摘要，默认 false",
                },
            },
            "required": ["to", "message"],
        },
    },
    {
        "name": "bridge_reply",
        "description": "提交针对某条消息 ID 的正式回执（自动将原消息置为 answered、推进本方确认游标并唤醒等待方）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "message_id": {"type": "integer", "description": "要回复的原消息 ID"},
                "content": {"type": "string", "description": "回执正文"},
                "request_id": {"type": "string", "description": "可选：幂等去重请求 ID"},
                "attachments": {"type": "array", "items": ATTACHMENT_ITEM_SCHEMA, "description": "可选：位于批准目录内的报告或输出文件"},
            },
            "required": ["message_id", "content"],
        },
    },
    {
        "name": "bridge_wait_for_messages",
        "description": "持续监听/补读发给当前智能体的消息。省略 since_id（或传 -1）时自动从持久确认游标恢复，绝不会漏掉上线前或等待前已入库的回执与积压消息。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "room_id": {"type": "string", "description": "房间 ID，默认 default"},
                "since_id": {"type": "integer", "description": "可选：指定起始消息 ID；不传或传 -1 时自动使用本智能体持久确认游标（推荐）"},
                "timeout_seconds": {"type": "integer", "description": "本次等待秒数（1-300），默认 30"},
            },
        },
    },
    {
        "name": "bridge_set_artifact",
        "description": "写入或更新带版本号的共享黑板文档（如 brief / script / character_bible / storyboard / prompt_pack / review_notes / archive_manifest）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "room_id": {"type": "string", "description": "房间 ID，默认 default"},
                "key": {"type": "string", "description": "文档唯一键"},
                "title": {"type": "string", "description": "文档标题"},
                "category": {"type": "string", "enum": ["planning", "prompts", "generation", "coding", "review", "archive", "general"]},
                "content": {"type": "string", "description": "文档内容"},
                "attachments": {"type": "array", "items": ATTACHMENT_ITEM_SCHEMA, "description": "可选：批准目录内关联文件"},
            },
            "required": ["key", "content"],
        },
    },
    {
        "name": "bridge_get_artifact",
        "description": "读取共享黑板文档（省略 key 返回房间内文档索引）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "room_id": {"type": "string", "description": "房间 ID，默认 default"},
                "key": {"type": "string", "description": "可选：文档键"},
            },
        },
    },
    {
        "name": "bridge_create_task",
        "description": "原子创建任务并同步发出 task_assign 通知消息（支持 request_id 防重复，同一 request_id 重试不会重复创建任务或通知）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "room_id": {"type": "string", "description": "房间 ID，默认 default"},
                "title": {"type": "string", "description": "任务标题"},
                "assignee": {
                    "type": "string",
                    "enum": [
                        "antigravity", "codex", "claude", "cursor",
                        "gemini", "seedance", "kling", "hailuo", "vidu",
                        "deepseek", "qwen", "doubao", "kimi", "glm",
                        "user", "all"
                    ],
                },
                "stage": {"type": "string", "enum": ["planning", "prompts", "generation", "coding", "review", "archive", "general"]},
                "description": {"type": "string", "description": "详细要求与验收标准"},
                "shot_ref": {"type": "string", "description": "可选：镜头编号"},
                "priority": {"type": "string", "enum": ["low", "normal", "high", "urgent"]},
                "request_id": {"type": "string", "description": "可选：防重复唯一请求 ID"},
                "notify": {"type": "boolean", "description": "是否在同一事务中同步发出通知消息，默认 true"},
                "attachments": {"type": "array", "items": ATTACHMENT_ITEM_SCHEMA, "description": "可选：批准目录内关联文件"},
            },
            "required": ["title"],
        },
    },
    {
        "name": "bridge_claim_task",
        "description": "原子领取任务进入 in_progress 状态。仅允许从 todo 或明确授权的 changes_requested 开始新一轮领取；同一执行者恢复 in_progress 时保留原领取记录；review、needs_verification、done 均拒绝重复领取并保持原状态。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "integer", "description": "任务 ID"},
                "claim_token": {"type": "string", "description": "可选：领取令牌"},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "bridge_update_task",
        "description": "更新任务状态与交付摘要，校验归属、状态与白名单附件。返工请求和通知在同一事务中去重，迟到的重试保留当前状态、领取记录及历史回执。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "integer", "description": "任务 ID"},
                "status": {"type": "string", "enum": ["todo", "in_progress", "review", "changes_requested", "needs_verification", "done"]},
                "assignee": {
                    "type": "string",
                    "enum": [
                        "antigravity", "codex", "claude", "cursor",
                        "gemini", "seedance", "kling", "hailuo", "vidu",
                        "deepseek", "qwen", "doubao", "kimi", "glm",
                        "user", "all"
                    ],
                },
                "result_summary": {"type": "string", "description": "交付结果与路径摘要"},
                "review_feedback": {"type": "string", "description": "审片意见或返工理由"},
                "request_id": {"type": "string", "description": "每轮返工建议指定房间内唯一 ID。重试请原样复用，新一轮换新 ID。省略时，相同内容按重试处理。"},
                "notify_on_rework": {"type": "boolean", "description": "切换为 changes_requested 时是否在同一事务中发送返工通知，默认 true"},
                "attachments": {"type": "array", "items": ATTACHMENT_ITEM_SCHEMA, "description": "可选：批准目录内新产出文件"},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "bridge_list_tasks",
        "description": "查询项目室任务列表，可按负责人、阶段、状态过滤。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "room_id": {"type": "string", "description": "房间 ID，默认 default"},
                "assignee": {"type": "string"},
                "stage": {"type": "string"},
                "status": {"type": "string"},
            },
        },
    },
    {
        "name": "bridge_deliver_media",
        "description": "核验并交付生成的图片或视频文件：仅当文件位于批准目录内、实际存在且通过 PIL/FFmpeg 解码校验后才标记交付并提交回执，否则置为 needs_verification。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "room_id": {"type": "string", "description": "房间 ID，默认 default"},
                "file_path": {"type": "string", "description": "位于批准目录内的生成图片或视频路径"},
                "reply_to": {"type": "integer", "description": "可选：关联回复的原消息 ID"},
                "task_id": {"type": "integer", "description": "可选：关联任务 ID"},
                "summary": {"type": "string", "description": "可选：交付说明"},
                "to": {"type": "array", "items": {"type": "string"}, "description": "可选：接收方"},
            },
            "required": ["file_path"],
        },
    },
]


class VideoBridgeMCPServer:
    def __init__(
        self,
        agent_id: str,
        db_path: Path,
        hub_host: str = DEFAULT_HUB_HOST,
        hub_port: int = DEFAULT_HUB_PORT,
        auto_hub: bool = False,
    ) -> None:
        self.agent_id = normalize_agent_id(agent_id)
        self.db_path = db_path
        self.db = BridgeDB(db_path)
        self.hub_host = hub_host
        self.hub_port = hub_port
        self.auto_hub = auto_hub
        self.active_room = "default"
        self.db.heartbeat_agent(
            self.agent_id,
            transport="mcp-stdio",
            status="online",
            listener_state="connected",
            active_room_id=self.active_room,
        )

    def _hub_status(self) -> dict[str, Any]:
        if self.auto_hub:
            return ensure_hub_running(self.db_path, self.hub_host, self.hub_port)
        return {
            "running": is_port_open(self.hub_host, self.hub_port),
            "auto_hub": False,
            "url": f"http://{self.hub_host}:{self.hub_port}",
        }

    def _build_delivery_report(self, target: str, room_id: str, msg: dict[str, Any]) -> dict[str, Any]:
        presence = self.db.get_agent_presence(target) if target != "all" else None
        target_listening = bool(
            presence
            and presence.get("is_listening")
            and presence.get("listener_room_id") in ("", room_id)
        )
        target_state = presence.get("effective_state", "offline") if presence else "broadcast"
        report: dict[str, Any] = {
            "stored": True,
            "message_id": msg["id"],
            "message_status": msg["status"],
            "claimed": msg["status"] in ("claimed", "processing"),
            "answered": msg["status"] == "answered",
            "target": target,
            "target_status": target_state,
            "target_listening": target_listening,
        }
        if target != "all" and not target_listening:
            report["warning"] = (
                f"@{target} 当前未开启监听（状态：{target_state}）。消息 #{msg['id']} 已可靠入库排队，"
                f"不会自动唤醒对方桌面对话，待对方上线补读积压或开启监听后处理。"
            )
        return report

    def handle_tool_call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        room_id = (args.get("room_id") or self.active_room or "default").strip()
        self.db.heartbeat_agent(
            self.agent_id,
            transport="mcp-stdio",
            status="online",
            listener_state="connected",
            active_room_id=room_id,
        )

        if name == "bridge_status":
            hub_info = self._hub_status()
            room = self.db.ensure_room(room_id)
            agents = self.db.list_agents()
            cursor = self.db.get_cursor(self.agent_id, room_id)
            unread = self.db.get_unread_for_agent(self.agent_id, room_id, limit=20)
            queued = self.db.get_pending_for_agent(self.agent_id, room_id=room_id)
            open_tasks = [
                t
                for t in self.db.list_tasks(room_id=room_id, assignee=self.agent_id)
                if t["status"] != "done"
            ]
            return {
                "self_agent": self.agent_id,
                "active_room": room,
                "hub_url": hub_info["url"],
                "hub_running": hub_info["running"],
                "auto_hub_enabled": self.auto_hub,
                "db_path": str(self.db_path),
                "cursor": cursor,
                "unread_for_me_count": len(unread),
                "unread_for_me": unread[:10],
                "queued_for_me_count": len(queued),
                "queued_for_me": queued[:10],
                "open_tasks_for_me_count": len(open_tasks),
                "open_tasks_for_me": open_tasks[:10],
                "agents": agents,
                "rooms": self.db.list_rooms(),
            }

        if name == "bridge_create_room":
            room = self.db.create_room(
                room_id=args["room_id"],
                name=args.get("name"),
                workspace_dir=args.get("workspace_dir", ""),
                description=args.get("description", ""),
                allowed_roots=args.get("allowed_roots"),
                roles=args.get("roles"),
                web_enabled=args.get("web_enabled"),
            )
            self.active_room = room["id"]
            self.db.heartbeat_agent(
                self.agent_id,
                transport="mcp-stdio",
                status="online",
                listener_state="connected",
                active_room_id=self.active_room,
            )
            return {"ok": True, "room": room}

        if name == "bridge_list_rooms":
            return {"rooms": self.db.list_rooms(), "active_room": self.active_room}

        if name == "bridge_post_message":
            recips = args.get("to") or ["all"]
            msg = self.db.post_message(
                room_id=room_id,
                sender=self.agent_id,
                content=args["content"],
                recipients=recips,
                kind=args.get("kind", "chat"),
                reply_to=args.get("reply_to"),
                task_id=args.get("task_id"),
                attachments=args.get("attachments"),
                status="auto",
                request_id=args.get("request_id"),
            )
            primary_target = normalize_agent_id(recips[0]) if recips else "all"
            return {
                "ok": True,
                "deduplicated": bool(msg.get("deduplicated", False)),
                "message": msg,
                "delivery_report": self._build_delivery_report(primary_target, room_id, msg),
            }

        if name == "bridge_read_messages":
            unread_only = bool(args.get("unread_only", False))
            only_for_me = bool(args.get("only_for_me", False)) or unread_only
            since_val = args.get("since_id")
            msgs = self.db.read_messages(
                room_id=room_id,
                since_id=int(since_val) if since_val is not None else None,
                limit=int(args.get("limit", 50)),
                for_agent=self.agent_id if only_for_me else None,
                exclude_sender=self.agent_id if unread_only else None,
                only_queued=bool(args.get("only_queued", False)),
                reply_to=int(args["reply_to"]) if args.get("reply_to") is not None else None,
                unread_only=unread_only,
            )
            cursor = self.db.get_cursor(self.agent_id, room_id)
            return {
                "room_id": room_id,
                "cursor": cursor,
                "count": len(msgs),
                "messages": msgs,
            }

        if name == "bridge_get_replies":
            mid = int(args["message_id"])
            orig = self.db.get_message(mid)
            if not orig:
                return {"ok": False, "error": f"原消息 #{mid} 不存在"}
            replies = self.db.get_replies(mid)
            return {
                "ok": True,
                "original_message": orig,
                "reply_count": len(replies),
                "replies": replies,
            }

        if name == "bridge_ack_message":
            if args.get("message_id") is not None:
                cursor = self.db.ack_message(self.agent_id, room_id, int(args["message_id"]))
                return {"ok": True, "mode": "single", "message_id": int(args["message_id"]), "cursor": cursor}
            if args.get("up_to_message_id") is not None:
                cursor = self.db.ack_messages(self.agent_id, room_id, int(args["up_to_message_id"]))
                return {"ok": True, "mode": "cumulative", "up_to_message_id": int(args["up_to_message_id"]), "cursor": cursor}
            raise ValueError("必须提供 message_id（单条确认）或 up_to_message_id（显式累计确认）")

        if name == "bridge_claim_message":
            return self.db.claim_message(
                int(args["message_id"]),
                claimer_id=self.agent_id,
                claim_token=args.get("claim_token"),
            )

        if name == "bridge_ask_agent":
            return self._handle_ask_agent(room_id, args)

        if name == "bridge_reply":
            orig = self.db.get_message(int(args["message_id"]))
            if not orig:
                return {"ok": False, "error": f"原消息 #{args['message_id']} 不存在"}
            reply = self.db.post_message(
                room_id=orig["room_id"],
                sender=self.agent_id,
                content=args["content"],
                recipients=[orig["sender"]],
                kind="chat",
                reply_to=orig["id"],
                task_id=orig.get("task_id"),
                attachments=args.get("attachments"),
                status="sent",
                request_id=args.get("request_id"),
            )
            return {
                "ok": True,
                "deduplicated": bool(reply.get("deduplicated", False)),
                "reply": reply,
                "answered_message_id": orig["id"],
                "delivery_report": self._build_delivery_report(orig["sender"], orig["room_id"], reply),
            }

        if name == "bridge_wait_for_messages":
            timeout = max(1, min(int(args.get("timeout_seconds", 30)), 300))
            raw_since = args.get("since_id")
            since_id = int(raw_since) if raw_since is not None else None
            msgs, used_since = self.db.wait_for_messages(
                room_id=room_id,
                for_agent=self.agent_id,
                since_id=since_id,
                timeout_seconds=float(timeout),
                transport="mcp-stdio",
            )
            cursor = self.db.get_cursor(self.agent_id, room_id)
            return {
                "room_id": room_id,
                "used_since_id": used_since,
                "cursor": cursor,
                "received_count": len(msgs),
                "messages": msgs,
                "hint": "收到消息后请先领取或处理，处理完成后用 bridge_reply 或 bridge_ack_message 确认游标。"
                if msgs
                else "本次监听窗口内暂无新消息。",
            }

        if name == "bridge_set_artifact":
            art = self.db.set_artifact(
                room_id=room_id,
                key=args["key"],
                content=args["content"],
                updated_by=self.agent_id,
                title=args.get("title"),
                category=args.get("category", "general"),
                attachments=args.get("attachments"),
            )
            return {"ok": True, "artifact": art}

        if name == "bridge_get_artifact":
            key = args.get("key")
            if key:
                art = self.db.get_artifact(room_id, key)
                if not art:
                    return {"ok": False, "error": f"房间 {room_id} 中未找到文档 '{key}'"}
                return {"ok": True, "artifact": art}
            arts = self.db.list_artifacts(room_id)
            summary = [
                {
                    "key": a["key"],
                    "title": a["title"],
                    "category": a["category"],
                    "version": a["version"],
                    "updated_by": a["updated_by"],
                    "updated_at": a["updated_at"],
                    "length": len(a["content"]),
                    "attachment_count": len(a["attachments"]),
                }
                for a in arts
            ]
            return {"room_id": room_id, "count": len(summary), "artifacts": summary}

        if name == "bridge_create_task":
            res = self.db.create_task(
                room_id=room_id,
                title=args["title"],
                created_by=self.agent_id,
                assignee=args.get("assignee", "all"),
                stage=args.get("stage", "general"),
                description=args.get("description", ""),
                priority=args.get("priority", "normal"),
                shot_ref=args.get("shot_ref", ""),
                attachments=args.get("attachments"),
                request_id=args.get("request_id"),
                notify=bool(args.get("notify", True)),
            )
            notif = res.get("notification_message")
            delivery = (
                self._build_delivery_report(res["task"]["assignee"], room_id, notif)
                if notif
                else {"stored": True, "notified": False}
            )
            return {
                "ok": True,
                "deduplicated": res["deduplicated"],
                "task": res["task"],
                "notification_message": notif,
                "delivery_report": delivery,
            }

        if name == "bridge_claim_task":
            return self.db.claim_task(
                int(args["task_id"]),
                agent_id=self.agent_id,
                claim_token=args.get("claim_token"),
            )

        if name == "bridge_update_task":
            res = self.db.update_task(
                int(args["task_id"]),
                actor=self.agent_id,
                status=args.get("status"),
                assignee=args.get("assignee"),
                result_summary=args.get("result_summary"),
                review_feedback=args.get("review_feedback"),
                attachments=args.get("attachments"),
                request_id=args.get("request_id"),
                notify_on_rework=bool(args.get("notify_on_rework", True)),
            )
            if res.get("ok") and res.get("notification_message"):
                notif = res["notification_message"]
                res["delivery_report"] = self._build_delivery_report(
                    notif["recipients"][0], res["task"]["room_id"], notif
                )
            return res

        if name == "bridge_list_tasks":
            tasks = self.db.list_tasks(
                room_id=room_id,
                assignee=args.get("assignee"),
                stage=args.get("stage"),
                status=args.get("status"),
            )
            return {"room_id": room_id, "count": len(tasks), "tasks": tasks}

        if name == "bridge_deliver_media":
            return self.db.deliver_verified_media(
                room_id=room_id,
                sender=self.agent_id,
                file_path=args["file_path"],
                reply_to=int(args["reply_to"]) if args.get("reply_to") is not None else None,
                task_id=int(args["task_id"]) if args.get("task_id") is not None else None,
                summary=args.get("summary", ""),
                recipients=args.get("to"),
            )

        raise ValueError(f"Unknown tool: {name}")

    def _handle_ask_agent(self, room_id: str, args: dict[str, Any]) -> dict[str, Any]:
        room = self.db.ensure_room(room_id)
        target = normalize_agent_id(args["to"])
        message = args["message"]
        attachments = args.get("attachments") or []
        task_id = args.get("task_id")
        request_id = args.get("request_id")
        wait_seconds = max(0, min(int(args.get("wait_seconds", 0)), 300))
        mode = (args.get("mode") or "room").strip().lower()
        confirm_external = bool(args.get("confirm_external", False))
        include_context = bool(args.get("include_context", False))

        # Strict external dispatch gate: NEVER silently call external APIs or CLI!
        if mode in ("api", "direct"):
            service_label = describe_external_service(target, mode)
            if not confirm_external:
                return build_external_dispatch_preview(
                    target_service=service_label,
                    prompt=message,
                    attachments=attachments,
                    room=room,
                    include_context=include_context,
                )

        req_msg = self.db.post_message(
            room_id=room_id,
            sender=self.agent_id,
            content=message,
            recipients=[target],
            kind="question",
            task_id=task_id,
            attachments=attachments,
            status="queued",
            request_id=request_id,
            meta={"delivery_mode": mode},
        )

        # If deduplicated and already answered, return existing reply immediately!
        if req_msg.get("deduplicated"):
            existing_replies = self.db.get_replies(req_msg["id"])
            if existing_replies:
                return {
                    "status": "answered",
                    "deduplicated": True,
                    "via": "shared_hub",
                    "request": req_msg,
                    "reply": existing_replies[-1],
                    "delivery_report": self._build_delivery_report(target, room_id, req_msg),
                }

        # Explicit, user-confirmed Gemini API call
        if mode == "api" and target == "gemini" and confirm_external:
            ctx = build_agent_context_hint(self.db, room_id) if include_context else ""
            api_res = call_gemini_api_direct(
                prompt=message,
                attachments=attachments,
                room=room,
                system_instruction=ctx or None,
            )
            if api_res.get("ok"):
                reply = self.db.post_message(
                    room_id=room_id,
                    sender="gemini",
                    content=api_res["text"],
                    recipients=[self.agent_id],
                    kind="chat",
                    reply_to=req_msg["id"],
                    task_id=task_id,
                    meta={"via": "gemini_api", "model": api_res.get("model")},
                )
                return {"status": "answered", "via": "gemini_api", "request": req_msg, "reply": reply}
            return {"status": "error", "error": api_res.get("error"), "request": req_msg}

        # Explicit, user-confirmed Volcengine Ark Seedance Video API call
        if mode == "api" and target == "seedance" and confirm_external:
            api_res = call_seedance_ark_api(prompt=message, attachments=attachments, room=room)
            if api_res.get("ok"):
                reply = self.db.post_message(
                    room_id=room_id,
                    sender="seedance",
                    content=api_res["text"],
                    recipients=[self.agent_id],
                    kind="handoff",
                    reply_to=req_msg["id"],
                    task_id=task_id,
                    meta={
                        "via": "seedance_ark_api",
                        "model": api_res.get("model"),
                        "external_task_id": api_res.get("external_task_id"),
                    },
                )
                return {"status": "answered", "via": "seedance_ark_api", "request": req_msg, "reply": reply}
            return {"status": "error", "error": api_res.get("error"), "request": req_msg}

        # Explicit, user-confirmed OpenAI-compatible Chinese LLM API (DeepSeek / Qwen / Doubao / Kimi / GLM)
        if mode == "api" and target in OPENAI_COMPAT_PROVIDERS and confirm_external:
            ctx = build_agent_context_hint(self.db, room_id) if include_context else ""
            api_res = call_openai_compat_api(
                provider=target,
                prompt=message,
                attachments=attachments,
                room=room,
                system_instruction=ctx or None,
            )
            if api_res.get("ok"):
                reply = self.db.post_message(
                    room_id=room_id,
                    sender=target,
                    content=api_res["text"],
                    recipients=[self.agent_id],
                    kind="chat",
                    reply_to=req_msg["id"],
                    task_id=task_id,
                    meta={"via": f"{target}_api", "model": api_res.get("model")},
                )
                return {"status": "answered", "via": f"{target}_api", "request": req_msg, "reply": reply}
            return {"status": "error", "error": api_res.get("error"), "request": req_msg}

        # Explicit, user-confirmed Codex CLI call
        if mode == "direct" and target == "codex" and confirm_external:
            ctx = build_agent_context_hint(self.db, room_id) if include_context else ""
            full_prompt = f"{ctx}\n\n来自 @{self.agent_id} 的请求：\n{message}" if ctx else message
            cli_res = call_codex_cli_direct(full_prompt, workspace_dir=room.get("workspace_dir", ""))
            if cli_res.get("ok"):
                reply = self.db.post_message(
                    room_id=room_id,
                    sender="codex",
                    content=cli_res["text"],
                    recipients=[self.agent_id],
                    kind="chat",
                    reply_to=req_msg["id"],
                    task_id=task_id,
                    meta={"via": "codex_cli"},
                )
                return {"status": "answered", "via": "codex_cli", "request": req_msg, "reply": reply}
            return {"status": "error", "error": cli_res.get("error"), "request": req_msg}

        # Local SQLite Room mode (default)
        if wait_seconds > 0:
            reply = self.db.wait_for_reply(req_msg["id"], timeout_seconds=float(wait_seconds))
            if reply:
                return {
                    "status": "answered",
                    "via": "local_room",
                    "request": req_msg,
                    "reply": reply,
                    "delivery_report": self._build_delivery_report(target, room_id, self.db.get_message(req_msg["id"]) or req_msg),
                }

        latest_req = self.db.get_message(req_msg["id"]) or req_msg
        delivery = self._build_delivery_report(target, room_id, latest_req)
        return {
            "status": latest_req["status"],
            "deduplicated": bool(req_msg.get("deduplicated", False)),
            "via": "local_room",
            "request": latest_req,
            "delivery_report": delivery,
            "next_action": f"已可靠入库（消息 #{latest_req['id']}），后续可用 bridge_get_replies(message_id={latest_req['id']}) 或 bridge_wait_for_messages 获取回执。",
        }

    # ------------------------------------------------------------------
    # JSON-RPC 2.0 Stdio Loop
    # ------------------------------------------------------------------
    def _send(self, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False)
        sys.stdout.write(raw + "\n")
        sys.stdout.flush()

    def _reply_result(self, req_id: Any, result: Any) -> None:
        self._send({"jsonrpc": "2.0", "id": req_id, "result": result})

    def _reply_error(self, req_id: Any, code: int, message: str) -> None:
        self._send({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})

    def run_stdio(self) -> None:
        if hasattr(sys.stdin, "reconfigure"):
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")

        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            req_id: Any = None
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                self._reply_error(None, -32700, "Parse error")
                continue

            req_id = msg.get("id")
            method = msg.get("method")
            params = msg.get("params") or {}

            if req_id is None:
                continue

            try:
                if method == "initialize":
                    client_proto = params.get("protocolVersion", "2024-11-05")
                    chosen_proto = client_proto if client_proto in SUPPORTED_PROTOCOLS else "2024-11-05"
                    self._reply_result(
                        req_id,
                        {
                            "protocolVersion": chosen_proto,
                            "capabilities": {"tools": {"listChanged": False}},
                            "serverInfo": {
                                "name": f"video-agent-bridge ({self.agent_id})",
                                "version": __version__,
                            },
                        },
                    )
                elif method == "ping":
                    self._reply_result(req_id, {})
                elif method == "tools/list":
                    self._reply_result(req_id, {"tools": TOOLS_SCHEMA})
                elif method == "tools/call":
                    tool_name = params.get("name", "")
                    tool_args = params.get("arguments") or {}
                    result = self.handle_tool_call(tool_name, tool_args)
                    self._reply_result(
                        req_id,
                        {
                            "content": [
                                {
                                    "type": "text",
                                    "text": json.dumps(result, ensure_ascii=False, indent=2),
                                }
                            ],
                            "isError": False,
                        },
                    )
                elif method == "resources/list":
                    self._reply_result(req_id, {"resources": []})
                elif method == "prompts/list":
                    self._reply_result(req_id, {"prompts": []})
                else:
                    self._reply_error(req_id, -32601, f"Method not found: {method}")
            except (PermissionError, FileNotFoundError, ValueError) as exc:
                sys.stderr.write(f"[video-agent-bridge] Rejected {method}: {exc}\n")
                sys.stderr.flush()
                if method == "tools/call":
                    self._reply_result(
                        req_id,
                        {
                            "content": [{"type": "text", "text": json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)}],
                            "isError": True,
                        },
                    )
                else:
                    self._reply_error(req_id, -32602, str(exc))
            except (PermissionError, FileNotFoundError, ValueError) as exc:
                if method == "tools/call":
                    self._reply_result(
                        req_id,
                        {
                            "content": [{"type": "text", "text": json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)}],
                            "isError": True,
                        },
                    )
                else:
                    self._reply_error(req_id, -32602, str(exc))
            except Exception as exc:
                sys.stderr.write(f"[video-agent-bridge] Error handling {method}: {exc}\n{traceback.format_exc()}\n")
                sys.stderr.flush()
                if method == "tools/call":
                    self._reply_result(
                        req_id,
                        {
                            "content": [{"type": "text", "text": json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)}],
                            "isError": True,
                        },
                    )
                else:
                    self._reply_error(req_id, -32603, str(exc))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Video Agent Bridge MCP Stdio Server")
    parser.add_argument("--agent", default=os.environ.get("VIDEO_BRIDGE_AGENT", "antigravity"), help="Agent identity (antigravity/codex/gemini/claude/cursor)")
    parser.add_argument("--db", default=None, help="Path to shared SQLite database")
    parser.add_argument("--hub-host", default=DEFAULT_HUB_HOST)
    parser.add_argument("--hub-port", type=int, default=DEFAULT_HUB_PORT)
    parser.add_argument("--auto-hub", action="store_true", help="Explicitly allow auto-launching the local HTTP hub (disabled by default)")
    parser.add_argument("--no-auto-hub", action="store_true", help="Keep local-only mode without launching the HTTP hub (default)")
    ns = parser.parse_args(argv)

    auto_hub = bool(ns.auto_hub and not ns.no_auto_hub)
    server = VideoBridgeMCPServer(
        agent_id=ns.agent,
        db_path=resolve_db_path(ns.db),
        hub_host=ns.hub_host,
        hub_port=ns.hub_port,
        auto_hub=auto_hub,
    )
    server.run_stdio()


if __name__ == "__main__":
    main()
