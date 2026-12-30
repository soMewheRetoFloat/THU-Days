(() => {
  const byId = id => document.getElementById(id);
  const modal = byId("changelogModal");
  const eyebrow = byId("changelogEyebrow");
  const heading = byId("changelogHeading");
  const dateEl = byId("changelogDate");
  const summaryEl = byId("changelogSummary");
  const bodyEl = byId("changelogBody");
  const historyBox = byId("changelogHistory");
  const historyList = byId("changelogHistoryList");
  const metaEl = byId("changelogMeta");
  const installBtn = byId("changelogInstall");
  const doneBtn = byId("changelogDone");
  const closeBtn = byId("changelogClose");
  const dismissedKey = "thu-changelog-dismissed";
  let entriesPromise = null;
  let lastFocus = null;
  let modalMode = "manual";
  let dismissedVersion = "";
  let onDismissUpgrade = null;
  let onModalInstall = null;
  const authBarEl = byId("authBar");

  function loadChangelog() {
    if (!entriesPromise) {
      entriesPromise = fetch("/static/changelog.json").then(res => {
        if (!res.ok) throw new Error("无法加载更新日志。");
        return res.json();
      }).catch(error => {
        entriesPromise = null;
        throw error;
      });
    }
    return entriesPromise;
  }

  function renderItems(items) {
    const list = document.createElement("ul");
    list.className = "changelog-list";
    for (const item of items) {
      const li = document.createElement("li");
      li.className = "changelog-item";
      const badge = document.createElement("span");
      badge.className = "changelog-kind";
      badge.dataset.kind = item.kind;
      badge.textContent = item.kind;
      const text = document.createElement("span");
      text.textContent = item.text;
      li.append(badge, text);
      list.append(li);
    }
    return list;
  }

  function renderPlainNotes(text) {
    const wrap = document.createElement("div");
    wrap.className = "changelog-plain";
    let list = null;
    for (const raw of text.split(/\r?\n/)) {
      const line = raw.trim();
      if (!line || line === "---") {
        list = null;
        continue;
      }
      if (line.startsWith("#")) {
        list = null;
        const title = document.createElement("h3");
        title.textContent = line.replace(/^#+\s*/, "");
        wrap.append(title);
      } else if (line.startsWith("- ") || line.startsWith("* ")) {
        if (!list) {
          list = document.createElement("ul");
          wrap.append(list);
        }
        const li = document.createElement("li");
        li.textContent = line.slice(2).replace(/\*\*/g, "");
        list.append(li);
      } else {
        list = null;
        const p = document.createElement("p");
        p.textContent = line.replace(/\*\*/g, "");
        wrap.append(p);
      }
    }
    return wrap;
  }

  function renderHistory(entries) {
    historyList.replaceChildren();
    historyBox.open = false;
    historyBox.hidden = entries.length === 0;
    for (const entry of entries) {
      const block = document.createElement("div");
      block.className = "changelog-past";
      const head = document.createElement("div");
      head.className = "changelog-past-head";
      const strong = document.createElement("strong");
      strong.textContent = "v" + entry.version + " · " + entry.title;
      const date = document.createElement("span");
      date.textContent = entry.date || "";
      head.append(strong, date);
      const list = document.createElement("ul");
      for (const item of entry.items || []) {
        const li = document.createElement("li");
        li.textContent = item.kind + "：" + item.text;
        list.append(li);
      }
      block.append(head, list);
      historyList.append(block);
    }
  }

  function presentModal(mode, returnFocus = null) {
    if (!modal || modal.open) return;
    modalMode = mode;
    lastFocus = returnFocus instanceof HTMLElement
      ? returnFocus
      : (document.activeElement instanceof HTMLElement ? document.activeElement : null);
    modal.showModal();
    doneBtn.focus();
  }

  async function openChangelog({mode = "manual", version = "", returnFocus = null} = {}) {
    if (!modal || modal.open) return;
    const focusTarget = returnFocus instanceof HTMLElement
      ? returnFocus
      : (document.activeElement instanceof HTMLElement ? document.activeElement : null);
    const entries = await loadChangelog();
    if (modal.open || (mode === "updated" && authBarEl && !authBarEl.hidden)) return;
    const current = version || modal.dataset.version || "";
    const featured = mode === "updated"
      ? (entries.find(item => item.version === current) || entries[0])
      : entries[0];
    if (!featured) return;
    eyebrow.textContent = mode === "updated"
      ? "已更新至 v" + featured.version
      : "版本更新日志 · v" + featured.version;
    heading.textContent = featured.title;
    dateEl.textContent = featured.date ? "发布日期 " + featured.date : "";
    dateEl.hidden = !featured.date;
    summaryEl.textContent = featured.summary || "";
    summaryEl.hidden = !featured.summary;
    bodyEl.replaceChildren(renderItems(featured.items || []));
    renderHistory(entries.filter(item => item.version !== featured.version));
    metaEl.textContent = current ? "当前版本 v" + current : "";
    installBtn.hidden = true;
    doneBtn.className = "changelog-primary";
    doneBtn.textContent = "知道了";
    presentModal(mode, focusTarget);
  }

  function formatMb(bytes, referenceBytes = bytes) {
    if (typeof bytes !== "number" || !Number.isFinite(bytes) || bytes < 0) return "";
    const mb = bytes / (1024 * 1024);
    const digits = referenceBytes > 0 && referenceBytes < 1024 * 1024 ? 2 : 1;
    return mb.toFixed(digits) + " MB";
  }

  function openAvailableNotes(available, notes, size, current, returnFocus = null) {
    if (!modal || !available || modal.open) return;
    eyebrow.textContent = "发现新版本 · v" + available;
    heading.textContent = "THU-Days v" + available + " 更新说明";
    dateEl.textContent = "";
    dateEl.hidden = true;
    summaryEl.textContent = "下载完成后，退出应用时会自动替换为新版本。";
    summaryEl.hidden = false;
    bodyEl.replaceChildren(renderPlainNotes(notes || "查看新版本变更并开始下载更新。"));
    historyBox.hidden = true;
    const metaParts = [];
    if (current) metaParts.push("当前版本 v" + current);
    if (typeof size === "number" && Number.isFinite(size) && size > 0) {
      metaParts.push("安装包 " + formatMb(size, size));
    }
    metaEl.textContent = metaParts.join(" · ");
    installBtn.hidden = false;
    doneBtn.className = "changelog-secondary";
    doneBtn.textContent = "稍后再说";
    presentModal("available", returnFocus);
  }

  if (modal) {
    closeBtn.onclick = () => modal.close();
    doneBtn.onclick = () => modal.close();
    installBtn.onclick = event => {
      event.stopPropagation();
      modal.close();
      if (onModalInstall) onModalInstall();
    };
    modal.addEventListener("click", event => {
      if (event.target === modal) modal.close();
    });
    modal.addEventListener("close", () => {
      const mode = modalMode;
      modalMode = "manual";
      if (mode === "updated" && onDismissUpgrade) onDismissUpgrade();
      if (lastFocus && lastFocus.isConnected) lastFocus.focus();
      lastFocus = null;
    });
    for (const button of document.querySelectorAll("[data-open-changelog]")) {
      button.addEventListener("click", () => {
        openChangelog({mode: "manual"}).catch(() => {});
      });
    }
  }

  const root = byId("updates");
  if (!root || typeof window.thuDaysUpdate !== "function") return;

  const toggle = byId("updateToggle");
  const panel = byId("updatePanel");
  const version = byId("updateVersion");
  const auto = byId("updateAuto");
  const check = byId("updateCheck");
  const install = byId("updateInstall");
  const previewNotes = byId("updatePreviewNotes");
  const notesBtn = byId("updateNotes");
  const status = byId("updateStatus");
  const progressWrap = byId("updateProgressWrap");
  const progressBar = byId("updateProgress");
  const progressText = byId("updateProgressText");
  const forget = byId("forget");
  const authBar = byId("authBar");
  const viewed = "thu-update-viewed";
  const manual = "thu-update-manual";
  let timer;
  let latest;
  let latestNotes = "";
  let latestSize = 0;
  let currentVersion = modal?.dataset.version || "";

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

  onModalInstall = () => {
    show(true);
    request("install");
  };
  onDismissUpgrade = () => {
    if (currentVersion) {
      dismissedVersion = currentVersion;
      try {
        sessionStorage.setItem(dismissedKey, currentVersion);
      } catch {}
    }
    window.thuDaysUpdate("dismiss_notes").catch(() => {});
  };

  function isNotesDismissed(ver) {
    if (dismissedVersion === ver) return true;
    try {
      return sessionStorage.getItem(dismissedKey) === ver;
    } catch {
      return false;
    }
  }

  function render(result) {
    const {
      state,
      current,
      enabled,
      available,
      available_notes: availableNotes,
      downloaded_bytes: downloadedBytes,
      total_bytes: totalBytes,
      verifying,
      show_notes: showNotes,
      error,
      message,
    } = result;
    if (!state) throw new Error(error || "无法读取更新信息。");
    currentVersion = current || currentVersion;
    const busy = state === "checking" || state === "downloading";
    const failed = state === "error" && sessionStorage.getItem(manual);
    const total = typeof totalBytes === "number" && Number.isFinite(totalBytes) && totalBytes > 0 ? totalBytes : 0;
    const downloaded = typeof downloadedBytes === "number" && Number.isFinite(downloadedBytes) && downloadedBytes > 0
      ? (total > 0 ? Math.min(downloadedBytes, total) : downloadedBytes)
      : 0;
    const showProgress = state === "downloading" && total > 0;
    const shownBytes = verifying ? total : downloaded;
    const percent = total > 0 ? (shownBytes >= total ? 100 : Math.floor((shownBytes / total) * 100)) : 0;
    const progressLabel = showProgress
      ? formatMb(shownBytes, total) + " / " + formatMb(total, total) + "（" + percent + "%）"
      : "";
    latest = state === "available" ? available : null;
    latestNotes = latest && typeof availableNotes === "string" ? availableNotes : "";
    latestSize = latest ? total : 0;
    toggle.title = showProgress
      ? "正在下载更新 " + formatMb(shownBytes, total) + " / " + formatMb(total, total)
      : (latest ? "应用更新，发现新版本 " + latest : "应用更新");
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
    previewNotes.hidden = !(latest && latestNotes);
    status.classList.toggle("failed", failed);
    if (progressWrap) {
      progressWrap.hidden = !showProgress;
      if (showProgress) {
        progressBar.value = percent;
        progressBar.setAttribute("aria-valuetext", progressLabel);
        if (progressText.textContent !== progressLabel) progressText.textContent = progressLabel;
      }
    }
    const hint = "检查更新时会连接 GitHub，确认下载后才会更新。";
    const sizeNote = total > 0 ? "（" + formatMb(total, total) + "）" : "";
    const text = {
      idle: hint,
      checking: "正在检查更新…",
      current: "已是最新版本。",
      available: "发现新版本 " + available + sizeNote + "。下载完成后，退出应用时自动更新。",
      downloading: verifying ? "下载完成，正在校验安装包，请保持应用打开。" : "正在下载更新，请保持应用打开。",
      ready: message || "下载完成" + sizeNote + "，退出应用时将自动更新。",
      error: failed ? error || "更新失败，请重试。" : hint,
    }[state];
    if (status.textContent !== text) status.textContent = text;
    if (showNotes && modal && !modal.open && (!authBar || authBar.hidden)
        && !isNotesDismissed(currentVersion)) {
      openChangelog({mode: "updated", version: currentVersion}).catch(() => {});
    }
    clearTimeout(timer);
    if (busy) timer = setTimeout(() => request("status"), state === "downloading" ? 300 : 1000);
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
      previewNotes.hidden = true;
      if (progressWrap) progressWrap.hidden = true;
      toggle.title = "应用更新";
      toggle.setAttribute("aria-label", toggle.title);
      status.classList.add("failed");
      status.textContent = error.message;
    }
  }

  toggle.onclick = () => show(panel.hidden);
  auto.onchange = () => request(auto.checked ? "enable" : "disable");
  check.onclick = () => request("check");
  install.onclick = () => request("install");
  previewNotes.onclick = () => {
    show(false);
    openAvailableNotes(latest, latestNotes, latestSize, currentVersion, toggle);
  };
  notesBtn.onclick = () => {
    show(false);
    openChangelog({mode: "manual", version: currentVersion, returnFocus: toggle}).catch(() => {});
  };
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
