import { CARD, DISCOVERY, SPORTS, WEBVPN, externalAuthUrl, origin } from "./campus_http.js";

export function buildHeaderRules(extHost) {
  return [
    {
      id: 101,
      priority: 1,
      action: {
        type: "modifyHeaders",
        requestHeaders: [
          { header: "Origin", operation: "set", value: CARD },
          { header: "Referer", operation: "set", value: `${CARD}/userinfo` },
        ],
      },
      condition: {
        urlFilter: `|${CARD}/login/getUserInfoFromToken^`,
        initiatorDomains: [extHost],
        tabIds: [-1],
        resourceTypes: ["xmlhttprequest"],
      },
    },
    {
      id: 102,
      priority: 1,
      action: {
        type: "modifyHeaders",
        requestHeaders: [
          { header: "Origin", operation: "set", value: CARD },
          { header: "Referer", operation: "set", value: `${CARD}/userselftrade` },
        ],
      },
      condition: {
        urlFilter: `|${CARD}/business/querySelfTradeList^`,
        initiatorDomains: [extHost],
        tabIds: [-1],
        resourceTypes: ["xmlhttprequest"],
      },
    },
    {
      id: 103,
      priority: 1,
      action: {
        type: "modifyHeaders",
        requestHeaders: [
          { header: "Origin", operation: "set", value: SPORTS },
          { header: "Referer", operation: "set", value: `${SPORTS}/venue/index.html` },
        ],
      },
      condition: {
        urlFilter: `|${SPORTS}/venue/site/api/reserve/reserveRecord^`,
        initiatorDomains: [extHost],
        tabIds: [-1],
        resourceTypes: ["xmlhttprequest"],
      },
    },
    {
      id: 104,
      priority: 1,
      action: {
        type: "modifyHeaders",
        requestHeaders: [
          { header: "Origin", operation: "set", value: DISCOVERY },
          { header: "Referer", operation: "set", value: `${DISCOVERY}/entrance/myLibEntrance/myLibIndex/myLibBorrowNow` },
        ],
      },
      condition: {
        urlFilter: `|${DISCOVERY}/tsinghuasearch/primo/loans^`,
        initiatorDomains: [extHost],
        tabIds: [-1],
        resourceTypes: ["xmlhttprequest"],
      },
    },
    {
      id: 105,
      priority: 1,
      action: {
        type: "modifyHeaders",
        requestHeaders: [
          { header: "Origin", operation: "set", value: DISCOVERY },
          { header: "Referer", operation: "set", value: `${DISCOVERY}/entrance/myLibEntrance/myLibIndex/myBorrowEntrance/myBorrowList` },
        ],
      },
      condition: {
        urlFilter: `|${DISCOVERY}/tsinghuasearch/primo/listUserLoanhistory^`,
        initiatorDomains: [extHost],
        tabIds: [-1],
        resourceTypes: ["xmlhttprequest"],
      },
    },
    {
      id: 106,
      priority: 1,
      action: {
        type: "modifyHeaders",
        requestHeaders: [
          { header: "Origin", operation: "set", value: SPORTS },
          { header: "Referer", operation: "set", value: `${SPORTS}/venue/index.html` },
        ],
      },
      condition: {
        urlFilter: `|${SPORTS}/venue/site/api/reserve/activityRecord^`,
        initiatorDomains: [extHost],
        tabIds: [-1],
        resourceTypes: ["xmlhttprequest"],
      },
    },
  ];
}

export function verifyAppSenderFor(sender, { runtimeId, extOrigin, pageSections, invalidTabId = -1 }) {
  if (
    !sender ||
    sender.id !== runtimeId ||
    sender.frameId !== 0 ||
    typeof sender.url !== "string" ||
    typeof sender.tab?.id !== "number" ||
    sender.tab.id < 0 ||
    sender.tab.id === invalidTabId
  ) {
    return null;
  }
  let parsed;
  try {
    parsed = new URL(sender.url);
  } catch {
    return null;
  }
  const senderOrigin = `${parsed.protocol}//${parsed.host}`.toLowerCase();
  if (senderOrigin !== extOrigin.toLowerCase()) {
    return null;
  }
  if (!Object.hasOwn(pageSections, parsed.pathname)) {
    return null;
  }
  return {
    tabId: sender.tab.id,
    pathname: parsed.pathname,
    section: pageSections[parsed.pathname],
  };
}

export function isAllowedHelpLinkWhileShown(currentUrl) {
  if (origin(currentUrl) === WEBVPN) return false;
  return Boolean(externalAuthUrl(currentUrl, { userLink: true }));
}

function stripHash(url) {
  const raw = String(url ?? "");
  const hashIdx = raw.indexOf("#");
  return hashIdx >= 0 ? raw.slice(0, hashIdx) : raw;
}

function makeAbortError() {
  const err = new Error("查询已停止。");
  err.name = "AbortError";
  return err;
}

export function createRedirectTracker({
  extOrigin,
  extBase,
  maxEntries = 64,
  ttlMs = 30_000,
  waitMs = 1500,
  nowFn = Date.now,
} = {}) {
  const pending = new Map();
  const waiters = new Map();

  function isOwnBackgroundRequest(details) {
    if (!details || details.tabId !== -1) return false;
    if (typeof details.initiator === "string" && details.initiator) {
      return details.initiator === extOrigin;
    }
    if (typeof details.originUrl === "string" && details.originUrl) {
      return details.originUrl.startsWith(extBase);
    }
    return false;
  }

  function prune(now) {
    let total = 0;
    for (const [key, queue] of pending.entries()) {
      while (queue.length && now - queue[0].at > ttlMs) {
        queue.shift();
      }
      if (!queue.length) {
        pending.delete(key);
      } else {
        total += queue.length;
      }
    }
    while (total > maxEntries) {
      let oldestKey = null;
      let oldestAt = Infinity;
      for (const [key, queue] of pending.entries()) {
        if (queue.length && queue[0].at < oldestAt) {
          oldestAt = queue[0].at;
          oldestKey = key;
        }
      }
      if (oldestKey === null) break;
      const queue = pending.get(oldestKey);
      queue.shift();
      total -= 1;
      if (!queue.length) pending.delete(oldestKey);
    }
  }

  function record(details) {
    if (!isOwnBackgroundRequest(details)) return false;
    if (details.statusCode < 300 || details.statusCode >= 400) return false;
    const key = stripHash(details.url);
    const locationHeader = (details.responseHeaders || []).find(
      (h) => h.name && h.name.toLowerCase() === "location",
    );
    const now = nowFn();
    const entry = {
      status: details.statusCode,
      location: locationHeader ? locationHeader.value : null,
      at: now,
    };

    const waiting = waiters.get(key);
    if (waiting && waiting.length) {
      while (waiting.length) {
        const waiter = waiting.shift();
        if (!waiting.length) waiters.delete(key);
        if (entry.at >= waiter.minAt) {
          waiter.settle(entry);
          return true;
        }
      }
    }

    prune(now);
    const queue = pending.get(key) || [];
    queue.push(entry);
    pending.set(key, queue);
    prune(now);
    return true;
  }

  function consumeImmediate(key, minAt) {
    const queue = pending.get(key);
    if (!queue || !queue.length) return null;
    const now = nowFn();
    while (queue.length && (now - queue[0].at > ttlMs || queue[0].at < minAt)) {
      queue.shift();
    }
    const entry = queue.shift() || null;
    if (!queue.length) pending.delete(key);
    return entry;
  }

  function waitFor(url, requestStart, signal) {
    const key = stripHash(url);
    const minAt = requestStart - 50;
    const immediate = consumeImmediate(key, minAt);
    if (immediate) return Promise.resolve(immediate);
    if (signal?.aborted) return Promise.reject(makeAbortError());

    return new Promise((resolve, reject) => {
      let settled = false;
      const cleanup = () => {
        clearTimeout(timer);
        signal?.removeEventListener("abort", onAbort);
        const list = waiters.get(key);
        if (list) {
          const idx = list.indexOf(waiter);
          if (idx >= 0) list.splice(idx, 1);
          if (!list.length) waiters.delete(key);
        }
      };
      const waiter = {
        minAt,
        settle(entry) {
          if (settled) return;
          settled = true;
          cleanup();
          resolve(entry);
        },
        cancel() {
          if (settled) return;
          settled = true;
          cleanup();
          resolve(null);
        },
      };
      const onAbort = () => {
        if (settled) return;
        settled = true;
        cleanup();
        reject(makeAbortError());
      };
      const timer = setTimeout(() => {
        if (settled) return;
        settled = true;
        cleanup();
        resolve(null);
      }, waitMs);

      signal?.addEventListener("abort", onAbort, { once: true });
      const list = waiters.get(key) || [];
      list.push(waiter);
      waiters.set(key, list);
    });
  }

  function clearUrl(url) {
    pending.delete(stripHash(url));
  }

  function clearAll() {
    pending.clear();
    for (const list of waiters.values()) {
      for (const waiter of [...list]) {
        waiter.cancel();
      }
    }
    waiters.clear();
  }

  function size() {
    let total = 0;
    for (const queue of pending.values()) total += queue.length;
    return total;
  }

  return {
    isOwnBackgroundRequest,
    record,
    waitFor,
    clearUrl,
    clearAll,
    size,
  };
}
