import { ecb } from "@noble/ciphers/aes.js";
import {
  CARD,
  CardQueryRejected,
  LoginRequired,
  ServiceError,
  checkLoginPage,
} from "./campus_http.js";

export const CARD_PAGE_SIZE = 100;

const DORM_SHOWER_RE = /淋浴|洗浴|浴室|洗澡/;
const DORM_WATER_RE = /国铁科林|开水器|开水房|打水|水控|水房|饮水/;
const DORM_BOILER_RE = /开水(?:机|器|房|炉|间|费|卡|站)?$/;
const DORM_LAUNDRY_RE = /洗衣|烘干|洗烘|脱水|吹风/;
const DORM_BUILDING_RE = /公寓|宿舍|学生楼|(?:紫荆|南区|西区|北馆|东区)\d+号楼/;
const DORM_NON_FACILITY_RE = /食堂|餐厅|超市|便利店|小卖部|咖啡|面包|水果|餐饮|大伙|风味|理发|文印|打印|药房|书店/;

const UNKNOWN_MERCHANTS = new Set(["未知档口", "未知商户", "位置商户"]);
const textEncoder = new TextEncoder();
const textDecoder = new TextDecoder("utf-8", { fatal: true });

function decodeBase64(base64Text) {
  const clean = String(base64Text).replace(/\s+/g, "");
  if (typeof atob === "function") {
    const binary = atob(clean);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i += 1) {
      bytes[i] = binary.charCodeAt(i);
    }
    return bytes;
  }
  return Uint8Array.from(Buffer.from(clean, "base64"));
}

export function decryptAesEcb(encryptedData) {
  if (typeof encryptedData !== "string" || encryptedData.length <= 16) {
    throw new CardQueryRejected("校园卡加密数据长度无效。");
  }
  const key = textEncoder.encode(encryptedData.slice(0, 16));
  if (key.length !== 16) {
    throw new CardQueryRejected("校园卡解密密钥长度无效。");
  }
  const cipherBytes = decodeBase64(encryptedData.slice(16));
  if (cipherBytes.length === 0 || cipherBytes.length % 16 !== 0) {
    throw new CardQueryRejected("校园卡加密数据块长度无效。");
  }
  const plainBytes = ecb(key).decrypt(cipherBytes);
  return textDecoder.decode(plainBytes);
}

function stableJson(value) {
  if (value === null || typeof value !== "object") return JSON.stringify(value);
  if (Array.isArray(value)) return `[${value.map((item) => stableJson(item)).join(",")}]`;
  const keys = Object.keys(value).sort();
  return `{${keys.map((k) => `${JSON.stringify(k)}:${stableJson(value[k])}`).join(",")}}`;
}

function cardTransactionKey(row) {
  for (const field of ["id", "journo"]) {
    const value = row[field];
    if ((typeof value === "number" && Number.isInteger(value)) || typeof value === "string") {
      const text = String(value).trim();
      if (text) return `${field}:${text}`;
    }
  }
  const cleaned = {};
  for (const [key, value] of Object.entries(row)) {
    if (key !== "rownum_") cleaned[key] = value;
  }
  return `row:${stableJson(cleaned)}`;
}

export function checkCardPage(records, seen) {
  if (!Array.isArray(records) || !records.every((row) => row && typeof row === "object" && !Array.isArray(row))) {
    throw new CardQueryRejected("校园卡流水格式异常，无法确认查询结果。");
  }
  const page = new Set();
  for (const row of records) {
    const key = cardTransactionKey(row);
    const isRowKey = key.startsWith("row:");
    if (seen.has(key) || (!isRowKey && page.has(key))) {
      throw new CardQueryRejected("校园卡分页出现重复流水，已停止统计，请重试。");
    }
    page.add(key);
  }
  for (const key of page) {
    seen.add(key);
  }
}

export async function fetchAllRecords(fetchPage, idserial, startDate, endDate) {
  const allRecords = [];
  const seen = new Set();
  let expected = null;
  let pageNumber = 0;

  while (true) {
    const query = new URLSearchParams({
      pageNumber: String(pageNumber),
      pageSize: String(CARD_PAGE_SIZE),
      starttime: startDate,
      endtime: endDate,
      idserial,
      tradetype: "-1",
    }).toString();
    const url = `${CARD}/business/querySelfTradeList?${query}`;
    const payload = await fetchPage(url);
    if (payload && typeof payload === "object" && payload.success === false) {
      const message = payload.message;
      const detail = typeof message === "string" && /^CORE[0-9]{5}$/.test(message) ? `（${message}）` : "";
      throw new CardQueryRejected(`校园卡系统返回查询失败${detail}，未返回账单。`);
    }
    if (!payload || typeof payload !== "object" || typeof payload.data !== "string" || !payload.data) {
      throw new CardQueryRejected("校园卡系统没有返回可读取的流水数据。");
    }
    let decoded;
    try {
      decoded = JSON.parse(decryptAesEcb(payload.data));
    } catch (error) {
      if (error instanceof CardQueryRejected) throw error;
      throw new CardQueryRejected("校园卡流水解密或解析失败，请重试。");
    }
    const result = decoded?.resultData;
    const records = result?.rows;
    checkCardPage(records, seen);
    let total = result?.total ?? null;
    if (total !== null) {
      if (typeof total === "string" && /^\d+$/.test(total)) {
        total = Number(total);
      }
      if (typeof total !== "number" || !Number.isInteger(total) || total < 0) {
        throw new CardQueryRejected("校园卡流水总数无效，请重试。");
      }
    }
    if (pageNumber === 0) {
      expected = total;
    } else if (total !== expected) {
      throw new CardQueryRejected("查询期间校园卡流水总数发生变化，请重试。");
    }
    if (
      records.length > CARD_PAGE_SIZE ||
      (expected !== null && records.length !== Math.min(CARD_PAGE_SIZE, expected - allRecords.length))
    ) {
      throw new CardQueryRejected("校园卡返回的流水条数与总数不一致，请重试。");
    }
    allRecords.push(...records);
    if (allRecords.length === expected || records.length < CARD_PAGE_SIZE) {
      return allRecords;
    }
    pageNumber += 1;
  }
}

function cardPurchase(record) {
  if (!record || typeof record !== "object") return null;
  const merchant = String(record.mername ?? "").trim();
  const txname = record.txname;
  if ((txname !== undefined && txname !== null && txname !== "" && txname !== "持卡人消费") || !merchant) {
    return null;
  }
  if (UNKNOWN_MERCHANTS.has(merchant)) return null;
  const cents = record.txamt;
  if (typeof cents !== "number" || !Number.isFinite(cents) || cents <= 0 || !Number.isInteger(cents)) {
    return null;
  }
  const underscore = merchant.indexOf("_");
  const hall = underscore >= 0 ? merchant.slice(0, underscore).trim() : merchant;
  const stall = underscore >= 0 ? merchant.slice(underscore + 1).trim() : "";
  return { merchant, hall, stall, cents };
}

function dormCategory(merchant, hall, stall) {
  if (DORM_SHOWER_RE.test(merchant)) return "洗澡淋浴";
  if (DORM_WATER_RE.test(merchant) || DORM_BOILER_RE.test(stall || merchant)) return "接水饮水";
  if (DORM_LAUNDRY_RE.test(merchant)) return "洗衣烘干";
  if (DORM_BUILDING_RE.test(hall || merchant) && !DORM_NON_FACILITY_RE.test(merchant)) return "宿舍其他";
  return null;
}

function dormPurchase(record) {
  const parsed = cardPurchase(record);
  if (!parsed) return null;
  const category = dormCategory(parsed.merchant, parsed.hall, parsed.stall);
  if (!category) return null;
  const itemName = parsed.hall && parsed.stall ? `${parsed.hall} · ${parsed.stall}` : parsed.merchant;
  return { groupName: category, itemName, cents: parsed.cents };
}

function diningPurchase(record) {
  const parsed = cardPurchase(record);
  if (!parsed) return null;
  if (dormCategory(parsed.merchant, parsed.hall, parsed.stall) !== null) return null;
  return {
    groupName: parsed.hall || "未标明食堂",
    itemName: parsed.stall || "未细分档口",
    cents: parsed.cents,
  };
}

function isValidCalendarDate(year, month, day) {
  const dt = new Date(Date.UTC(year, month - 1, day));
  return dt.getUTCFullYear() === year && dt.getUTCMonth() === month - 1 && dt.getUTCDate() === day;
}

function formatDate(year, month, day) {
  return `${String(year).padStart(4, "0")}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
}

export function parseTxdate(txdate) {
  const stamp = String(txdate ?? "").trim();
  if (!stamp) return { day: null, hour: null };
  const dashed = /^(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T](\d{2})(?::\d{2}(?::\d{2})?)?)?$/.exec(stamp);
  if (dashed) {
    const year = Number(dashed[1]);
    const month = Number(dashed[2]);
    const day = Number(dashed[3]);
    if (!isValidCalendarDate(year, month, day)) {
      throw new Error("无法识别校园卡流水日期。");
    }
    const hour = dashed[4] !== undefined && Number(dashed[4]) < 24 ? dashed[4] : null;
    return { day: formatDate(year, month, day), hour };
  }
  const compact = stamp.replace(/-/g, "");
  if (compact.length >= 8 && /^\d{8}/.test(compact)) {
    const year = Number(compact.slice(0, 4));
    const month = Number(compact.slice(4, 6));
    const day = Number(compact.slice(6, 8));
    if (!isValidCalendarDate(year, month, day)) {
      throw new Error("无法识别校园卡流水日期。");
    }
    const clock = compact.slice(8).replace(/^[ T]+/, "");
    const hourStr = clock.slice(0, 2);
    const hour = /^\d{2}$/.test(hourStr) && Number(hourStr) < 24 ? hourStr : null;
    return { day: formatDate(year, month, day), hour };
  }
  throw new Error("无法识别校园卡流水日期。");
}

function compareText(a, b) {
  return a < b ? -1 : a > b ? 1 : 0;
}

function aggregateLedger(records, startDate, endDate, parseFn) {
  const vendors = new Map();
  const timeSlots = new Map();
  const monthly = new Map();

  for (const row of records) {
    const parsed = parseFn(row);
    if (!parsed) continue;
    const { groupName, itemName, cents } = parsed;
    if (!vendors.has(groupName)) vendors.set(groupName, new Map());
    const groupItems = vendors.get(groupName);
    if (!groupItems.has(itemName)) {
      groupItems.set(itemName, { name: itemName, amount: 0, count: 0 });
    }
    const entry = groupItems.get(itemName);
    entry.amount += cents;
    entry.count += 1;

    let day = null;
    let hour = null;
    try {
      ({ day, hour } = parseTxdate(row.txdate));
    } catch {
      continue;
    }
    if (!day) continue;
    const month = day.slice(0, 7);
    monthly.set(month, (monthly.get(month) ?? 0) + cents);
    const slotKey = hour !== null ? `${day}T${hour}` : day;
    if (!timeSlots.has(groupName)) timeSlots.set(groupName, {});
    const slots = timeSlots.get(groupName);
    if (!slots[slotKey]) slots[slotKey] = [0, 0];
    slots[slotKey][0] += 1;
    slots[slotKey][1] += cents;
  }

  const groups = [];
  for (const [name, entries] of vendors.entries()) {
    const stalls = [...entries.values()].sort(
      (a, b) => b.amount - a.amount || compareText(a.name, b.name),
    );
    groups.push({
      name,
      stalls,
      time_slots: timeSlots.get(name) ?? {},
      amount: stalls.reduce((sum, item) => sum + item.amount, 0),
      count: stalls.reduce((sum, item) => sum + item.count, 0),
    });
  }
  groups.sort((a, b) => b.amount - a.amount || compareText(a.name, b.name));

  const sortedMonthly = {};
  for (const month of [...monthly.keys()].sort(compareText)) {
    sortedMonthly[month] = monthly.get(month);
  }
  return {
    start: startDate,
    end: endDate,
    groups,
    monthly: sortedMonthly,
    total: groups.reduce((sum, group) => sum + group.amount, 0),
    count: groups.reduce((sum, group) => sum + group.count, 0),
  };
}

export function dormReport(records, startDate, endDate) {
  return aggregateLedger(records, startDate, endDate, dormPurchase);
}

export function diningReport(records, startDate, endDate) {
  const dining = aggregateLedger(records, startDate, endDate, diningPurchase);
  dining.dorm = dormReport(records, startDate, endDate);
  return dining;
}

function parseJsonResponse(response) {
  try {
    return response.json();
  } catch {
    checkLoginPage(response.text);
    throw new ServiceError("校园卡系统未返回可读取的数据。");
  }
}

export async function currentAccount(client) {
  const response = await client.post(`${CARD}/login/getUserInfoFromToken`, {
    json: {},
    headers: { Origin: CARD, Referer: `${CARD}/userinfo` },
  });
  if (response.isRedirect) {
    throw new LoginRequired("校园卡要求重新认证，请重试。");
  }
  const payload = parseJsonResponse(response);
  if (!payload || typeof payload !== "object" || payload.success !== true) {
    throw new LoginRequired("校园卡系统未确认登录状态，请重试。");
  }
  const info = payload.resultData;
  if (!info || typeof info !== "object") {
    throw new ServiceError("校园卡系统没有返回账户信息。");
  }
  const account = info.loginuser;
  if (String(info.logintype) !== "1" || typeof account !== "string" || !/^[A-Za-z0-9-]{5,}$/.test(account)) {
    throw new ServiceError("校园卡系统未确认本人的学工号。");
  }
  return account;
}

export async function cardReport(client, start, end) {
  const account = await currentAccount(client);
  async function fetchPage(url) {
    const parsed = new URL(url);
    const number = Number(parsed.searchParams.get("pageNumber"));
    const pageSize = Number(parsed.searchParams.get("pageSize"));
    const tradetype = parsed.searchParams.get("tradetype");
    const body = {
      currPage: number + 1,
      pageNumber: number,
      pageSize,
      starttime: start,
      endtime: end,
      idserial: account,
      tradetype,
      total: 0,
      totalPage: 1,
    };
    const response = await client.post(`${CARD}/business/querySelfTradeList`, {
      json: body,
      headers: { Origin: CARD, Referer: `${CARD}/userselftrade` },
    });
    if (response.isRedirect) {
      throw new LoginRequired("校园卡登录已过期，请重试。");
    }
    return parseJsonResponse(response);
  }
  const records = await fetchAllRecords(fetchPage, account, start, end);
  return diningReport(records, start, end);
}
