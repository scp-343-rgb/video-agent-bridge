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
  <a href="README.md">English</a> · <strong>中文文档</strong> · <a href="china-models-pack/README.md">国产模型接入指南</a> · <a href="docs/PRIVACY_AND_SECURITY.md">安全与隐私说明</a>
</p>

---

**告别在多个 AI 窗口之间疯狂复制粘贴长提示词、分镜表与审片报告。**

**Video Agent Bridge** 是一套**本地优先、零云端依赖**的多智能体 MCP 协作中枢，专为 AI 视频制作与多智能体协同打造。通过本机单个 **SQLite WAL** 数据库，将 **Codex**、**Google Antigravity**、**Claude Code**、**Cursor** 与 **Gemini**、**Seedance（即梦 / Dreamina）**、**可灵 Kling**、**海螺 Hailuo**、**Vidu**、**DeepSeek**、**通义千问 Qwen**、**豆包 Doubao**、**Kimi**、**智谱 GLM** 直接打通。

---

## 架构与界面预览

### 系统架构
<p align="center">
  <img src="docs/assets/architecture.svg" alt="系统架构图" width="100%" />
</p>

### 三栏片场控制台与多平台悬浮伴侣
<p align="center">
  <img src="docs/assets/control-room-preview.svg" alt="控制台与网页悬浮桥预览" width="100%" />
</p>

---

## 为什么选择 Video Agent Bridge？

| 痛点 | 手动复制粘贴 | 无头浏览器脚本硬爬 | **Video Agent Bridge** |
| :--- | :---: | :---: | :---: |
| 多端智能体互通（Codex / Antigravity / Claude / Cursor） | 繁琐易错 | 不支持 | **原生 Stdio MCP + 本地 SQLite WAL 共享中枢** |
| 乱序回复与断线重启防漏读 | 极易漏任务 | 易丢状态 | **`message_acks` 逐消息确认 + 连续游标推进** |
| 任务防重复领取与多轮返工闭环 | 靠人脑记忆 | 易重复耗额度 | **原子 `claim_task` + 按轮次去重返工通知** |
| Gemini / 即梦 / 可灵 / DeepSeek 网页协同 | 手动切窗口传图 | 易风控且脆弱 | **人工确认型 MV3 伴侣（单标签页锁 + 一键断开联通）** |
| 本地文件与外发额度安全 | 靠人工检查 | 越权风险高 | **批准目录白名单 + 防软链/联结逃逸 + `confirm_external=true` 确认门禁** |
| 生成图片/视频质量验收入库 | 手动打开检查 | 仅回传文本 | **Pillow 图片 + FFmpeg 首帧解码 + SHA-256 校验** |

---

## 默认角色分工（支持按项目室 `roles` 自定义）

| 角色 / 平台 | 默认职责 | 接入方式 |
| :--- | :--- | :--- |
| **Codex** | **总指挥**：决定镜头方案、写提示词、派发任务、决定返工和定稿 | Stdio MCP (`codex-pack/`) |
| **Antigravity** | **独立审片与工程执行**：独立审片、量化测量、按授权剪辑或修复、本地归档、提交验收报告 | Antigravity 插件 (`antigravity-pack/`) |
| **Claude Code** | **剧本与重构专家**：长文本剧本打磨、复杂代码重构与跨模块审查 | Stdio MCP (`claude-pack/`) |
| **Cursor** | **IDE 敏捷开发**：编辑器内快速改代码、前端/脚本迭代与交互调试 | Stdio MCP (`cursor-pack/`) |
| **Gemini / Seedance(即梦) / 可灵 / 海螺 / Vidu** | **生图/生视频生成端**：按批准提示词与首尾帧生成素材 | 人工确认网页伴侣 + 显式确认 Seedance/Gemini API |
| **DeepSeek / 通义千问 / 豆包 / Kimi / 智谱 GLM** | **国产推理大模型**：中文剧本推演、提示词打磨与长文本分析 | 网页伴侣 + 显式确认 OpenAI 兼容 API |

---

## 快速开始

### 1. 克隆并安装依赖
```bash
git clone https://github.com/scp-343-rgb/video-agent-bridge.git
cd video-agent-bridge
pip install -e ".[video]"
```
*（纯桌面端 Stdio MCP 文字与任务协作仅依赖 Python 3.10+ 标准库与 SQLite；`fastapi`、`uvicorn`、`pillow`、`imageio-ffmpeg` 用于可选本地控制台与媒体解码校验。）*

### 2. 一键接入各端（默认 `--no-auto-hub` 纯本机隔离）
- **Antigravity**：Windows 运行 `.\antigravity-pack\install_antigravity.ps1`；macOS/Linux 运行 `bash ./antigravity-pack/install_antigravity.sh`
- **Codex Desktop / CLI**：Windows 运行 `.\codex-pack\install_codex.ps1`（自动备份 `~/.codex/config.toml`）
- **Claude Code**：Windows 运行 `.\claude-pack\install_claude.ps1`；macOS/Linux 运行 `bash ./claude-pack/install_claude.sh`
- **Cursor IDE**：Windows 运行 `.\cursor-pack\install_cursor.ps1`；macOS/Linux 运行 `bash ./cursor-pack/install_cursor.sh`
- **国产 AI 视频平台与大模型**：详见 [`china-models-pack/README.md`](china-models-pack/README.md) 与 [`china-models-pack/.env.example`](china-models-pack/.env.example)。

### 3. 按需启动本地控制台与多平台网页伴侣扩展
1. 启动鉴权本地中枢（`127.0.0.1:8765`）：Windows 双击 `start_hub.bat`；macOS/Linux 运行 `bash scripts/start_hub.sh`。
2. 在 Chrome/Edge 打开 `chrome://extensions/` → 开启**开发者模式** → **加载已解压的扩展程序** → 选择 `chrome-extension/`。
3. 在扩展弹窗填入 `data/.hub_token` 令牌，打开 Gemini / 即梦 / 可灵 / 海螺 / Vidu / DeepSeek / 通义千问 / Kimi 网页即可使用，顶栏支持随时一键「断开联通」。

---

## 运行隔离验收测试

```bash
python -X utf8 -B tests/test_bridge.py
```

## 安全、隐私与开源协议

- 详见 [`docs/PRIVACY_AND_SECURITY.md`](docs/PRIVACY_AND_SECURITY.md)、[`CONTRIBUTING.md`](CONTRIBUTING.md)、[`CHANGELOG.md`](CHANGELOG.md)。
- 浏览器扩展仅在用户本人可见会话中作为人工确认辅助面板运行，所有通信均限于本机 `127.0.0.1`，不向任何第三方上传数据。请遵守所访问网站的服务条款。
- 基于 [MIT](LICENSE) 协议开源。
