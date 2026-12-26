const hubUrlEl = document.getElementById("hubUrl");
const hubTokenEl = document.getElementById("hubToken");
const roomIdEl = document.getElementById("roomId");
const msgEl = document.getElementById("msg");
const toggleBtn = document.getElementById("btnToggleConn");

let bridgeEnabled = true;

function updateToggleLabel() {
  toggleBtn.textContent = bridgeEnabled ? "断开联通" : "恢复联通";
}

chrome.storage.local.get(
  { hubUrl: "http://127.0.0.1:8765", hubToken: "", roomId: "default", bridgeEnabled: true },
  (cfg) => {
    hubUrlEl.value = cfg.hubUrl;
    hubTokenEl.value = cfg.hubToken;
    roomIdEl.value = cfg.roomId;
    bridgeEnabled = cfg.bridgeEnabled !== false;
    updateToggleLabel();
  }
);

toggleBtn.addEventListener("click", () => {
  bridgeEnabled = !bridgeEnabled;
  chrome.storage.local.set({ bridgeEnabled }, () => {
    updateToggleLabel();
    if (!bridgeEnabled) {
      const hubUrl = hubUrlEl.value.trim().replace(/\/+$/, "") || "http://127.0.0.1:8765";
      const hubToken = hubTokenEl.value.trim();
      const roomId = roomIdEl.value.trim() || "default";
      if (hubToken) {
        chrome.runtime.sendMessage({
          type: "HUB_FETCH",
          hubUrl,
          hubToken,
          path: `/api/gemini-bridge/disconnect?room_id=${encodeURIComponent(roomId)}&tab_id=popup`,
          method: "POST",
        });
      }
      msgEl.textContent = "已断开 Gemini 网页联通（已通知中枢离线并停止轮询）。";
    } else {
      msgEl.textContent = "已恢复 Gemini 网页联通。";
    }
  });
});

document.getElementById("btnSave").addEventListener("click", () => {
  const hubUrl = hubUrlEl.value.trim().replace(/\/+$/, "") || "http://127.0.0.1:8765";
  const hubToken = hubTokenEl.value.trim();
  const roomId = roomIdEl.value.trim() || "default";
  chrome.storage.local.set({ hubUrl, hubToken, roomId }, () => {
    msgEl.textContent = "设置已保存，刷新 Gemini 页面生效。";
  });
});

document.getElementById("btnOpen").addEventListener("click", () => {
  const hubUrl = hubUrlEl.value.trim().replace(/\/+$/, "") || "http://127.0.0.1:8765";
  const hubToken = hubTokenEl.value.trim();
  const roomId = roomIdEl.value.trim() || "default";
  const hash = hubToken ? `#token=${encodeURIComponent(hubToken)}` : "";
  chrome.tabs.create({ url: `${hubUrl}/?room=${encodeURIComponent(roomId)}${hash}` });
});
