import { parseRecords } from "./campus_imports.js";

(() => {
  if (window !== window.top) return;
  if (location.protocol !== "chrome-extension:" && location.protocol !== "moz-extension:") return;
  if (typeof chrome === "undefined" || !chrome.runtime?.sendMessage) return;

  window.thuDaysExtension = true;

  let activePort = null;

  function openKeepalivePort() {
    if (activePort) return activePort;
    const port = chrome.runtime.connect({ name: "thu-days" });
    port.onMessage.addListener((message) => {
      if (message?.type === "auth") {
        window.dispatchEvent(new CustomEvent("thu-auth-host", { detail: message.host || "" }));
        window.dispatchEvent(new CustomEvent("thu-auth", { detail: message.visible === true }));
      }
    });
    port.onDisconnect.addListener(() => {
      if (activePort === port) activePort = null;
    });
    activePort = port;
    return port;
  }

  function closeKeepalivePort() {
    if (!activePort) return;
    try {
      activePort.disconnect();
    } catch {
      // 端口已断开。
    }
    activePort = null;
  }

  function send(action, params) {
    return new Promise((resolve, reject) => {
      chrome.runtime.sendMessage({ action, params }, (response) => {
        if (chrome.runtime.lastError) {
          reject(new Error("扩展后台响应中断，请刷新页面后重试。"));
          return;
        }
        resolve(response);
      });
    });
  }

  window.thuDaysRead = async (...args) => {
    openKeepalivePort();
    try {
      return await send("Read", args);
    } finally {
      closeKeepalivePort();
    }
  };
  window.thuDaysFinish = () => send("Finish", []);
  window.thuDaysReset = () => send("Reset", []);
  window.thuDaysCancel = () => send("Cancel", []);
  window.thuDaysImport = async (section, year, kind, body) => {
    const buffer = await body.arrayBuffer();
    return parseRecords(section, `records.${kind}`, new Uint8Array(buffer), Number(year));
  };
})();
