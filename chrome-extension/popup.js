const hubUrlEl = document.getElementById("hubUrl");
const hubTokenEl = document.getElementById("hubToken");
const roomIdEl = document.getElementById("roomId");
const msgEl = document.getElementById("msg");

chrome.storage.local.get(
  { hubUrl: "http://127.0.0.1:8765", hubToken: "", roomId: "default" },
  (cfg) => {
    hubUrlEl.value = cfg.hubUrl;
    hubTokenEl.value = cfg.hubToken;
    roomIdEl.value = cfg.roomId;
  }
);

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
