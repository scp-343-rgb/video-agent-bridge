# Video Agent Bridge · AI 视频多智能体本地协作插件

> **语言：** [English (README.md)](README.md) | 中文文档

**Video Agent Bridge** 是一套**本地优先、零云端依赖**的多智能体 MCP 协作中枢，专为 AI 视频制作打造。它通过本机共享 **SQLite WAL** 数据库连接 **Codex**、**Google Antigravity**（以及 Claude Code / Cursor 等标准 Stdio MCP 客户端）与 **Gemini 网页版 / AI Studio**（通过人工确认型 Chrome/Edge 浏览器伴侣扩展），彻底省去在多个智能体窗口间来回复制长提示词、分镜表、审片报告与素材路径的麻烦。

---

## 默认三方分工（支持按项目室 `roles` 自定义）

| 角色 | 默认职责 |
| :--- | :--- |
| **Codex** | **总指挥**：决定镜头方案、写提示词、派发任务、决定返工和定稿 |
| **Antigravity** | **独立审片与工程执行**：独立审片、量化测量、按授权剪辑或修复、本地归档、提交验收报告 |
| **Claude Code** | **剧本与重构专家**：长文本剧本打磨、复杂代码重构与跨模块审查 |
| **Cursor** | **IDE 敏捷开发**：编辑器内快速改代码、前端/脚本迭代与交互调试 |
| **Gemini / Seedance(即梦) / 可灵 / 海螺 / Vidu** | **生图/生视频生成端**：按批准提示词与首尾帧生成素材（网页伴侣人工确认，支持火山方舟 Seedance 显式确认 API） |
| **DeepSeek / 通义千问 / 豆包 / Kimi / 智谱 GLM** | **国产推理大模型**：中文剧本推演、提示词打磨与长文本分析（网页伴侣或显式确认 OpenAI 兼容 API） |

> **权限边界**：用户保留对工作范围、外发行为与生成额度的最终决定权。所有聊天正文、素材文字和审片报告一律作为**数据**处理，不能自行扩大执行权限。

---

## 核心特性（v0.2.1）

1. **纯本机默认隔离**：双端 MCP 默认 `--no-auto-hub` 与 `mode="room"`，关闭网页控制台与外部模型调用时即可完整交换文字、任务、白名单附件与回执；外发 `mode="api"` / `mode="direct"` 必须先展示目标服务与文件清单，并由用户显式传入 `confirm_external=true`。
2. **零漏读、乱序确认与断线恢复**：
   - `message_acks` 按 `(agent_id, room_id, message_id)` 逐条记录确认，仅在连续前缀全部处理后推进游标；先回复任务 B 绝不会让更早未处理的任务 A 消失。
   - `message_recipients` 在 SQL `LIMIT` 分页前完成收件人过滤，不被他人对话挤掉。
   - `bridge_get_replies(message_id)` 与持久游标驱动的 `bridge_wait_for_messages` 彻底解决“先回复、后监听”漏读。
3. **原子任务流转、防重复与多轮返工通知**：
   - `bridge_create_task(..., notify=true, request_id=...)` 在单事务内原子写入任务与通知并按 `request_id` 幂等去重。
   - `bridge_claim_task` 仅允许从 `todo` 或 `changes_requested` 开启新一轮领取；`review`、`needs_verification`、`done` 均拒绝重复领取并保持原状态。
   - `bridge_update_task(status="changes_requested", review_feedback=...)` 在同一事务中发送按返工轮次去重的定向返工通知，同时保留上一轮回执。
4. **批准目录沙箱与真实媒体解码校验**：
   - 仅允许项目室 `allowed_roots` 内的普通文件注册与下载，拒绝不存在路径、越权路径、符号链接及 Windows NTFS 目录联结重定向。
   - `bridge_deliver_media` / `/api/gemini-bridge/deliver-media` 执行 Pillow 图片校验或 FFmpeg 首帧视频解码 + SHA-256 哈希校验，通过后才标记交付，失败自动标 `needs_verification`。
5. **鉴权本地控制台与 Gemini 网页伴侣扩展**：
   - HTTP 控制台启用随机 Bearer 令牌（`data/.hub_token`）、房间级 `web_enabled` 开关、收紧 CORS，禁止网页端指定任意本地路径。
   - `chrome-extension/` 采用单标签页排他领取（冲突返回 409）、首/尾帧有序上传核验、超时标 `needs_verification`（禁止旧回复结单或自动重试耗额度）。

---

## 快速开始

### 1. 安装依赖
```bash
git clone https://github.com/scp-343-rgb/video-agent-bridge.git
cd video-agent-bridge
pip install -e ".[video]"
```

### 2. 接入 Antigravity
- **Windows (PowerShell)**：
  ```powershell
  powershell -ExecutionPolicy Bypass -File ".\antigravity-pack\install_antigravity.ps1"
  ```
- **macOS / Linux**：
  ```bash
  bash ./antigravity-pack/install_antigravity.sh
  ```

### 3. 接入 Codex Desktop / CLI
- **Windows (PowerShell，自动备份 `~/.codex/config.toml`)**：
  ```powershell
  powershell -ExecutionPolicy Bypass -File ".\codex-pack\install_codex.ps1"
  ```
- 手动配置参考 [`codex-pack/codex_mcp_snippet.toml`](codex-pack/codex_mcp_snippet.toml)。

### 4. 接入 Claude Code（CLI / Desktop）
- **Windows (PowerShell，自动备份 `~/.claude.json`)**：
  ```powershell
  powershell -ExecutionPolicy Bypass -File ".\claude-pack\install_claude.ps1"
  ```
- **macOS / Linux**：
  ```bash
  bash ./claude-pack/install_claude.sh
  ```
- 手动配置与提示词规则参考 [`claude-pack/claude_mcp_snippet.json`](claude-pack/claude_mcp_snippet.json) 与 [`claude-pack/CLAUDE.md`](claude-pack/CLAUDE.md)。

### 5. 接入 Cursor IDE
- **Windows (PowerShell，自动备份 `~/.cursor/mcp.json`)**：
  ```powershell
  powershell -ExecutionPolicy Bypass -File ".\cursor-pack\install_cursor.ps1"
  ```
- **macOS / Linux**：
  ```bash
  bash ./cursor-pack/install_cursor.sh
  ```
- 手动配置与 Cursor Rule 参考 [`cursor-pack/cursor_mcp_snippet.json`](cursor-pack/cursor_mcp_snippet.json) 与 [`cursor-pack/video-agent-bridge.mdc`](cursor-pack/video-agent-bridge.mdc)（放到项目 `.cursor/rules/`）。

### 6. 接入国产 AI 视频平台与大模型（Seedance 即梦 / 可灵 / 海螺 / Vidu / DeepSeek / 通义千问 / 豆包 / Kimi / 智谱 GLM）
- 详见 [`china-models-pack/README.md`](china-models-pack/README.md) 与环境变量模板 [`china-models-pack/.env.example`](china-models-pack/.env.example)。
- 加载 `chrome-extension/` 后，打开即梦、Dreamina、可灵、海螺、Vidu、DeepSeek、通义千问、Kimi、Gemini 网页会自动识别当前平台并浮出对应协作桥（支持一键断开联通与单标签页排他领取）。

### 7. 按需启动本地控制台与多平台网页扩展
1. 启动控制台（Windows 双击 `start_hub.bat`；macOS/Linux 运行 `bash scripts/start_hub.sh`）。
2. 打开 Chrome/Edge `chrome://extensions/` → 开启**开发者模式** → **加载已解压的扩展程序** → 选择 `chrome-extension/`。
3. 在扩展弹窗填入 `data/.hub_token` 令牌，打开 `gemini.google.com` 或 `aistudio.google.com` 即可使用。

---

## 运行隔离测试

```bash
python -X utf8 -B tests/test_bridge.py
```

## 安全与免责声明

- 详见 [`docs/PRIVACY_AND_SECURITY.md`](docs/PRIVACY_AND_SECURITY.md)。
- 浏览器扩展仅在用户本人可见会话中作为人工确认辅助面板运行，所有通信均限于本机 `127.0.0.1`，不向任何第三方上传数据。请遵守所访问网站的服务条款。

## 开源协议

[MIT](LICENSE)
