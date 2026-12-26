(() => {
  if (window.__VIDEO_AGENT_BRIDGE_LOADED__) return;
  window.__VIDEO_AGENT_BRIDGE_LOADED__ = true;

  const host = location.hostname.toLowerCase();
  const isAIStudio = host.includes("aistudio.google.com");
  const PLATFORM = (() => {
    if (host.includes("jimeng.jianying.com") || host.includes("dreamina.capcut.com")) {
      return { id: "seedance", title: "Seedance / 即梦桥" };
    }
    if (host.includes("klingai.com")) return { id: "kling", title: "可灵 Kling 桥" };
    if (host.includes("hailuoai.")) return { id: "hailuo", title: "海螺 Hailuo 桥" };
    if (host.includes("vidu.")) return { id: "vidu", title: "Vidu 协作桥" };
    if (host.includes("deepseek.com")) return { id: "deepseek", title: "DeepSeek 协作桥" };
    if (host.includes("qwen.ai")) return { id: "qwen", title: "通义千问协作桥" };
    if (host.includes("kimi.moonshot.cn")) return { id: "kimi", title: "Kimi 协作桥" };
    return { id: "gemini", title: "Gemini 协作桥" };
  })();
  const BRIDGE_API = `/api/web-bridge/${PLATFORM.id}`;
  const TAB_ID = `tab-${(crypto.randomUUID ? crypto.randomUUID() : Math.random().toString(36).slice(2)).slice(0, 8)}`;

  const state = {
    hubUrl: "http://127.0.0.1:8765",
    hubToken: "",
    roomId: "default",
    enabled: true,
    connected: false,
    busy: false,
    collapsed: false,
    rooms: [],
    pending: [],
    activeRequest: null,
    baselineCount: 0,
    baselineText: "",
    statusText: "人工确认模式就绪（请先在扩展弹窗填入本地 Hub 令牌）。",
  };

  // Pure DOM builder — 100% compatible with Google Trusted Types CSP (ZERO innerHTML!)
  function el(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "className") node.className = v;
      else if (k === "text") node.textContent = String(v);
      else if (k === "style" && typeof v === "object") Object.assign(node.style, v);
      else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2).toLowerCase(), v);
      else if (k === "value") node.value = v;
      else if (k === "selected") node.selected = Boolean(v);
      else node.setAttribute(k, String(v));
    }
    const list = Array.isArray(children) ? children : [children];
    for (const ch of list) {
      if (ch === null || ch === undefined || ch === false) continue;
      node.append(typeof ch === "string" ? document.createTextNode(ch) : ch);
    }
    return node;
  }

  function sendBg(msg) {
    return new Promise((resolve) => {
      chrome.runtime.sendMessage(msg, (resp) => {
        if (chrome.runtime.lastError) {
          resolve({ ok: false, error: chrome.runtime.lastError.message });
        } else {
          resolve(resp || { ok: false, error: "empty response" });
        }
      });
    });
  }

  function hubApi(path, method = "GET", body = null) {
    return sendBg({ type: "HUB_FETCH", hubUrl: state.hubUrl, hubToken: state.hubToken, path, method, body });
  }

  function base64ToFile(base64, filename, mimeType) {
    const bin = atob(base64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return new File([bytes], filename, { type: mimeType });
  }

  function sleep(ms) {
    return new Promise((r) => setTimeout(r, ms));
  }

  // ------------------------------------------------------------------
  // DOM Adapters & Real Upload Verification (zero innerHTML!)
  // ------------------------------------------------------------------
  function findInputBox() {
    const selectors = isAIStudio
      ? [
          'textarea[aria-label*="Type something"]',
          'textarea[placeholder*="Type"]',
          "ms-autosize-textarea textarea",
          "textarea",
          '[contenteditable="true"]',
        ]
      : PLATFORM.id === "gemini"
      ? [
          'rich-textarea .ql-editor[contenteditable="true"]',
          '.ql-editor[contenteditable="true"]',
          'div[role="textbox"][contenteditable="true"]',
          "textarea",
        ]
      : [
          "textarea:not([disabled])",
          'div[contenteditable="true"][role="textbox"]',
          'div[contenteditable="true"]',
          'input[type="text"]',
        ];
    for (const sel of selectors) {
      const box = document.querySelector(sel);
      if (box && box.offsetParent !== null) return box;
    }
    return null;
  }

  function countUploadedAttachmentChips() {
    const selectors = isAIStudio
      ? ["ms-prompt-media", ".attachment-preview", ".file-chip"]
      : [
          "uploader-file-preview",
          ".file-preview-container img",
          ".image-preview-container",
          '[data-test-id="uploaded-file"]',
          '.input-area-container img[src^="blob:"]',
          '.input-area-container img[src^="data:"]',
        ];
    let maxCount = 0;
    for (const sel of selectors) {
      const n = document.querySelectorAll(sel).length;
      if (n > maxCount) maxCount = n;
    }
    return maxCount;
  }

  function hasUploadInProgressOrError() {
    const spinners = document.querySelectorAll(
      'uploader-file-preview mat-progress-spinner, .upload-progress, [aria-label*="Uploading"], [aria-label*="正在上传"]'
    );
    if (spinners.length > 0) return { busy: true, error: "" };
    const errs = document.querySelectorAll('[role="alert"], .upload-error');
    for (const e of errs) {
      const t = (e.innerText || "").trim();
      if (t && /fail|error|失败|无法上传/i.test(t)) return { busy: false, error: t };
    }
    return { busy: false, error: "" };
  }

  function getModelResponses() {
    const selectors = isAIStudio
      ? ['ms-chat-turn[data-turn-role="Model"] .turn-content', ".model-prompt-container .text-chunk", "ms-text-chunk"]
      : PLATFORM.id === "gemini"
      ? ["model-response .markdown", "model-response message-content", ".response-container .markdown", "message-content .markdown"]
      : [".ds-markdown", ".markdown-body", ".chat-message-assistant", ".markdown", "article"];
    for (const sel of selectors) {
      const nodes = Array.from(document.querySelectorAll(sel));
      if (nodes.length) return nodes;
    }
    return [];
  }

  function getLatestModelNode() {
    const nodes = getModelResponses();
    return nodes.length ? nodes[nodes.length - 1] : null;
  }

  function getLatestModelText() {
    const node = getLatestModelNode();
    return node ? (node.innerText || node.textContent || "").trim() : "";
  }

  function detectGeneratedMediaInLatestTurn() {
    const container = getLatestModelNode()?.closest("model-response, ms-chat-turn, .response-container") || getLatestModelNode();
    if (!container) return [];
    const items = [];
    container.querySelectorAll("video").forEach((v, i) => {
      const src = v.currentSrc || v.src || v.querySelector("source")?.src || "";
      if (src) items.push({ kind: "video", src, label: `生成视频 #${i + 1}` });
    });
    container.querySelectorAll("img").forEach((img, i) => {
      const src = img.currentSrc || img.src || "";
      if (src && (img.naturalWidth >= 200 || img.width >= 200)) {
        items.push({ kind: "image", src, label: `生成图片 #${i + 1} (${img.naturalWidth || img.width}x${img.naturalHeight || img.height})` });
      }
    });
    return items;
  }

  function setInputText(box, text) {
    box.focus();
    if (box.tagName === "TEXTAREA" || box.tagName === "INPUT") {
      const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, "value")?.set;
      if (setter) setter.call(box, text);
      else box.value = text;
      box.dispatchEvent(new Event("input", { bubbles: true }));
      box.dispatchEvent(new Event("change", { bubbles: true }));
    } else {
      // Trusted-Types-safe replacement for contenteditable (NO innerHTML!)
      const p = document.createElement("p");
      p.textContent = text;
      box.replaceChildren(p);
      box.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: text }));
    }
  }

  async function attachAndVerifyOrderedFiles(attachments, inputEl) {
    if (!attachments || !attachments.length) return { ok: true, count: 0 };
    const ordered = [...attachments].sort((a, b) => (a.slot_order ?? 0) - (b.slot_order ?? 0));
    const beforeChips = countUploadedAttachmentChips();

    for (let i = 0; i < ordered.length; i++) {
      const att = ordered[i];
      if (!att.exists) {
        return { ok: false, error: `第 ${i + 1} 个槽位文件缺失：${att.filename}` };
      }
      const res = await sendBg({
        type: "HUB_FETCH_FILE",
        hubUrl: state.hubUrl,
        hubToken: state.hubToken,
        urlPath: att.url,
        filename: att.filename,
        mimeType: att.mime_type,
      });
      if (!res.ok || !res.base64) {
        return { ok: false, error: `拉取附件失败（${att.filename}）：${res.error || res.status}` };
      }
      const file = base64ToFile(res.base64, res.filename, res.mimeType);
      const dt = new DataTransfer();
      dt.items.add(file);

      const fileInput = document.querySelector('input[type="file"]');
      let dispatched = false;
      if (fileInput) {
        try {
          fileInput.files = dt.files;
          fileInput.dispatchEvent(new Event("change", { bubbles: true }));
          dispatched = true;
        } catch {}
      }
      if (!dispatched) {
        try {
          const pasteEvent = new ClipboardEvent("paste", { bubbles: true, cancelable: true, clipboardData: dt });
          inputEl.focus();
          inputEl.dispatchEvent(pasteEvent);
          dispatched = true;
        } catch {}
      }
      if (!dispatched) {
        return { ok: false, error: `无法向页面注入文件：${att.filename}` };
      }
      await sleep(900);
    }

    const waitDeadline = Date.now() + 8000;
    while (Date.now() < waitDeadline) {
      const st = hasUploadInProgressOrError();
      if (st.error) return { ok: false, error: `页面提示上传失败：${st.error}` };
      const afterChips = countUploadedAttachmentChips();
      if (!st.busy && afterChips >= beforeChips + ordered.length) {
        return { ok: true, count: ordered.length };
      }
      await sleep(500);
    }
    return {
      ok: false,
      error: `未核验到全部 ${ordered.length} 个附件已成功挂载到页面槽位（已停止自动发送，请人工核对首/尾帧顺序后手动点击发送）。`,
    };
  }

  // ------------------------------------------------------------------
  // Manual-Confirmation Prepare & Claim Flow
  // ------------------------------------------------------------------
  async function claimAndPrepare(reqMsg) {
    if (state.busy) return;
    state.busy = true;
    state.statusText = `正在向中枢排他领取 #${reqMsg.id} (${TAB_ID})...`;
    renderPanel();

    try {
      const claimRes = await hubApi(`${BRIDGE_API}/claim/${reqMsg.id}`, "POST", { tab_id: TAB_ID });
      if (!claimRes.ok) {
        state.statusText =
          claimRes.status === 409
            ? `⛔ 消息 #${reqMsg.id} 已被其他标签页领取，本页不重复执行。`
            : `领取失败：${claimRes.data?.detail || claimRes.error || claimRes.status}`;
        return;
      }

      state.activeRequest = reqMsg;
      state.baselineCount = getModelResponses().length;
      state.baselineText = getLatestModelText();

      const inputEl = findInputBox();
      if (!inputEl) {
        state.statusText = `已领取 #${reqMsg.id}，但未找到输入框（已复制到剪贴板，请人工核对粘贴）。`;
        try { await navigator.clipboard.writeText(reqMsg.content); } catch {}
        return;
      }

      if (reqMsg.attachments && reqMsg.attachments.length) {
        state.statusText = `正在按槽位顺序挂载并核验 ${reqMsg.attachments.length} 个指定素材...`;
        renderPanel();
        const attCheck = await attachAndVerifyOrderedFiles(reqMsg.attachments, inputEl);
        if (!attCheck.ok) {
          await hubApi(`${BRIDGE_API}/needs-verification/${reqMsg.id}`, "POST", {
            tab_id: TAB_ID,
            reason: attCheck.error,
          });
          state.statusText = `🛑 ${attCheck.error}（已标为待核对，未点击发送）`;
          return;
        }
      }

      setInputText(inputEl, reqMsg.content);
      state.statusText = `✅ 已领取 #${reqMsg.id} 并填入提示词与素材。请人工核对首/尾帧槽位、顺序与额度后，手动点击 Gemini 发送按钮！`;
    } finally {
      state.busy = false;
      renderPanel();
      pollHub();
    }
  }

  async function submitVerifiedTextReply(reqMsg) {
    const nodes = getModelResponses();
    const text = getLatestModelText();
    if (nodes.length <= state.baselineCount && text === state.baselineText) {
      await hubApi(`${BRIDGE_API}/needs-verification/${reqMsg.id}`, "POST", {
        tab_id: TAB_ID,
        reason: "未检测到新的 Gemini 回复（禁止使用旧回复结单）",
      });
      state.statusText = `🛑 未检测到新回复，已将 #${reqMsg.id} 标为「待核对」，禁止用旧回复结单。`;
      renderPanel();
      return;
    }
    if (!text) {
      state.statusText = "最新回复为空，无法提交文字回执。";
      renderPanel();
      return;
    }
    const res = await hubApi(`${BRIDGE_API}/reply`, "POST", {
      room_id: reqMsg.room_id,
      reply_to: reqMsg.id,
      tab_id: TAB_ID,
      content: text,
      source_url: location.href,
    });
    if (res.ok) {
      state.statusText = `✅ 已回传 #${reqMsg.id} 的文字回执`;
      state.activeRequest = null;
    } else {
      state.statusText = `回传失败：${res.data?.detail || res.error || res.status}`;
    }
    renderPanel();
    pollHub();
  }

  async function submitVerifiedLocalMedia(reqMsg) {
    const filePath = prompt(
      "请输入已保存至项目批准目录的生成图片或视频绝对路径（服务端将执行 PIL/FFmpeg 解码与哈希校验，通过后才标记交付）："
    );
    if (!filePath || !filePath.trim()) return;
    state.statusText = "正在执行本地媒体解码校验与入库...";
    renderPanel();
    const res = await hubApi(`${BRIDGE_API}/deliver-media`, "POST", {
      room_id: reqMsg.room_id,
      reply_to: reqMsg.id,
      task_id: reqMsg.task_id,
      tab_id: TAB_ID,
      file_path: filePath.trim(),
    });
    if (res.ok) {
      state.statusText = `✅ 媒体解码校验通过并已交付入库（#${reqMsg.id}）`;
      state.activeRequest = null;
    } else {
      state.statusText = `🛑 媒体校验未通过（已标待核对）：${res.data?.detail || res.error || res.status}`;
    }
    renderPanel();
    pollHub();
  }

  async function markNeedsVerification(reqMsg) {
    const reason = prompt("请输入待核对原因（如：生成超时、画面异常、需人工复查）：", "生成超时待核对");
    if (!reason) return;
    await hubApi(`${BRIDGE_API}/needs-verification/${reqMsg.id}`, "POST", {
      tab_id: TAB_ID,
      reason,
    });
    state.statusText = `⚠️ 已将 #${reqMsg.id} 标为待核对（不会自动重试消耗额度）`;
    state.activeRequest = null;
    renderPanel();
    pollHub();
  }

  async function toggleBridgeConnection() {
    state.enabled = !state.enabled;
    chrome.storage.local.set({ bridgeEnabled: state.enabled });
    if (!state.enabled) {
      state.connected = false;
      state.pending = [];
      state.activeRequest = null;
      state.statusText = "已手动断开联通（已停止所有轮询，点击「恢复联通」可重连）。";
      if (state.hubToken) {
        await hubApi(
          `${BRIDGE_API}/disconnect?room_id=${encodeURIComponent(state.roomId)}&tab_id=${encodeURIComponent(TAB_ID)}`,
          "POST"
        );
      }
      renderPanel();
    } else {
      state.statusText = "正在重新连接本地多智能体中枢...";
      renderPanel();
      pollHub();
    }
  }

  // ------------------------------------------------------------------
  // Floating Dock UI (Pure DOM — Zero innerHTML!)
  // ------------------------------------------------------------------
  const dock = document.createElement("div");
  dock.id = "vab-dock";
  (document.body || document.documentElement).appendChild(dock);

  function renderPanel() {
    dock.classList.toggle("vab-collapsed", state.collapsed);
    const pendingCount = state.pending.length;
    const mediaList = state.activeRequest ? detectGeneratedMediaInLatestTurn() : [];

    // Header
    const header = el("div", { className: "vab-header" }, [
      el("div", { className: "vab-title" }, [
        el("span", { className: `vab-dot ${state.enabled && state.connected ? "online" : ""}` }),
        el("span", { text: PLATFORM.title }),
        state.enabled && pendingCount ? el("span", { className: "vab-badge", text: String(pendingCount) }) : null,
      ]),
      el("div", { className: "vab-header-btns" }, [
        el("button", {
          className: `vab-btn ${state.enabled ? "vab-btn-danger" : "vab-btn-primary"}`,
          text: state.enabled ? "断开联通" : "恢复联通",
          title: "一键断开或恢复与本地中枢的联通",
          onClick: toggleBridgeConnection,
        }),
        el("button", {
          className: "vab-btn",
          text: state.collapsed ? "展开" : "收起",
          onClick: () => {
            state.collapsed = !state.collapsed;
            renderPanel();
          },
        }),
      ]),
    ]);

    // Body
    const roomList = state.rooms.length ? state.rooms : [{ id: state.roomId, name: state.roomId }];
    const roomSelect = el(
      "select",
      {
        className: "vab-select",
        onChange: (e) => {
          state.roomId = e.target.value;
          chrome.storage.local.set({ roomId: state.roomId });
          pollHub();
        },
      },
      roomList.map((r) =>
        el("option", {
          value: r.id,
          selected: r.id === state.roomId,
          text: `${r.name} (${r.id})`,
        })
      )
    );

    const bodyChildren = [
      el("div", { className: "vab-row" }, [
        el("span", { text: `项目室 · ${TAB_ID}`, style: { whiteSpace: "nowrap", color: "#94a3b8" } }),
        roomSelect,
      ]),
      el("div", { className: "vab-status-bar", text: state.statusText }),
    ];

    if (state.activeRequest) {
      const req = state.activeRequest;
      bodyChildren.push(
        el("div", { className: "vab-card pending" }, [
          el("div", { className: "vab-card-head" }, [
            el("strong", { text: `🔒 已领取 #${req.id}` }),
            el("span", { text: "人工确认模式" }),
          ]),
          el("div", { className: "vab-card-text", text: req.content }),
          mediaList.length
            ? el("div", {
                style: { fontSize: "11px", color: "#86efac" },
                text: `检测到新生成媒体：${mediaList.map((x) => x.label).join("、")}（请保存到批准目录后点下方校验交付）`,
              })
            : null,
          el("div", { className: "vab-card-actions" }, [
            el("button", {
              className: "vab-btn vab-btn-primary",
              text: "🎬 校验并交付本地生成媒体",
              onClick: () => submitVerifiedLocalMedia(req),
            }),
            el("button", {
              className: "vab-btn",
              text: "📝 回传新文字回复",
              onClick: () => submitVerifiedTextReply(req),
            }),
            el("button", {
              className: "vab-btn",
              text: "⚠️ 标为待核对",
              onClick: () => markNeedsVerification(req),
            }),
          ]),
        ])
      );
    }

    bodyChildren.push(el("div", { className: "vab-section-title", text: `待 @${PLATFORM.id} 处理的队列 (${pendingCount})` }));

    if (pendingCount > 0) {
      for (const m of state.pending) {
        const orderedAtts = [...(m.attachments || [])].sort((a, b) => (a.slot_order ?? 0) - (b.slot_order ?? 0));
        bodyChildren.push(
          el("div", { className: "vab-card pending" }, [
            el("div", { className: "vab-card-head" }, [
              el("strong", { text: `@${m.sender} → @${PLATFORM.id}` }),
              el("span", { text: `#${m.id}` }),
            ]),
            el("div", { className: "vab-card-text", text: m.content }),
            orderedAtts.length
              ? el("div", {
                  style: { fontSize: "11px", color: "#c084fc" },
                  text: `📎 槽位清单：${orderedAtts.map((a, idx) => `[#${idx + 1}${a.slot_label ? " " + a.slot_label : ""}] ${a.filename}`).join(" → ")}`,
                })
              : null,
            el("div", { className: "vab-card-actions" }, [
              el("button", {
                className: "vab-btn vab-btn-primary",
                text: "1. 排他领取并填入核对（不自动发送）",
                onClick: () => claimAndPrepare(m),
              }),
            ]),
          ])
        );
      }
    } else {
      bodyChildren.push(
        el("div", {
          style: { fontSize: "11.5px", color: "#94a3b8" },
          text: state.enabled
            ? "当前无待领取队列。人工确认模式不会自动消耗生成额度。"
            : "联通已关闭，不会向本地中枢发送任何请求。",
        })
      );
    }

    const body = el("div", { className: "vab-body" }, bodyChildren);
    dock.replaceChildren(header, body);
  }

  async function pollHub() {
    if (!state.enabled) {
      state.connected = false;
      return;
    }
    if (!state.hubToken) {
      state.connected = false;
      state.statusText = "请点击浏览器扩展图标，填入本地 data/.hub_token 鉴权令牌后再连接。";
      renderPanel();
      return;
    }
    const res = await hubApi(
      `${BRIDGE_API}/pending?room_id=${encodeURIComponent(state.roomId)}&tab_id=${encodeURIComponent(TAB_ID)}&source_url=${encodeURIComponent(location.href)}`
    );
    if (!res.ok) {
      state.connected = false;
      state.statusText =
        res.status === 401
          ? "鉴权失败（401）：请核对扩展弹窗中的 Hub 令牌。"
          : `未连接到本地中枢 (${state.hubUrl})（纯桌面协作时无需启动网页服务）。`;
      renderPanel();
      return;
    }
    state.connected = true;
    state.rooms = res.data.rooms || [];
    state.pending = res.data.pending || [];
    if (!state.busy && !state.activeRequest && state.statusText.includes("未连接")) {
      state.statusText = "已连接到本地中枢（人工确认模式：需核对槽位后手动发送）。";
    }
    renderPanel();
  }

  chrome.storage.onChanged.addListener((changes, area) => {
    if (area !== "local") return;
    if (changes.bridgeEnabled) {
      state.enabled = Boolean(changes.bridgeEnabled.newValue);
      if (!state.enabled) {
        state.connected = false;
        state.pending = [];
        state.statusText = "已手动断开联通（已停止所有轮询）。";
      } else {
        pollHub();
      }
      renderPanel();
    }
  });

  chrome.storage.local.get(
    { hubUrl: "http://127.0.0.1:8765", hubToken: "", roomId: "default", bridgeEnabled: true },
    (cfg) => {
      state.hubUrl = cfg.hubUrl || "http://127.0.0.1:8765";
      state.hubToken = cfg.hubToken || "";
      state.roomId = cfg.roomId || "default";
      state.enabled = cfg.bridgeEnabled !== false;
      if (!state.enabled) {
        state.statusText = "当前处于断开联通状态（点击右上角「恢复联通」即可重连）。";
      }
      renderPanel();
      pollHub();
      setInterval(pollHub, 3000);
    }
  );
})();
