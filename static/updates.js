(() => {
  const byId = id => document.getElementById(id);
  const root = byId("updates");
  if (!root || typeof window.thuDaysUpdate !== "function") return;

  const toggle = byId("updateToggle");
  const panel = byId("updatePanel");
  const version = byId("updateVersion");
  const auto = byId("updateAuto");
  const check = byId("updateCheck");
  const install = byId("updateInstall");
  const status = byId("updateStatus");
  const forget = byId("forget");
  const viewed = "thu-update-viewed";
  const manual = "thu-update-manual";
  let timer;
  let latest;

  function markViewed() {
    if (latest && !panel.hidden) sessionStorage.setItem(viewed, latest);
    toggle.classList.toggle("unread", Boolean(latest && sessionStorage.getItem(viewed) !== latest));
  }

  function show(open) {
    panel.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
    markViewed();
  }

  function syncQuery() {
    toggle.disabled = forget.disabled;
    if (toggle.disabled) show(false);
  }

  function render(result) {
    const {state, current, enabled, available, error, message} = result;
    if (!state) throw new Error(error || "无法读取更新信息。");
    const busy = state === "checking" || state === "downloading";
    const failed = state === "error" && sessionStorage.getItem(manual);
    latest = state === "available" ? available : null;
    toggle.title = latest ? "应用更新，发现新版本 " + latest : "应用更新";
    toggle.setAttribute("aria-label", toggle.title);
    markViewed();
    version.textContent = "当前版本 " + current;
    auto.checked = enabled;
    auto.disabled = busy;
    check.disabled = busy;
    check.hidden = state === "ready";
    check.textContent = failed ? "重新检查" : "检查更新";
    install.hidden = !latest;
    install.disabled = false;
    status.classList.toggle("failed", failed);
    const hint = "检查更新时会连接 GitHub，确认下载后才会更新。";
    const text = {
      idle: hint,
      checking: "正在检查更新…",
      current: "已是最新版本。",
      available: "发现新版本 " + available + "。下载完成后，退出应用时自动更新。",
      downloading: "正在下载更新，请保持应用打开。",
      ready: message || "下载完成，退出应用时将自动更新。",
      error: failed ? error || "更新失败，请重试。" : hint,
    }[state];
    if (status.textContent !== text) status.textContent = text;
    if (busy) timer = setTimeout(() => request("status"), 1000);
  }

  async function request(action) {
    clearTimeout(timer);
    if (action !== "status") sessionStorage.setItem(manual, "1");
    auto.disabled = check.disabled = install.disabled = true;
    try {
      render(await window.thuDaysUpdate(action));
    } catch (error) {
      if (action === "enable" || action === "disable") auto.checked = action === "disable";
      auto.disabled = false;
      check.hidden = check.disabled = false;
      check.textContent = "重试";
      install.hidden = true;
      status.classList.add("failed");
      status.textContent = error.message;
    }
  }

  toggle.onclick = () => show(panel.hidden);
  auto.onchange = () => request(auto.checked ? "enable" : "disable");
  check.onclick = () => request("check");
  install.onclick = () => request("install");
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && !panel.hidden) {
      show(false);
      toggle.focus();
    }
  });
  for (const event of ["click", "focusin"]) {
    document.addEventListener(event, e => {
      if (!panel.hidden && !root.contains(e.target)) show(false);
    });
  }
  new MutationObserver(syncQuery).observe(forget, {attributes: true, attributeFilter: ["disabled"]});
  syncQuery();
  root.hidden = false;
  request("status");
  window.addEventListener("pageshow", event => {
    if (event.persisted) request("status");
  });
})();
