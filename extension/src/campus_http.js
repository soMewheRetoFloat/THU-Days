import { parseHTML } from "linkedom";

export class LoginRequired extends Error {
  constructor(message, { webvpn = false } = {}) {
    super(message);
    this.name = "LoginRequired";
    this.webvpn = Boolean(webvpn);
  }
}

export class ServiceError extends Error {
  constructor(message) {
    super(message);
    this.name = "ServiceError";
  }
}

export class CardQueryRejected extends Error {
  constructor(message) {
    super(message);
    this.name = "CardQueryRejected";
  }
}

export const CARD = "https://card.tsinghua.edu.cn";
export const SEATS = "https://seat.lib.tsinghua.edu.cn";
export const LEARN = "https://learn.tsinghua.edu.cn";
export const SPORTS = "https://www.sports.tsinghua.edu.cn";
export const DISCOVERY = "https://discover.lib.tsinghua.edu.cn";
export const LOGIN = "https://id.tsinghua.edu.cn";
export const IDP = "https://idp.tsinghua.edu.cn";
export const OAUTH = "https://oauth.tsinghua.edu.cn";
export const WEBVPN = "https://webvpn.tsinghua.edu.cn";
export const REGISTRAR_HOST = "zhjw.cic.tsinghua.edu.cn";
export const REGISTRAR = `https://${REGISTRAR_HOST}`;
export const INFO = "https://info.tsinghua.edu.cn/f/info/gxfw_fg/common/index";
export const INFO_HOST = "info.tsinghua.edu.cn";
export const WEBVPN_PORTAL = `${WEBVPN}/`;
export const AUTH = [LOGIN, IDP];
export const AUTH_HELP = [
  "/f/recovery/",
  "/f/activation/",
  "/ui/activation/",
  "/f/register/",
  "/f/help/",
  "/res/",
];

export const TSINGHUA_HOST = /^[a-z0-9-]+(?:\.[a-z0-9-]+)*\.tsinghua\.edu\.cn$/;
export const WEBVPN_PREFIX = /^(\/https\/[0-9a-fA-F]{32,256})(?:\/|$)/;

export const ORIGINS = {
  dining: [CARD],
  library: [SEATS],
  courses: [LEARN, REGISTRAR, OAUTH, WEBVPN],
  sports: [SPORTS],
  books: [DISCOVERY],
};

export const ENTRIES = {
  info: INFO,
  dining: `${CARD}/getTYSFLoginUrlRedirect`,
  library: `${SEATS}/cas/index.php?${new URLSearchParams({ callback: `${SEATS}/home/web/f_second` }).toString()}`,
  courses: `${LEARN}/`,
  sports: `${SPORTS}/venue/index.html`,
  books: `${DISCOVERY}/ulink/hs/redirect/zh`,
};

export const LABELS = {
  info: "信息门户",
  dining: "校园卡",
  library: "图书馆座位",
  courses: "网络学堂",
  sports: "体育场馆",
  books: "图书馆借阅",
};

export function hasControlChars(text) {
  for (let i = 0; i < text.length; i += 1) {
    const code = text.charCodeAt(i);
    if (code < 0x20 || code === 0x7f) return true;
  }
  return false;
}

export function origin(rawUrl) {
  const text = String(rawUrl ?? "");
  // 严格拒绝 userinfo、畸形端口与非标准默认端口（如 :0443），仅规范化无 userinfo 的 https :443。
  const schemeMatch = /^([A-Za-z][A-Za-z0-9+.-]*):\/\/([^/?#]*)/.exec(text);
  if (!schemeMatch) return "";
  const scheme = schemeMatch[1].toLowerCase();
  const authority = schemeMatch[2];
  let parsed;
  try {
    parsed = new URL(text);
  } catch {
    return "";
  }
  if (
    scheme === "https" &&
    !authority.includes("@") &&
    parsed.username === "" &&
    parsed.password === "" &&
    parsed.hostname
  ) {
    const host = parsed.hostname.toLowerCase();
    const lowerAuthority = authority.toLowerCase();
    if (lowerAuthority === host || lowerAuthority === `${host}:443`) {
      return `https://${host}`;
    }
  }
  return `${scheme}://${authority}`;
}

export const SITES = new Set([
  ...Object.values(ENTRIES).map((address) => origin(address)),
  ...AUTH,
  REGISTRAR,
]);

export function allowed(url) {
  return url === "about:blank" || SITES.has(origin(url));
}

export function hasUnsafePath(path) {
  let candidate = String(path ?? "");
  for (let i = 0; i < 3; i += 1) {
    if (candidate.includes("\\") || hasControlChars(candidate)) return true;
    for (const segment of candidate.split("/")) {
      const head = segment.split(";", 1)[0];
      if (head === "." || head === "..") return true;
    }
    let decoded;
    try {
      decoded = decodeURIComponent(candidate);
    } catch {
      return true;
    }
    if (decoded === candidate) return false;
    candidate = decoded;
  }
  return true;
}

function parseStrictOriginAndPath(url) {
  const raw = String(url ?? "");
  if (hasControlChars(raw)) return null;
  const schemeMatch = /^([A-Za-z][A-Za-z0-9+.-]*):\/\/([^/?#\\]*)([^?#]*)/.exec(raw);
  if (!schemeMatch) return null;
  const authority = schemeMatch[2];
  if (authority.includes("@")) return null;
  let parsed;
  try {
    parsed = new URL(raw);
  } catch {
    return null;
  }
  return {
    raw,
    parsed,
    normalizedOrigin: origin(raw),
    rawPath: schemeMatch[3] || "",
  };
}

export function webvpnPrefix(url) {
  const info = parseStrictOriginAndPath(url);
  if (!info || info.normalizedOrigin !== WEBVPN || hasUnsafePath(info.rawPath)) return null;
  const match = WEBVPN_PREFIX.exec(info.rawPath);
  return match ? match[1] : null;
}

export function lbredirectHost(url, allowedHosts) {
  const info = parseStrictOriginAndPath(url);
  if (!info || info.normalizedOrigin !== OAUTH || info.rawPath !== "/lb-auth/lbredirect") {
    return null;
  }
  const params = info.parsed.searchParams;
  const schemes = params.getAll("scheme");
  const ports = params.getAll("port");
  if (schemes.length !== 1 || schemes[0] !== "https" || ports.length !== 1 || ports[0] !== "443") {
    return null;
  }
  const hosts = params.getAll("host");
  if (hosts.length !== 1 || !hosts[0]) return null;
  if (params.has("uri")) {
    const uris = params.getAll("uri");
    if (uris.length !== 1) return null;
    const uri = uris[0];
    if (
      !uri.startsWith("/") ||
      uri.startsWith("//") ||
      uri.includes("\\") ||
      uri.includes("#") ||
      hasControlChars(uri)
    ) {
      return null;
    }
    const uriPath = uri.split("?", 1)[0];
    if (hasUnsafePath(uriPath)) return null;
  }
  const host = hosts[0].toLowerCase();
  const allowedSet = allowedHosts instanceof Set ? allowedHosts : new Set(allowedHosts);
  return allowedSet.has(host) ? host : null;
}

export function isOauthAuthUrl(url) {
  const info = parseStrictOriginAndPath(url);
  if (!info || info.normalizedOrigin !== OAUTH) return false;
  return info.rawPath.startsWith("/thu-oauth/") && !hasUnsafePath(info.rawPath);
}

export function isWebvpnLoginUrl(url) {
  const info = parseStrictOriginAndPath(url);
  if (!info || info.normalizedOrigin !== WEBVPN) return false;
  return info.rawPath === "/login";
}

export function isWebvpnPortalUrl(url) {
  const info = parseStrictOriginAndPath(url);
  if (!info || info.normalizedOrigin !== WEBVPN) return false;
  return info.rawPath === "" || info.rawPath === "/" || info.rawPath === "/login";
}

export function seatCallback(url) {
  const raw = String(url ?? "");
  let parsed;
  try {
    parsed = new URL(raw);
  } catch {
    return null;
  }
  const seatsHost = new URL(SEATS).host;
  if (
    parsed.protocol === "http:" &&
    parsed.host === seatsHost &&
    parsed.pathname === "/api/id_tsinghua_callback" &&
    parsed.search.length > 1 &&
    !parsed.hash
  ) {
    parsed.protocol = "https:";
    return parsed.toString();
  }
  return null;
}

export function externalAuthUrl(url, { newWindow = false, userLink = false } = {}) {
  const raw = String(url ?? "");
  if (!raw) return null;
  for (let i = 0; i < raw.length; i += 1) {
    const code = raw.charCodeAt(i);
    if (code <= 0x20 || code === 0x7f) return null;
  }
  const info = parseStrictOriginAndPath(raw);
  if (!info || info.parsed.protocol !== "https:") return null;
  const host = info.parsed.hostname.toLowerCase();
  if (
    !host ||
    info.normalizedOrigin !== `https://${host}` ||
    (host !== "tsinghua.edu.cn" && !TSINGHUA_HOST.test(host)) ||
    hasUnsafePath(info.rawPath)
  ) {
    return null;
  }
  if (newWindow) return raw;
  let path;
  try {
    path = decodeURIComponent(info.rawPath).toLowerCase();
  } catch {
    return null;
  }
  if (AUTH.includes(`https://${host}`)) {
    return AUTH_HELP.some((prefix) => path.startsWith(prefix)) || path.endsWith(".pdf") ? raw : null;
  }
  return userLink ? raw : null;
}

export class NavigationPolicy {
  constructor() {
    this._webvpnEnabled = false;
  }

  get webvpnEnabled() {
    return this._webvpnEnabled;
  }

  configure(service, { webvpn = false } = {}) {
    this._webvpnEnabled = service === "info" && Boolean(webvpn);
  }

  allows(url) {
    if (allowed(url)) return true;
    if (!this._webvpnEnabled) return false;
    return isOauthAuthUrl(url) || isWebvpnPortalUrl(url);
  }
}

export function checkLoginPage(text, { webvpn = false } = {}) {
  const content = String(text ?? "");
  const head = content.slice(0, 500);
  if (head.includes("登录超时") || head.includes("请重新登录")) {
    throw new LoginRequired("学校登录已过期，请重试并完成认证。", { webvpn });
  }
  if (content.includes("<")) {
    const { document } = parseHTML(content);
    if (document.querySelector('input[type="password"], form[action*="login" i], #loginButtonId')) {
      throw new LoginRequired("学校返回了登录页，请重试并完成认证。", { webvpn });
    }
  }
}

export function createServiceClient({ service, headers = {}, fetcher, signal } = {}) {
  const allowedOrigins = ORIGINS[service];
  if (!allowedOrigins) {
    throw new ServiceError("没有此项学校服务。");
  }
  const allowedWebvpnPrefixes = new Set();
  const baseHeaders = { ...headers };

  async function request(method, url, { params, json, form, headers: extraHeaders = {} } = {}) {
    const resolved = new URL(url, allowedOrigins[0]);
    if (params) {
      for (const [key, value] of Object.entries(params)) {
        resolved.searchParams.set(key, String(value));
      }
    }
    const finalUrl = resolved.toString();
    const reqOrigin = origin(finalUrl);
    if (!allowedOrigins.includes(reqOrigin)) {
      throw new ServiceError("查询地址超出当前学校服务的范围。");
    }
    if (service === "courses") {
      if (reqOrigin === OAUTH && lbredirectHost(finalUrl, [REGISTRAR_HOST]) === null) {
        throw new ServiceError("查询地址超出当前学校服务的范围。");
      }
      if (reqOrigin === WEBVPN && !allowedWebvpnPrefixes.has(webvpnPrefix(finalUrl))) {
        throw new ServiceError("查询地址超出当前学校服务的范围。");
      }
    }

    const reqHeaders = { ...baseHeaders, ...extraHeaders };
    let body;
    if (json !== undefined) {
      reqHeaders["Content-Type"] = "application/json";
      body = JSON.stringify(json);
    } else if (form !== undefined) {
      reqHeaders["Content-Type"] = "application/x-www-form-urlencoded;charset=UTF-8";
      body = new URLSearchParams(
        Object.entries(form).map(([k, v]) => [k, String(v)]),
      ).toString();
    }

    const res = await fetcher(finalUrl, {
      method,
      headers: reqHeaders,
      body,
      signal,
    });

    const fromWebvpn = reqOrigin === WEBVPN || reqOrigin === OAUTH;
    if (res.status === 401) {
      throw new LoginRequired("登录已过期，请重试并完成学校认证。", { webvpn: fromWebvpn });
    }
    if (res.status === 403) {
      throw new LoginRequired(
        "学校拒绝访问（HTTP 403）。重试将重新认证，仍失败时请检查校园网或账号权限。",
        { webvpn: fromWebvpn },
      );
    }
    const isRedirect = res.isRedirect || (res.status >= 300 && res.status < 400);
    if (isRedirect && res.location) {
      const target = new URL(res.location, finalUrl).toString();
      if (AUTH.includes(origin(target))) {
        throw new LoginRequired("学校要求重新认证，请重试。", { webvpn: fromWebvpn });
      }
      if (isWebvpnLoginUrl(target) || isOauthAuthUrl(target)) {
        throw new LoginRequired("WebVPN 登录已过期，请重试并完成认证。", { webvpn: true });
      }
    }
    if (!isRedirect && res.status >= 400) {
      throw new ServiceError(`学校服务返回 HTTP ${res.status}，请检查校园网或登录状态。`);
    }
    return {
      url: res.url || finalUrl,
      status: res.status,
      isRedirect,
      location: res.location || null,
      text: res.text ?? "",
      json() {
        return JSON.parse(this.text);
      },
    };
  }

  return {
    service,
    headers: baseHeaders,
    webvpnPrefixes: allowedWebvpnPrefixes,
    get(url, options = {}) {
      return request("GET", url, options);
    },
    post(url, options = {}) {
      return request("POST", url, options);
    },
  };
}

export async function resolveLbredirectPrefix(client, host) {
  const normalizedHost = String(host ?? "").toLowerCase();
  if (!TSINGHUA_HOST.test(normalizedHost)) {
    throw new ServiceError("学校 WebVPN 探测地址无效。");
  }
  const probe = `${OAUTH}/lb-auth/lbredirect?scheme=https&host=${encodeURIComponent(normalizedHost)}&port=443&uri=/`;
  if (lbredirectHost(probe, [normalizedHost]) !== normalizedHost) {
    throw new ServiceError("学校 WebVPN 探测地址无效。");
  }
  const redirect = await client.get(probe);
  if (!redirect.isRedirect || !redirect.location) {
    throw new ServiceError("无法获取学校 WebVPN 入口，请重试。");
  }
  const vpnTarget = new URL(redirect.location, redirect.url).toString();
  const prefix = webvpnPrefix(vpnTarget);
  if (prefix === null) {
    throw new ServiceError("学校跳转到了无效的 WebVPN 地址。");
  }
  return prefix;
}

export async function needsWebvpn(entryUrl, host, { fetcher, signal } = {}) {
  const normalizedHost = String(host ?? "").toLowerCase();
  let entry;
  try {
    entry = new URL(String(entryUrl));
  } catch {
    throw new ServiceError("学校入口地址无效。");
  }
  if (!TSINGHUA_HOST.test(normalizedHost) || entry.protocol !== "https:" || entry.host.toLowerCase() !== normalizedHost) {
    throw new ServiceError("学校入口地址无效。");
  }
  const response = await fetcher(entry.toString(), { method: "GET", headers: {}, signal });
  const isRedirect = response.isRedirect || (response.status >= 300 && response.status < 400);
  if (!isRedirect || !response.location) return false;
  const target = new URL(response.location, response.url || entry.toString()).toString();
  return lbredirectHost(target, [normalizedHost]) === normalizedHost;
}
