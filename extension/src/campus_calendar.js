import { parseHTML } from "linkedom";
import {
  LEARN,
  LoginRequired,
  REGISTRAR,
  REGISTRAR_HOST,
  ServiceError,
  WEBVPN,
  checkLoginPage,
  lbredirectHost,
  resolveLbredirectPrefix,
} from "./campus_http.js";
import { validateName } from "./campus_common.js";

const METHODS = { 本科生: "bks_jxrl_all", 研究生: "yjs_jxrl_all" };
const KINDS = { 上课: "课表", 实验: "课表", 考试: "考试", 调课: "调课" };
const CALLBACK = "thuDaysCalendar";

function formatCompactDate(dt) {
  const y = String(dt.getUTCFullYear()).padStart(4, "0");
  const m = String(dt.getUTCMonth() + 1).padStart(2, "0");
  const d = String(dt.getUTCDate()).padStart(2, "0");
  return `${y}${m}${d}`;
}

function formatIsoDate(dt) {
  const y = String(dt.getUTCFullYear()).padStart(4, "0");
  const m = String(dt.getUTCMonth() + 1).padStart(2, "0");
  const d = String(dt.getUTCDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

function parseStrictIsoDate(text) {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(text ?? "").trim());
  if (!match) return null;
  const y = Number(match[1]);
  const m = Number(match[2]);
  const d = Number(match[3]);
  const dt = new Date(Date.UTC(y, m - 1, d));
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== m - 1 || dt.getUTCDate() !== d) {
    return null;
  }
  return dt;
}

function parseClockHm(text) {
  const cleaned = String(text ?? "").trim().replace(/：/g, ":");
  const match = /^(\d{1,2}):(\d{2})$/.exec(cleaned);
  if (!match) return null;
  const hour = Number(match[1]);
  const minute = Number(match[2]);
  if (hour > 23 || minute > 59) return null;
  return `${String(hour).padStart(2, "0")}:${String(minute).padStart(2, "0")}`;
}

async function openCalendar(client) {
  const page = await client.get(`${LEARN}/f/wlxt/index/course/student/`);
  if (page.isRedirect || page.text.slice(0, 500).includes("登录超时")) {
    throw new LoginRequired("网络学堂要求重新登录，请重试。");
  }
  const { document } = parseHTML(page.text);
  const scripts = [...document.querySelectorAll("script")]
    .filter((tag) => !tag.hasAttribute("src"))
    .map((tag) => tag.textContent || "")
    .join("\n");
  const roleMatch = /\bvar\s+XSLB\s*=\s*["'](本科生|研究生)["']/.exec(scripts);
  if (!roleMatch || !Object.hasOwn(METHODS, roleMatch[1])) {
    checkLoginPage(page.text);
    throw new ServiceError("网络学堂未提供学生类别，无法选择本科生或研究生课表。");
  }
  const csrfMatch = /(?:[?&]|&amp;)_csrf=([^\s"'&<>]+)/.exec(page.text);
  if (!csrfMatch) {
    throw new LoginRequired("无法确认网络学堂登录状态，请重试。");
  }
  let csrfToken;
  try {
    csrfToken = decodeURIComponent(csrfMatch[1]);
  } catch {
    throw new LoginRequired("无法确认网络学堂登录状态，请重试。");
  }

  const response = await client.post(`${LEARN}/b/wlxt/common/auth/gnt`, {
    params: { _csrf: csrfToken },
    form: { appId: "ALL_ZHJW" },
  });
  let ticket;
  try {
    ticket = response.json();
  } catch {
    throw new LoginRequired("网络学堂未返回有效的教务登录凭证。");
  }
  if (typeof ticket !== "string" || !ticket.trim()) {
    throw new LoginRequired("网络学堂未签发教务登录凭证，请重新登录。");
  }

  let registrarBase = REGISTRAR;
  const login = await client.get(`${REGISTRAR}/j_acegi_login.do`, {
    params: { url: "/", ticket },
  });
  const vpnRedirect =
    login.isRedirect &&
    Boolean(login.location) &&
    lbredirectHost(new URL(login.location, login.url).toString(), [REGISTRAR_HOST]) !== null;
  if (vpnRedirect) {
    const prefix = await resolveLbredirectPrefix(client, REGISTRAR_HOST);
    client.webvpnPrefixes.clear();
    client.webvpnPrefixes.add(prefix);
    registrarBase = `${WEBVPN}${prefix}`;
    await client.get(`${registrarBase}/j_acegi_login.do`, {
      params: { url: "/", ticket },
    });
  } else {
    client.webvpnPrefixes.clear();
  }
  return { method: METHODS[roleMatch[1]], registrarBase };
}

function* periods(first, last) {
  let cursor = new Date(first.getTime());
  while (cursor.getTime() <= last.getTime()) {
    const end = new Date(Math.min(cursor.getTime() + 28 * 86400_000, last.getTime()));
    yield [cursor, end];
    cursor = new Date(end.getTime() + 86400_000);
  }
}

export function parseCalendarEntries(text, { webvpn = false } = {}) {
  const match = new RegExp(`^\\s*${CALLBACK}\\s*\\(([\\s\\S]*)\\)\\s*;?\\s*$`).exec(String(text ?? ""));
  if (!match) {
    checkLoginPage(text, { webvpn });
    throw new ServiceError("教务系统未返回教学日历，请确认登录状态。");
  }
  let entries;
  try {
    entries = JSON.parse(match[1]);
  } catch {
    throw new ServiceError("教务系统返回的教学日历格式有误。");
  }
  if (!Array.isArray(entries)) {
    throw new ServiceError("教务系统未返回教学日历记录列表。");
  }
  return entries;
}

function parseEvent(item, change, start, end) {
  if (!item || typeof item !== "object" || Array.isArray(item)) {
    throw new ServiceError("教学日历中有无法识别的记录。");
  }
  if (item.fl === "个人日历") return null;
  if (change) {
    const day = parseStrictIsoDate(item.rq);
    if (!day) throw new ServiceError("无法识别教务系统的校历调整。");
    let name;
    try {
      name = validateName(item.tzlx);
    } catch {
      throw new ServiceError("无法识别教务系统的校历调整。");
    }
    if (day.getUTCFullYear() !== start.getUTCFullYear()) return null;
    return [formatIsoDate(day), "", name, "调课"];
  }
  const kind = typeof item.fl === "string" && Object.hasOwn(KINDS, item.fl) ? KINDS[item.fl] : null;
  const day = parseStrictIsoDate(item.nq);
  const clock = parseClockHm(item.kssj);
  let name;
  try {
    name = validateName(item.nr);
  } catch {
    name = null;
  }
  if (!kind || !day || !clock || !name) {
    throw new ServiceError("无法识别教学日历中的课程类别、名称或上课时间。");
  }
  if (day.getTime() < start.getTime() || day.getTime() > end.getTime()) {
    throw new ServiceError("教务系统返回了日期超出查询范围的课程。");
  }
  return [formatIsoDate(day), clock, name, kind];
}

export async function courseReport(client, year) {
  const currentYear = new Date().getFullYear();
  if (!Number.isInteger(year) || year < currentYear - 9 || year > currentYear) {
    throw new ServiceError("请选择最近十年中的一年。");
  }
  const first = new Date(Date.UTC(year, 0, 1));
  const last = new Date(Date.UTC(year, 11, 31));
  const { method, registrarBase } = await openCalendar(client);
  const viaWebvpn = registrarBase !== REGISTRAR;

  const eventMap = new Map();
  for (const [start, end] of periods(first, last)) {
    const baseParams = {
      m: method,
      p_start_date: formatCompactDate(start),
      p_end_date: formatCompactDate(end),
      jsoncallback: CALLBACK,
    };
    for (const change of [false, true]) {
      const params = change ? { ...baseParams, sjtzb: "true" } : baseParams;
      const response = await client.get(`${registrarBase}/jxmh_out.do`, { params });
      if (response.isRedirect) {
        throw new LoginRequired("教务系统要求重新认证，请重试。", { webvpn: viaWebvpn });
      }
      for (const item of parseCalendarEntries(response.text, { webvpn: viaWebvpn })) {
        const event = parseEvent(item, change, start, end);
        if (event !== null) {
          eventMap.set(JSON.stringify(event), event);
        }
      }
    }
  }

  const sorted = [...eventMap.values()].sort((a, b) => {
    for (let i = 0; i < 4; i += 1) {
      if (a[i] < b[i]) return -1;
      if (a[i] > b[i]) return 1;
    }
    return 0;
  });
  const rows = sorted.map(([day, time, name, kind]) => ({
    day,
    name,
    time,
    minutes: null,
    km: null,
    kind,
  }));
  return { start: formatIsoDate(first), end: formatIsoDate(last), rows };
}
