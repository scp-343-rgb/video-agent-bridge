(() => {
  if (window.__VIDEO_AGENT_BRIDGE_LOADED__) return;
  window.__VIDEO_AGENT_BRIDGE_LOADED__ = true;

  const isAIStudio = location.hostname.includes("aistudio.google.com");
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
  // DOM Adapters & Real Upload Verification
  // ------------------------------------------------------------------
  function findInputBox() {
    const selectors = isAIStudio
      ? [
          'textarea[aria-label*="Type something"]',
          'textarea[placeholder*="Type"]',
          'ms-autosize-textarea textarea',
          'textarea',
          '[contenteditable="true"]',
        ]
      : [
          'rich-textarea .ql-editor[contenteditable="true"]',
          '.ql-editor[contenteditable="true"]',
          'div[role="textbox"][contenteditable="true"]',
          'textarea',
        ];
    for (const sel of selectors) {
      const el = document.querySelector(sel);
      if (el && el.offsetParent !== null) return el;
    }
    return null;
  }

  function findSendButton() {
    const selectors = isAIStudio
      ? ['button[aria-label="Run"]', 'button.run-button', 'button[type="submit"]']
      : [
          'button.send-button',
          'button[aria-label*="Send"]',
          'button[aria-label*="发送"]',
          'button[mattooltip*="Send"]',
          'button[mattooltip*="发送"]',
        ];
    for (const sel of selectors) {
      const btn = document.querySelector(sel);
      if (btn && !btn.disabled && btn.offsetParent !== null) return btn;
    }
    return null;
  }

  function isGenerating() {
    const stopSelectors = [
      'button[aria-label*="Stop"]',
      'button[aria-label*="停止"]',
      'button.stop-button',
      '.loading-indicator',
    ];
    return stopSelectors.some((sel) => {
      const el = document.querySelector(sel);
      return el && el.offsetParent !== null;
    });
  }

  function countUploadedAttachmentChips() {
    // Count real rendered attachment previews/chips in the input area
    const selectors = isAIStudio
      ? ['ms-prompt-media', '.attachment-preview', '.file-chip']
      : [
          'uploader-file-preview',
          '.file-preview-container img',
          '.image-preview-container',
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
      ? ['ms-chat-turn[data-turn-role="Model"] .turn-content', '.model-prompt-container .text-chunk', 'ms-text-chunk']
      : ['model-response .markdown', 'model-response message-content', '.response-container .markdown', 'message-content .markdown'];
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

  function setInputText(el, text) {
    el.focus();
    if (el.tagName === "TEXTAREA" || el.tagName === "INPUT") {
      const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, "value")?.set;
      if (setter) setter.call(el, text);
      else el.value = text;
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
    } else {
      el.innerHTML = "";
      const p = document.createElement("p");
      p.textContent = text;
      el.appendChild(p);
      el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: text }));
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

    // Verify DOM actually reflects all uploaded attachments and no upload error occurred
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
  // Manual-Confirmation Prepare & Claim Flow (NO blind auto-retry!)
  // ------------------------------------------------------------------
  async function claimAndPrepare(reqMsg) {
    if (state.busy) return;
    state.busy = true;
    state.statusText = `正在向中枢排他领取 #${reqMsg.id} (tab=${TAB_ID})...`;
    renderPanel();

    try {
      const claimRes = await hubApi(`/api/gemini-bridge/claim/${reqMsg.id}`, "POST", { tab_id: TAB_ID });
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

      // Attach & verify ordered files; STOP if any attachment fails!
      if (reqMsg.attachments && reqMsg.attachments.length) {
        state.statusText = `正在按槽位顺序挂载并核验 ${reqMsg.attachments.length} 个指定素材...`;
        renderPanel();
        const attCheck = await attachAndVerifyOrderedFiles(reqMsg.attachments, inputEl);
        if (!attCheck.ok) {
          await hubApi(`/api/gemini-bridge/needs-verification/${reqMsg.id}`, "POST", {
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
    // Prevent closing with a stale pre-existing reply!
    if (nodes.length <= state.baselineCount && text === state.baselineText) {
      await hubApi(`/api/gemini-bridge/needs-verification/${reqMsg.id}`, "POST", {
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
    const res = await hubApi("/api/gemini-bridge/reply", "POST", {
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
    const res = await hubApi("/api/gemini-bridge/deliver-media", "POST", {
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
    await hubApi(`/api/gemini-bridge/needs-verification/${reqMsg.id}`, "POST", {
      tab_id: TAB_ID,
      reason,
    });
    state.statusText = `⚠️ 已将 #${reqMsg.id} 标为待核对（不会自动重试消耗额度）`;
    state.activeRequest = null;
    renderPanel();
    pollHub();
  }

  // ------------------------------------------------------------------
  // Floating Dock UI
  // ------------------------------------------------------------------
  const dock = document.createElement("div");
  dock.id = "vab-dock";
  document.body.appendChild(dock);

  function escapeHtml(s) {
    return String(s ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
  }

  function renderPanel() {
    dock.classList.toggle("vab-collapsed", state.collapsed);
    const pendingCount = state.pending.length;
    const mediaList = state.activeRequest ? detectGeneratedMediaInLatestTurn() : [];

    dock.innerHTML = `
      <div class="vab-header">
        <div class="vab-title">
          <span class="vab-dot ${state.enabled && state.connected ? "online" : ""}"></span>
          <span>Gemini 生成桥 (${TAB_ID})</span>
          ${state.enabled && pendingCount ? `<span class="vab-badge">${pendingCount}</span>` : ""}
        </div>
        <div style="display:flex;gap:5px;">
          <button class="vab-btn ${state.enabled ? "" : "vab-btn-primary"}" id="vab-power" title="一键断开或恢复与本地中枢的联通">${state.enabled ? "断开联通" : "恢复联通"}</button>
          <button class="vab-btn" id="vab-toggle">${state.collapsed ? "展开" : "收起"}</button>
        </div>
      </div>
      <div class="vab-body">
        <div class="vab-row">
          <span style="white-space:nowrap;">项目室</span>
          <select id="vab-room" class="vab-select">
            ${(state.rooms.length ? state.rooms : [{ id: state.roomId, name: state.roomId }])
              .map(
                (r) =>
                  `<option value="${escapeHtml(r.id)}" ${r.id === state.roomId ? "selected" : ""}>${escapeHtml(r.name)} (${escapeHtml(r.id)})</option>`
              )
              .join("")}
          </select>
        </div>

        <div class="vab-status-bar">${escapeHtml(state.statusText)}</div>

        ${
          state.activeRequest
            ? `<div class="vab-card pending">
                <div class="vab-card-head">
                  <strong>🔒 当前标签页已领取 #${state.activeRequest.id}</strong>
                  <span>人工确认模式</span>
                </div>
                <div class="vab-card-text">${escapeHtml(state.activeRequest.content)}</div>
                ${
                  mediaList.length
                    ? `<div style="font-size:11px;color:#86efac;">检测到新生成媒体：${mediaList.map((x) => escapeHtml(x.label)).join("、")}（请下载到项目批准目录后点下方「校验并交付媒体」）</div>`
                    : ""
                }
                <div class="vab-card-actions">
                  <button class="vab-btn vab-btn-primary" id="vab-deliver-media">🎬 校验并交付本地生成媒体</button>
                  <button class="vab-btn" id="vab-submit-text">📝 回传新文字回复</button>
                  <button class="vab-btn" id="vab-mark-verify">⚠️ 标为待核对</button>
                </div>
              </div>`
            : ""
        }

        <div class="vab-section-title">待 @Gemini 处理的队列 (${pendingCount})</div>
        ${
          pendingCount
            ? state.pending
                .map((m) => {
                  const orderedAtts = [...(m.attachments || [])].sort((a, b) => (a.slot_order ?? 0) - (b.slot_order ?? 0));
                  const attHtml = orderedAtts.length
                    ? `<div style="font-size:11px;color:#c084fc;">📎 槽位清单：${orderedAtts
                        .map((a, idx) => `[#${idx + 1}${a.slot_label ? " " + a.slot_label : ""}] ${escapeHtml(a.filename)}`)
                        .join(" → ")}</div>`
                    : "";
                  return `<div class="vab-card pending">
                    <div class="vab-card-head">
                      <strong>@${escapeHtml(m.sender)} → @gemini</strong>
                      <span>#${m.id}</span>
                    </div>
                    <div class="vab-card-text">${escapeHtml(m.content)}</div>
                    ${attHtml}
                    <div class="vab-card-actions">
                      <button class="vab-btn vab-btn-primary" data-prepare-id="${m.id}">1. 排他领取并填入核对（不自动发送）</button>
                    </div>
                  </div>`;
                })
                .join("")
            : `<div style="font-size:11.5px;color:#94a3b8;">当前无待领取队列。人工确认模式不会自动消耗生成额度。</div>`
        }
      </div>
    `;

    dock.querySelector("#vab-power")?.addEventListener("click", async () => {
      state.enabled = !state.enabled;
      chrome.storage.local.set({ bridgeEnabled: state.enabled });
      if (!state.enabled) {
        state.connected = false;
        state.pending = [];
        state.activeRequest = null;
        state.statusText = "已手动断开联通（已停止所有轮询，点击右上角「恢复联通」可重新连接）。";
        if (state.hubToken) {
          await hubApi(
            `/api/gemini-bridge/disconnect?room_id=${encodeURIComponent(state.roomId)}&tab_id=${encodeURIComponent(TAB_ID)}`,
            "POST"
          );
        }
        renderPanel();
      } else {
        state.statusText = "正在重新连接本地多智能体中枢...";
        renderPanel();
        pollHub();
      }
    });
    dock.querySelector("#vab-toggle")?.addEventListener("click", () => {
      state.collapsed = !state.collapsed;
      renderPanel();
    });
    dock.querySelector("#vab-room")?.addEventListener("change", (e) => {
      state.roomId = e.target.value;
      chrome.storage.local.set({ roomId: state.roomId });
      pollHub();
    });
    dock.querySelector("#vab-deliver-media")?.addEventListener("click", () => {
      if (state.activeRequest) submitVerifiedLocalMedia(state.activeRequest);
    });
    dock.querySelector("#vab-submit-text")?.addEventListener("click", () => {
      if (state.activeRequest) submitVerifiedTextReply(state.activeRequest);
    });
    dock.querySelector("#vab-mark-verify")?.addEventListener("click", () => {
      if (state.activeRequest) markNeedsVerification(state.activeRequest);
    });
    dock.querySelectorAll("[data-prepare-id]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const id = Number(btn.getAttribute("data-prepare-id"));
        const m = state.pending.find((x) => x.id === id);
        if (m) claimAndPrepare(m);
      });
    });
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
      `/api/gemini-bridge/pending?room_id=${encodeURIComponent(state.roomId)}&tab_id=${encodeURIComponent(TAB_ID)}&source_url=${encodeURIComponent(location.href)}`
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
