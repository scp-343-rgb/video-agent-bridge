# 国产 AI 生图/生视频与大模型接入说明（China Models Pack）

`Video Agent Bridge v0.4.0` 原生支持国内主流 AI 视频/图像生成平台与国产大模型，均提供 **网页伴侣人工确认模式**（零 API 费用、单标签页排他领取、一键断开联通）与 **显式二次确认 API 模式**（默认关闭，调用 `mode="api"` 时先返回费用/文件预览清单，确认后传 `confirm_external=true` 才外发）。

## 1. 支持的国产 AI 生图 / 生视频平台

| 平台 | Agent ID（别名） | 网页扩展支持 | API 直连支持 |
| :--- | :--- | :--- | :--- |
| **Seedance / 即梦 / Seedream** | `seedance` (`jimeng`, `dreamina`, `seedream`, `即梦`) | `jimeng.jianying.com`、`dreamina.capcut.com` | 火山方舟 Ark (`ARK_API_KEY` + `SEEDANCE_MODEL`，支持首/尾帧图片) |
| **可灵 Kling** | `kling` (`klingai`, `keling`, `可灵`) | `app.klingai.com`、`klingai.com` | 可通过网页伴侣或配合可灵 MCP 使用 |
| **海螺 Hailuo (MiniMax)** | `hailuo` (`minimax`, `海螺`) | `hailuoai.com`、`hailuoai.video` | 网页伴侣人工确认 |
| **Vidu** | `vidu` | `www.vidu.cn`、`www.vidu.com` | 网页伴侣人工确认 |

> 生成视频或图片后，均支持通过 `bridge_deliver_media` / 网页端「校验并交付本地生成媒体」执行 **Pillow / FFmpeg 首帧解码 + SHA-256 校验**，通过后才标记任务交付。

## 2. 支持的国产大模型（OpenAI 兼容 API + 网页伴侣）

| 模型 | Agent ID（别名） | 环境变量（API Key / Model） | 网页扩展支持 |
| :--- | :--- | :--- | :--- |
| **DeepSeek (V3 / R1)** | `deepseek` (`ds`, `deepseek-r1`, `deepseek-v3`) | `DEEPSEEK_API_KEY` / `DEEPSEEK_MODEL`（默认 `deepseek-chat`） | `chat.deepseek.com` |
| **通义千问 Qwen** | `qwen` (`tongyi`, `千问`, `通义千问`) | `DASHSCOPE_API_KEY` / `QWEN_MODEL`（默认 `qwen-plus`） | `chat.qwen.ai` |
| **豆包 Doubao** | `doubao` (`豆包`) | `ARK_API_KEY` / `DOUBAO_MODEL` | 本地房间 / API |
| **Kimi (Moonshot)** | `kimi` (`moonshot`) | `MOONSHOT_API_KEY` / `KIMI_MODEL` | `kimi.moonshot.cn` |
| **智谱 GLM** | `glm` (`zhipu`, `智谱`) | `ZHIPU_API_KEY` / `GLM_MODEL` | 本地房间 / API |

完整环境变量模板见 [`.env.example`](.env.example)。

## 3. 使用示例

- **在 Codex / Antigravity / Claude 中派发给即梦 Seedance（网页人工确认模式）**：
  ```json
  {
    "room_id": "short-ep01",
    "to": "seedance",
    "message": "镜头 S01-03：雨夜赛博街角缓慢推进，保持角色蓝黑色风衣一致，5秒 16:9",
    "attachments": [
      {"path": "/approved/s01_03_first.png", "slot": "first_frame", "order": 0},
      {"path": "/approved/s01_03_last.png", "slot": "last_frame", "order": 1}
    ],
    "mode": "room"
  }
  ```
- **显式调用 DeepSeek API 润色分镜（强制二次确认）**：
  1. 先调用 `bridge_ask_agent(to="deepseek", mode="api", message="...")` → 返回目标服务与文件清单预览（`status: "confirmation_required"`）；
  2. 用户确认后再以 `confirm_external=true` 调用，结果自动入库并同步到项目房间。
