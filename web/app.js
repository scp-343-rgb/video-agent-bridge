function initToken() {
  if (location.hash.startsWith("#token=")) {
    const t = decodeURIComponent(location.hash.slice("#token=".length)).trim();
    if (t) localStorage.setItem("vab_hub_token", t);
    history.replaceState(null, "", location.pathname + location.search);
  }
  return localStorage.getItem("vab_hub_token") || "";
}

const state = {
  token: initToken(),
  roomId: new URLSearchParams(location.search).get("room") || "default",
  activeRoom: null,
  rooms: [],
  agents: [],
  messages: [],
  artifacts: [],
  tasks: [],
  selectedArtifactKey: null,
  taskFilter: "all",
  sse: null,
};

const $ = (id) => document.getElementById(id);

function showToast(text) {
  const el = $("toast");
  el.textContent = text;
  el.classList.add("show");
  setTimeout(() => el.classList.remove("show"), 2800);
}

function escapeHtml(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function formatTime(iso) {
  if (!iso) return "";
  try {
    return new Date(iso).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  } catch {
    return iso;
  }
}

function promptForToken() {
  const val = prompt("请输入本地 Hub 鉴权令牌（位于项目目录 data/.hub_token）：", state.token);
  if (val && val.trim()) {
    state.token = val.trim();
    localStorage.setItem("vab_hub_token", state.token);
    loadOverview();
    connectSSE();
  }
}

async function api(path, opts = {}) {
  if (!state.token) {
    promptForToken();
    if (!state.token) throw new Error("未设置本地访问令牌");
  }
  const res = await fetch(path, {
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${state.token}`,
    },
    ...opts,
  });
  if (res.status === 401) {
    $("sseBadge").textContent = "令牌无效";
    $("sseBadge").classList.add("offline");
    throw new Error("令牌无效（请点击右上角 🔑 令牌 更新）");
  }
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const j = await res.json();
      if (j.detail) msg = j.detail;
    } catch {}
    throw new Error(msg);
  }
  return res.json();
}

async function loadOverview() {
  try {
    const data = await api(`/api/overview?room_id=${encodeURIComponent(state.roomId)}`);
    state.activeRoom = data.active_room;
    state.rooms = data.rooms || [];
    state.agents = data.agents || [];
    state.messages = data.messages || [];
    state.artifacts = data.artifacts || [];
    state.tasks = data.tasks || [];
    renderAll();
  } catch (err) {
    showToast(err.message);
  }
}

function renderAll() {
  renderRooms();
  renderPresence();
  renderRoomMeta();
  renderTasks();
  renderChat();
  renderArtifacts();
}

function renderRooms() {
  const sel = $("roomSelect");
  sel.innerHTML = state.rooms
    .map((r) => `<option value="${escapeHtml(r.id)}" ${r.id === state.roomId ? "selected" : ""}>${escapeHtml(r.name)} (${escapeHtml(r.id)})</option>`)
    .join("");
}

function renderRoomMeta() {
  const r = state.activeRoom;
  if (!r) return;
  const roots = (r.allowed_roots || []).length ? r.allowed_roots.join("; ") : "未配置（禁止本地文件注册）";
  $("roomMetaBar").innerHTML = `📁 批准目录：<code>${escapeHtml(roots)}</code>`;
}

function renderPresence() {
  const core = [
    { agent_id: "codex", display_name: "Codex" },
    { agent_id: "antigravity", display_name: "Antigravity" },
    { agent_id: "gemini", display_name: "Gemini" },
  ];
  const byId = Object.fromEntries(state.agents.map((a) => [a.agent_id, a]));
  const seen = new Set(core.map((c) => c.agent_id));
  const extras = state.agents
    .filter((a) => !seen.has(a.agent_id) && a.agent_id !== "user")
    .map((a) => ({ agent_id: a.agent_id, display_name: a.display_name || a.agent_id }));
  const items = [...core, ...extras];
  $("presenceBar").innerHTML = items
    .map((d) => {
      const a = byId[d.agent_id];
      const eff = a?.effective_state || "offline";
      const label = eff === "listening" ? "监听中" : eff === "connected" ? "已连接" : "离线/排队";
      return `<div class="agent-pill ${eff}" title="${escapeHtml(a?.role || "")} · ${escapeHtml(a?.transport || "未连接")}">
        <span class="dot"></span>
        <span>${escapeHtml(d.display_name)} · ${label}</span>
      </div>`;
    })
    .join("");
}

function renderAttachments(atts) {
  if (!atts || !atts.length) return "";
  const tok = encodeURIComponent(state.token);
  return `<div class="msg-atts">${atts
    .map((a) => {
      const mime = a.mime_type || "";
      const url = `${a.url}?token=${tok}`;
      let preview = "";
      if (a.exists && mime.startsWith("image/")) {
        preview = `<a href="${escapeHtml(url)}" target="_blank"><img src="${escapeHtml(url)}" alt="${escapeHtml(a.filename)}" /></a>`;
      } else if (a.exists && mime.startsWith("video/")) {
        preview = `<video src="${escapeHtml(url)}" controls preload="metadata"></video>`;
      }
      const slotTag = a.slot_label ? `[${a.slot_label}] ` : "";
      const verTag = a.verified ? "✅" : a.exists ? "📎" : "⚠️";
      return `<div class="att-thumb" title="${escapeHtml(a.file_path)}">
        ${preview}
        <div class="att-label">${verTag} ${escapeHtml(slotTag + a.filename)}</div>
      </div>`;
    })
    .join("")}</div>`;
}

const MSG_STATUS_LABELS = {
  queued: "已入库排队",
  pending: "已入库排队",
  claimed: "已领取",
  processing: "已领取",
  answered: "已回执",
  needs_verification: "待核对",
};

function renderChat() {
  const feed = $("chatFeed");
  if (!state.messages.length) {
    feed.innerHTML = `<div class="empty-state">房间暂无消息。</div>`;
    return;
  }
  const shouldScroll = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 120;
  feed.innerHTML = state.messages
    .map((m) => {
      const recips = (m.recipients || ["all"]).map((r) => `@${r}`).join(" ");
      const stLabel = MSG_STATUS_LABELS[m.status] || "";
      const statusPill = stLabel ? `<span class="status-badge status-${escapeHtml(m.status)}">${escapeHtml(stLabel)}</span>` : "";
      const claimInfo = m.claimed_by ? `<span class="msg-time">领取者: ${escapeHtml(m.claimed_by)}</span>` : "";
      const replyRef = m.reply_to ? `<span class="msg-time">回执 #${m.reply_to}</span>` : "";
      return `<div class="msg-card ${escapeHtml(m.status)}">
        <div class="msg-head">
          <div class="msg-who">
            <span class="sender-tag sender-${escapeHtml(m.sender)}">${escapeHtml(m.sender)}</span>
            <span class="msg-time">→ ${escapeHtml(recips)}</span>
            ${replyRef}
            ${statusPill}
            ${claimInfo}
          </div>
          <span class="msg-time">#${m.id} · ${formatTime(m.created_at)}</span>
        </div>
        <div class="msg-body">${escapeHtml(m.content)}</div>
        ${renderAttachments(m.attachments)}
      </div>`;
    })
    .join("");
  if (shouldScroll) feed.scrollTop = feed.scrollHeight;
}

function renderTasks() {
  const list = $("taskList");
  const filtered = state.tasks.filter((t) => state.taskFilter === "all" || t.stage === state.taskFilter);
  if (!filtered.length) {
    list.innerHTML = `<div class="empty-state">当前筛选下暂无任务</div>`;
    return;
  }
  list.innerHTML = filtered
    .map(
      (t) => `<div class="task-card">
        <div class="task-top">
          <div class="task-title">#${t.id} ${escapeHtml(t.title)}</div>
          <span class="status-badge status-${escapeHtml(t.status)}">${escapeHtml(t.status)}</span>
        </div>
        <div class="task-meta">
          <span>👤 ${escapeHtml(t.assignee)}</span>
          <span>🎞️ ${escapeHtml(t.stage)}</span>
          ${t.claimed_by ? `<span>🔒 ${escapeHtml(t.claimed_by)}</span>` : ""}
          ${t.shot_ref ? `<span>🎥 ${escapeHtml(t.shot_ref)}</span>` : ""}
        </div>
        ${t.description ? `<div class="task-desc">${escapeHtml(t.description)}</div>` : ""}
        ${t.result_summary ? `<div class="task-desc"><strong>交付：</strong>${escapeHtml(t.result_summary)}</div>` : ""}
        ${t.review_feedback ? `<div class="task-feedback"><strong>意见/核对：</strong>${escapeHtml(t.review_feedback)}</div>` : ""}
        ${renderAttachments(t.attachments)}
        <div class="task-actions">
          ${t.status !== "done" ? `<button class="btn btn-small" onclick="quickTaskStatus(${t.id}, 'done')">✅ 定稿</button>` : ""}
          ${t.status !== "changes_requested" ? `<button class="btn btn-small" onclick="rejectTask(${t.id})">🔁 返工</button>` : ""}
        </div>
      </div>`
    )
    .join("");
}

function renderArtifacts() {
  const tabs = $("artifactTabs");
  const viewer = $("artifactViewer");
  if (!state.artifacts.length) {
    tabs.innerHTML = "";
    viewer.innerHTML = `<div class="empty-state">暂无共享文档。</div>`;
    return;
  }
  if (!state.selectedArtifactKey || !state.artifacts.some((a) => a.key === state.selectedArtifactKey)) {
    state.selectedArtifactKey = state.artifacts[0].key;
  }
  tabs.innerHTML = state.artifacts
    .map(
      (a) =>
        `<button class="chip ${a.key === state.selectedArtifactKey ? "active" : ""}" onclick="selectArtifact('${escapeHtml(a.key)}')">${escapeHtml(a.title)} v${a.version}</button>`
    )
    .join("");
  const current = state.artifacts.find((a) => a.key === state.selectedArtifactKey);
  if (!current) return;
  viewer.innerHTML = `
    <div class="art-meta">
      <span>key: <code>${escapeHtml(current.key)}</code> · 更新者: <strong>${escapeHtml(current.updated_by)}</strong> · v${current.version}</span>
      <button class="btn btn-small" onclick="editCurrentArtifact()">编辑</button>
    </div>
    <div class="art-content">${escapeHtml(current.content)}</div>
    ${renderAttachments(current.attachments)}
  `;
}

window.selectArtifact = (key) => { state.selectedArtifactKey = key; renderArtifacts(); };
window.editCurrentArtifact = () => {
  const current = state.artifacts.find((a) => a.key === state.selectedArtifactKey);
  if (!current) return;
  $("inArtKey").value = current.key;
  $("inArtTitle").value = current.title;
  $("inArtContent").value = current.content;
  $("modalArtifact").showModal();
};
window.quickTaskStatus = async (taskId, status) => {
  await api(`/api/tasks/${taskId}`, { method: "PATCH", body: JSON.stringify({ status }) });
  showToast(`任务 #${taskId} 已更新为 ${status}`);
  loadOverview();
};
window.rejectTask = async (taskId) => {
  const fb = prompt("请输入返工或审片修改意见：");
  if (!fb) return;
  await api(`/api/tasks/${taskId}`, {
    method: "PATCH",
    body: JSON.stringify({ status: "changes_requested", review_feedback: fb }),
  });
  showToast(`任务 #${taskId} 已标记返工`);
  loadOverview();
};

function connectSSE() {
  if (state.sse) state.sse.close();
  if (!state.token) return;
  const badge = $("sseBadge");
  const es = new EventSource(`/api/events?room_id=${encodeURIComponent(state.roomId)}&token=${encodeURIComponent(state.token)}`);
  state.sse = es;
  es.onopen = () => { badge.textContent = "实时同步中"; badge.classList.remove("offline"); };
  es.onerror = () => { badge.textContent = "重连中..."; badge.classList.add("offline"); };
  ["message_created", "message_updated", "artifact_updated", "task_created", "task_updated", "room_updated", "agent_heartbeat"].forEach((evt) => {
    es.addEventListener(evt, () => loadOverview());
  });
}

$("btnSetToken").addEventListener("click", promptForToken);
$("roomSelect").addEventListener("change", (e) => {
  state.roomId = e.target.value;
  state.selectedArtifactKey = null;
  history.replaceState(null, "", `/?room=${encodeURIComponent(state.roomId)}`);
  loadOverview();
  connectSSE();
});
$("taskFilters").addEventListener("click", (e) => {
  const btn = e.target.closest(".chip");
  if (!btn) return;
  document.querySelectorAll("#taskFilters .chip").forEach((c) => c.classList.remove("active"));
  btn.classList.add("active");
  state.taskFilter = btn.dataset.filter;
  renderTasks();
});
$("chatForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const content = $("msgInput").value.trim();
  if (!content) return;
  await api(`/api/rooms/${encodeURIComponent(state.roomId)}/messages`, {
    method: "POST",
    body: JSON.stringify({
      content,
      recipients: [$("msgTarget").value],
      kind: $("msgKind").value,
    }),
  });
  $("msgInput").value = "";
  loadOverview();
});
$("msgInput").addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key === "Enter") $("chatForm").requestSubmit();
});
$("btnCopyCodexPrompt").addEventListener("click", async () => {
  const txt = `请使用 video_agent_bridge 连接房间 "${state.roomId}"，先调用 bridge_status 和 bridge_read_messages(unread_only=true) 补读未确认消息与回执，再用 bridge_wait_for_messages 持续监听。`;
  await navigator.clipboard.writeText(txt);
  showToast("已复制 Codex 补读与监听指令！");
});
$("btnNewRoom").addEventListener("click", () => $("modalRoom").showModal());
$("btnNewTask").addEventListener("click", () => $("modalTask").showModal());
$("btnNewArtifact").addEventListener("click", () => {
  $("inArtKey").value = "";
  $("inArtTitle").value = "";
  $("inArtContent").value = "";
  $("modalArtifact").showModal();
});
$("formRoom").addEventListener("submit", async (e) => {
  e.preventDefault();
  const room_id = $("inRoomId").value.trim();
  const roots = $("inRoomDir").value.split(";").map((s) => s.trim()).filter(Boolean);
  await api("/api/rooms", {
    method: "POST",
    body: JSON.stringify({
      room_id,
      name: $("inRoomName").value.trim(),
      workspace_dir: roots[0] || "",
      allowed_roots: roots,
      description: $("inRoomDesc").value.trim(),
    }),
  });
  state.roomId = room_id;
  $("modalRoom").close();
  showToast(`项目室 ${room_id} 已创建`);
  loadOverview();
  connectSSE();
});
$("formTask").addEventListener("submit", async (e) => {
  e.preventDefault();
  await api(`/api/rooms/${encodeURIComponent(state.roomId)}/tasks`, {
    method: "POST",
    body: JSON.stringify({
      title: $("inTaskTitle").value.trim(),
      assignee: $("inTaskAssignee").value,
      stage: $("inTaskStage").value,
      shot_ref: $("inTaskShot").value.trim(),
      description: $("inTaskDesc").value.trim(),
      notify: true,
    }),
  });
  $("modalTask").close();
  $("formTask").reset();
  showToast("任务已创建并同步发出通知");
  loadOverview();
});
$("formArtifact").addEventListener("submit", async (e) => {
  e.preventDefault();
  const key = $("inArtKey").value.trim();
  await api(`/api/rooms/${encodeURIComponent(state.roomId)}/artifacts/${encodeURIComponent(key)}`, {
    method: "PUT",
    body: JSON.stringify({
      title: $("inArtTitle").value.trim(),
      content: $("inArtContent").value,
    }),
  });
  state.selectedArtifactKey = key;
  $("modalArtifact").close();
  showToast(`文档 ${key} 已保存`);
  loadOverview();
});

loadOverview();
connectSSE();
