import { clearRejectedTokenInPage, inspectAuthPage } from "./auth_scripts.js";
import {
  buildHeaderRules,
  createRedirectTracker,
  isAllowedHelpLinkWhileShown,
  verifyAppSenderFor,
} from "./background_logic.js";
import { queryService } from "./campus_api.js";
import {
  AUTH,
  CARD,
  CardQueryRejected,
  ENTRIES,
  INFO,
  INFO_HOST,
  LABELS,
  LoginRequired,
  NavigationPolicy,
  ORIGINS,
  ServiceError,
  WEBVPN,
  WEBVPN_PORTAL,
  createServiceClient,
  needsWebvpn,
  origin,
} from "./campus_http.js";

const NEW_ACCOUNT = "学校要求重新输入账号。请先点右上角「切换账号」清除原有登录和报告，再登录。";
const VALID_SERVICES = new Set(["info", ...Object.keys(ORIGINS)]);
const PAGE_SECTIONS = {
  "/overview.html": "overview",
  "/dining.html": "dining",
  "/library-query.html": "library",
  "/courses.html": "courses",
  "/sports.html": "sports",
  "/books.html": "books",
  "/report.html": "dining",
  "/library.html": "library",
};
const QUERY_PAGES = new Set([
  "/overview.html",
  "/dining.html",
  "/library-query.html",
  "/courses.html",
  "/sports.html",
  "/books.html",
]);

const EXT_BASE = chrome.runtime.getURL("");
const EXT_URL = new URL(EXT_BASE);
const EXT_ORIGIN = `${EXT_URL.protocol}//${EXT_URL.host}`.toLowerCase();
const EXT_HOST = EXT_URL.hostname;
const HEADER_RULES = buildHeaderRules(EXT_HOST);

// 仅追踪本扩展后台（tabId === -1 且发起方为本扩展源）发出的非跟随重定向响应。
const redirects = createRedirectTracker({ extOrigin: EXT_ORIGIN, extBase: EXT_BASE });

async function ensureHeaderRules() {
  if (!chrome.declarativeNetRequest?.updateSessionRules) return;
  const existing = chrome.declarativeNetRequest.getSessionRules
    ? await chrome.declarativeNetRequest.getSessionRules()
    : [];
  const removeRuleIds = [...new Set([...existing.map((rule) => rule.id), ...HEADER_RULES.map((rule) => rule.id)])];
  await chrome.declarativeNetRequest.updateSessionRules({
    removeRuleIds,
    addRules: HEADER_RULES,
  });
}

async function backgroundFetch(url, { method = "GET", headers = {}, body, signal } = {}) {
  // 去掉 Origin/Referer（由 declarativeNetRequest 规则在网络层为本扩展后台请求设置）。
  const safeHeaders = {};
  for (const [key, value] of Object.entries(headers)) {
    const lower = key.toLowerCase();
    if (lower === "origin" || lower === "referer") continue;
    safeHeaders[key] = value;
  }

  const requestStart = Date.now();
  redirects.clearUrl(url);
  try {
    let response;
    try {
      response = await fetch(url, {
        method,
        headers: safeHeaders,
        body,
        credentials: "include",
        redirect: "manual",
        signal,
      });
    } catch (error) {
      if (signal?.aborted || error?.name === "AbortError") {
        const cancelError = new Error("查询已停止。");
        cancelError.name = "AbortError";
        throw cancelError;
      }
      throw new ServiceError("学校服务连接失败，请检查校园网后重试。");
    }

    if (response.type === "opaqueredirect" || (response.status >= 300 && response.status < 400)) {
      const captured = await redirects.waitFor(url, requestStart, signal);
      return {
        url,
        status: captured?.status || response.status || 302,
        isRedirect: true,
        location: captured?.location || response.headers.get("location") || null,
        text: "",
      };
    }
    const text = await response.text();
    return {
      url: response.url || url,
      status: response.status,
      isRedirect: false,
      location: null,
      text,
    };
  } finally {
    redirects.clearUrl(url);
  }
}

async function sha256Hex(text) {
  const data = new TextEncoder().encode(text);
  const hash = await crypto.subtle.digest("SHA-256", data);
  return [...new Uint8Array(hash)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function isValidIsoDate(text) {
  if (typeof text !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(text)) return false;
  const [y, m, d] = text.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  return dt.getUTCFullYear() === y && dt.getUTCMonth() === m - 1 && dt.getUTCDate() === d;
}

function validateReadParams(section, service, start, end) {
  if (!VALID_SERVICES.has(service) || (section !== "overview" && section !== service)) {
    return "请从年度总览或对应栏目发起查询。";
  }
  if (!isValidIsoDate(start) || !isValidIsoDate(end) || start > end) {
    return "请检查查询日期。";
  }
  if (section === "overview" || (service !== "dining" && service !== "library")) {
    const year = Number(start.slice(0, 4));
    const currentYear = new Date().getFullYear();
    if (
      year < currentYear - 9 ||
      year > currentYear ||
      start !== `${year}-01-01` ||
      end !== `${year}-12-31`
    ) {
      return "请选择近十年中的完整年份。";
    }
  }
  return null;
}

function grantHeaders(service, grant) {
  if (service !== "sports" && service !== "books") return {};
  const token = grant?.token;
  if (typeof token !== "string" || !token) {
    throw new LoginRequired(`${LABELS[service]}未确认登录，请重试。`);
  }
  if (service === "sports") return { token };
  if (!grant.account) throw new LoginRequired("图书馆未确认读者身份。");
  return { PrimoAuthorization: `Bearer ${token}` };
}

const session = {
  scope: null,
  bound: false,
  signedIn: false,
  active: null,
  activeTabId: null,
  resetting: null,
  authTabId: null,
  grants: new Map(),
  rejected: new Map(),
  ports: new Map(),
};

function abortActiveSession(ownerTabId = null) {
  if (!session.active) return false;
  if (ownerTabId !== null && session.activeTabId !== ownerTabId) return false;
  session.active.abort();
  redirects.clearAll();
  if (session.authTabId !== null) {
    const tabId = session.authTabId;
    session.authTabId = null;
    closeTabQuietly(tabId).catch(() => {});
  }
  return true;
}

async function loadPersistedSession() {
  if (session.scope) return;
  if (chrome.storage?.session) {
    const stored = await chrome.storage.session.get(["thuScope", "thuBound"]);
    session.scope = stored.thuScope || crypto.randomUUID();
    session.bound = Boolean(stored.thuBound);
    if (!stored.thuScope) {
      await chrome.storage.session.set({ thuScope: session.scope, thuBound: session.bound });
    }
  } else {
    session.scope = crypto.randomUUID();
  }
}

async function savePersistedSession() {
  if (chrome.storage?.session) {
    await chrome.storage.session.set({ thuScope: session.scope, thuBound: session.bound });
  }
}

function notifyAppTab(appTabId, visible, host = "") {
  const port = session.ports.get(appTabId);
  if (!port) return;
  try {
    port.postMessage({ type: "auth", visible: Boolean(visible), host });
  } catch {
    session.ports.delete(appTabId);
  }
}

async function closeTabQuietly(tabId) {
  if (tabId === null || tabId === undefined) return;
  try {
    await chrome.tabs.remove(tabId);
  } catch {
    // 标签页可能已由用户手动关闭。
  }
}

async function sleepAbortable(ms, signal) {
  if (signal?.aborted) {
    const err = new Error("查询已停止。");
    err.name = "AbortError";
    throw err;
  }
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    function onAbort() {
      clearTimeout(timer);
      const err = new Error("查询已停止。");
      err.name = "AbortError";
      reject(err);
    }
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

async function authenticateInTab(service, appTabId, { signal }) {
  const label = LABELS[service];
  const policy = new NavigationPolicy();
  const useWebvpn = service === "info" ? await needsWebvpn(INFO, INFO_HOST, { fetcher: backgroundFetch, signal }) : false;
  policy.configure(service, { webvpn: useWebvpn });
  const startUrl = service === "info" && useWebvpn ? WEBVPN_PORTAL : ENTRIES[service];
  const dest = origin(ENTRIES[service]);

  let authTabId = null;
  let shown = false;
  let everShown = false;
  let shownHost = "";
  let deadline = Date.now() + 45_000;
  let pendingRejected = session.rejected.get(service) || null;

  try {
    const created = await chrome.tabs.create({ url: startUrl, active: false });
    authTabId = created.id;
    session.authTabId = authTabId;

    while (true) {
      if (signal?.aborted) {
        const err = new Error("查询已停止。");
        err.name = "AbortError";
        throw err;
      }

      let tab;
      try {
        tab = await chrome.tabs.get(authTabId);
      } catch {
        throw new LoginRequired("学校认证标签页已关闭，请重试。");
      }

      const currentUrl = tab.url || "";
      if (currentUrl && currentUrl !== "about:blank" && !currentUrl.startsWith("chrome://")) {
        if (!policy.allows(currentUrl)) {
          // 如果用户主动在认证页点了「忘记密码」等辅助链接，允许其停留并等待用户返回；WebVPN 代理与非清华站点立即停止。
          if (!shown || !isAllowedHelpLinkWhileShown(currentUrl)) {
            throw new LoginRequired("学校登录页跳转到了未授权的地址，已停止登录。");
          }
          await sleepAbortable(300, signal);
          continue;
        }

        let state = null;
        if (tab.status === "complete") {
          try {
            const results = await chrome.scripting.executeScript({
              target: { tabId: authTabId },
              func: inspectAuthPage,
              args: [{ service, dest, auth: AUTH, webvpn: WEBVPN, useWebvpn }],
            });
            state = results?.[0]?.result ?? null;
          } catch {
            // 页面可能正在跳转，下一轮继续检查。
          }
        }

        if (state && state.state === "prompt") {
          if (state.accountForm && session.bound) {
            throw new LoginRequired(NEW_ACCOUNT);
          }
          deadline = Date.now() + 45_000;
          const host = state.host || new URL(currentUrl).hostname;
          if (!shown || shownHost !== host) {
            shown = true;
            everShown = true;
            shownHost = host;
            notifyAppTab(appTabId, true, host);
            try {
              await chrome.tabs.update(authTabId, { active: true });
            } catch {
              throw new LoginRequired("学校认证标签页已关闭，请重试。");
            }
          }
        } else if (state && state.state === "ready") {
          if (shown) {
            shown = false;
            shownHost = "";
            notifyAppTab(appTabId, false, "");
            deadline = Date.now() + 45_000;
          }
          if (service === "info" && useWebvpn) {
            const cookies = await chrome.cookies.getAll({ url: `${WEBVPN}/` });
            if (
              !cookies.some(
                (c) =>
                  Boolean(c.value) &&
                  String(c.domain || "").replace(/^\./, "").toLowerCase() === "webvpn.tsinghua.edu.cn",
              )
            ) {
              if (Date.now() >= deadline) {
                throw new LoginRequired("WebVPN 尚未签发登录凭证。");
              }
              await sleepAbortable(220, signal);
              continue;
            }
          }
          if (service === "dining") {
            const cookies = await chrome.cookies.getAll({
              url: `${CARD}/business/querySelfTradeList`,
              name: "servicehall",
            });
            if (!cookies.some((c) => c.value)) {
              if (Date.now() >= deadline) {
                throw new LoginRequired("校园卡尚未签发服务凭证。");
              }
              await sleepAbortable(220, signal);
              continue;
            }
          }
          if ((service === "sports" || service === "books") && pendingRejected) {
            const token = state.token;
            if (typeof token === "string" && token && (await sha256Hex(token)) === pendingRejected) {
              const key = service === "sports" ? "token" : "primoExploreJwt";
              let cleared = false;
              try {
                const clearRes = await chrome.scripting.executeScript({
                  target: { tabId: authTabId },
                  func: clearRejectedTokenInPage,
                  args: [dest, key],
                });
                cleared = clearRes?.[0]?.result === true;
              } catch {
                cleared = false;
              }
              if (!cleared) {
                throw new LoginRequired(`${label}旧登录状态未能清除，请重试。`);
              }
              pendingRejected = null;
              deadline = Date.now() + 45_000;
              await chrome.tabs.update(authTabId, { url: ENTRIES[service] });
              await sleepAbortable(300, signal);
              continue;
            }
          }
          return state;
        } else if (state && state.state !== "redirect" && shown) {
          shown = false;
          shownHost = "";
          notifyAppTab(appTabId, false, "");
          deadline = Date.now() + 45_000;
        }
      }

      if (!shown && Date.now() >= deadline) {
        throw new LoginRequired(`${label}授权超时，请检查校园网后重试。`);
      }
      await sleepAbortable(220, signal);
    }
  } finally {
    if (shown) {
      notifyAppTab(appTabId, false, "");
    }
    if (everShown) {
      try {
        await chrome.tabs.update(appTabId, { active: true });
      } catch {
        // 应用标签页可能已关闭。
      }
    }
    if (session.authTabId === authTabId) {
      session.authTabId = null;
    }
    await closeTabQuietly(authTabId);
  }
}

async function runRead(service, start, end, appTabId, signal) {
  await ensureHeaderRules();
  if (service === "info") {
    if (!session.signedIn) {
      await authenticateInTab("info", appTabId, { signal });
      session.signedIn = true;
      session.bound = true;
      await savePersistedSession();
    }
    return { start, end };
  }

  // 对仅依赖 Cookie 的栏目先静默直查，若复用浏览器已有登录态成功则完全无需弹窗。
  const canDirectProbe = service === "dining" || service === "library" || service === "courses";
  let lastGrant = session.grants.get(service) || null;

  for (let attempt = 0; attempt < 2; attempt += 1) {
    const needAuth = attempt > 0 || (!canDirectProbe && !lastGrant);
    if (needAuth) {
      if (!session.signedIn && attempt > 0) {
        await authenticateInTab("info", appTabId, { signal });
        session.signedIn = true;
        session.bound = true;
        await savePersistedSession();
      }
      const grant = await authenticateInTab(service, appTabId, { signal });
      const headers = grantHeaders(service, grant);
      const account = service === "books" ? String(grant.account) : null;
      lastGrant = { headers, account, token: grant.token || null };
      session.grants.set(service, lastGrant);
      session.rejected.delete(service);
    }

    const client = createServiceClient({
      service,
      headers: lastGrant?.headers || {},
      fetcher: backgroundFetch,
      signal,
    });
    try {
      const report = await queryService(service, client, lastGrant?.account || null, start, end);
      session.bound = true;
      await savePersistedSession();
      return report;
    } catch (error) {
      if (error instanceof LoginRequired && attempt === 0) {
        if (lastGrant?.token && (service === "sports" || service === "books")) {
          session.rejected.set(service, await sha256Hex(lastGrant.token));
        }
        session.grants.delete(service);
        lastGrant = null;
        if (error.webvpn) {
          session.signedIn = false;
        }
        continue;
      }
      throw error;
    }
  }
  throw new LoginRequired(`${LABELS[service]}认证失败，请重试。`);
}

function verifyAppSender(sender) {
  return verifyAppSenderFor(sender, {
    runtimeId: chrome.runtime.id,
    extOrigin: EXT_ORIGIN,
    pageSections: PAGE_SECTIONS,
    invalidTabId: chrome.tabs?.TAB_ID_NONE ?? -1,
  });
}

async function handleAction(senderInfo, action, params) {
  await loadPersistedSession();
  if (action === "Cancel") {
    if (params.length !== 0 || !session.active) return false;
    return abortActiveSession();
  }
  if (action === "Finish") {
    if (params.length !== 0 || session.active) return false;
    try {
      await chrome.tabs.update(senderInfo.tabId, { active: true });
    } catch {
      // 忽略已关闭标签。
    }
    return true;
  }
  if (action === "Reset") {
    if (params.length !== 0 || session.active || session.resetting) return false;
    const job = (async () => {
      try {
        if (session.authTabId !== null) {
          await closeTabQuietly(session.authTabId);
          session.authTabId = null;
        }
      } finally {
        redirects.clearAll();
        session.grants.clear();
        session.rejected.clear();
        session.bound = false;
        session.signedIn = false;
        session.scope = crypto.randomUUID();
        await savePersistedSession();
      }
      return true;
    })();
    session.resetting = job;
    try {
      return await job;
    } finally {
      session.resetting = null;
    }
  }
  if (action === "Read") {
    if (params.length !== 3 || !QUERY_PAGES.has(senderInfo.pathname)) {
      return { error: "请从年度总览或对应栏目发起查询。" };
    }
    const [service, start, end] = params;
    const invalid = validateReadParams(senderInfo.section, service, start, end);
    if (invalid) return { error: invalid };
    if (session.active || session.resetting) {
      return { error: "已有查询正在进行。" };
    }
    const controller = new AbortController();
    session.active = controller;
    session.activeTabId = senderInfo.tabId;
    try {
      const report = await runRead(service, start, end, senderInfo.tabId, controller.signal);
      return { success: true, report, report_scope: session.scope };
    } catch (error) {
      if (error?.name === "AbortError" || controller.signal.aborted) {
        return { cancelled: true, error: "查询已停止。" };
      }
      if (
        error instanceof CardQueryRejected ||
        error instanceof LoginRequired ||
        error instanceof ServiceError
      ) {
        return { error: error.message };
      }
      return { error: "学校返回的记录格式异常，无法确认查询结果。" };
    } finally {
      if (session.active === controller) {
        session.active = null;
        session.activeTabId = null;
      }
    }
  }
  return { error: "无法识别的操作。" };
}

chrome.webRequest.onHeadersReceived.addListener(
  (details) => redirects.record(details),
  {
    urls: [
      "https://id.tsinghua.edu.cn/*",
      "https://idp.tsinghua.edu.cn/*",
      "https://info.tsinghua.edu.cn/*",
      "https://oauth.tsinghua.edu.cn/*",
      "https://webvpn.tsinghua.edu.cn/*",
      "https://card.tsinghua.edu.cn/*",
      "https://seat.lib.tsinghua.edu.cn/*",
      "https://learn.tsinghua.edu.cn/*",
      "https://zhjw.cic.tsinghua.edu.cn/*",
      "https://www.sports.tsinghua.edu.cn/*",
      "https://discover.lib.tsinghua.edu.cn/*",
    ],
  },
  ["responseHeaders"],
);

chrome.runtime.onInstalled.addListener(() => {
  ensureHeaderRules().catch(() => {});
});
chrome.runtime.onStartup.addListener(() => {
  ensureHeaderRules().catch(() => {});
});

chrome.tabs.onRemoved.addListener((tabId) => {
  if (session.active && session.activeTabId === tabId) {
    abortActiveSession(tabId);
  }
});

chrome.action.onClicked.addListener(async () => {
  const url = chrome.runtime.getURL("overview.html");
  const existing = await chrome.tabs.query({ url: `${EXT_BASE}*` });
  if (existing.length && existing[0].id !== undefined) {
    await chrome.tabs.update(existing[0].id, { active: true });
    if (existing[0].windowId !== undefined) {
      await chrome.windows.update(existing[0].windowId, { focused: true });
    }
    return;
  }
  await chrome.tabs.create({ url });
});

chrome.runtime.onConnect.addListener((port) => {
  if (port.name !== "thu-days") {
    port.disconnect();
    return;
  }
  const senderInfo = verifyAppSender(port.sender);
  if (!senderInfo) {
    port.disconnect();
    return;
  }
  session.ports.set(senderInfo.tabId, port);
  port.onDisconnect.addListener(() => {
    if (session.ports.get(senderInfo.tabId) === port) {
      session.ports.delete(senderInfo.tabId);
    }
    if (session.active && session.activeTabId === senderInfo.tabId) {
      abortActiveSession(senderInfo.tabId);
    }
  });
});

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  const action = message?.action;
  const params = Array.isArray(message?.params) ? message.params : [];
  const rejected = action === "Reset" || action === "Cancel" || action === "Finish"
    ? false
    : { error: "请从本扩展页面发起查询。" };

  const senderInfo = verifyAppSender(sender);
  if (!senderInfo) {
    sendResponse(rejected);
    return false;
  }
  handleAction(senderInfo, action, params)
    .then((result) => sendResponse(result))
    .catch(() => sendResponse(rejected));
  return true;
});
