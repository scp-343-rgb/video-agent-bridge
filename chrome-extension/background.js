const DEFAULT_HUB_URL = "http://127.0.0.1:8765";

async function getConfig() {
  return chrome.storage.local.get({
    hubUrl: DEFAULT_HUB_URL,
    hubToken: "",
    roomId: "default",
  });
}

function arrayBufferToBase64(buffer) {
  let binary = "";
  const bytes = new Uint8Array(buffer);
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  (async () => {
    const cfg = await getConfig();
    const baseUrl = (msg.hubUrl || cfg.hubUrl || DEFAULT_HUB_URL).replace(/\/+$/, "");
    const token = (msg.hubToken || cfg.hubToken || "").trim();
    const authHeaders = token ? { Authorization: `Bearer ${token}` } : {};

    if (msg.type === "HUB_FETCH") {
      const url = `${baseUrl}${msg.path}`;
      const headers = { ...authHeaders };
      if (msg.body) headers["Content-Type"] = "application/json";
      const res = await fetch(url, {
        method: msg.method || "GET",
        headers,
        body: msg.body ? JSON.stringify(msg.body) : undefined,
      });
      const text = await res.text();
      let json = null;
      try {
        json = JSON.parse(text);
      } catch {
        json = { raw: text };
      }
      sendResponse({ ok: res.ok, status: res.status, data: json });
      return;
    }

    if (msg.type === "HUB_FETCH_FILE") {
      const url = `${baseUrl}${msg.urlPath}`;
      const res = await fetch(url, { headers: authHeaders });
      if (!res.ok) {
        sendResponse({ ok: false, status: res.status, error: `HTTP ${res.status}` });
        return;
      }
      const buf = await res.arrayBuffer();
      const mime = res.headers.get("content-type") || msg.mimeType || "application/octet-stream";
      sendResponse({
        ok: true,
        base64: arrayBufferToBase64(buf),
        mimeType: mime,
        filename: msg.filename || "attachment",
      });
      return;
    }

    sendResponse({ ok: false, error: "Unknown message type" });
  })().catch((err) => {
    sendResponse({ ok: false, error: String(err) });
  });
  return true;
});
