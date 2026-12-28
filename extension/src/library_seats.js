import { parseHTML } from "linkedom";
import { LoginRequired, SEATS, ServiceError, origin } from "./campus_http.js";

export const BOOKINGS = `${SEATS}/user/index/book`;
export const PAGE_SIZE = 5;
export const CHECK_SIZE = 20;
export const USED = "4";
export const COLUMNS = ["预约号", "预约空间", "开始时间", "结束时间", "当前状态"];
const EXPIRED = "图书馆座位登录已失效，请重试。";
const INCOMPLETE = "图书馆座位预约列表的分页不完整，请重新查询。";
const EMPTY = /^(?:暂时?|还)?(?:无|没有)(?:任何)?(?:座位)?(?:预约)?(?:数据|记录)[。!！]?$/;
const BOOKING_PATH =
  /^\/(?:index\.php\/)?user\/index\/book(?:(?:\/(?:r|p|page)\/[0-9]+)|(?:\/status\/[0-9]*)|(?:\/keyword\/[\w-]*))*(?:\.html)?\/?$/i;
const PAGE_PARAM = /\/(?:p|page)\/([0-9]+)/gi;
const SIZE_PARAM = /\/r\/([0-9]+)/gi;
const STATUS_PARAM = /\/status\/([0-9]*)/gi;

function matchAllFirstGroup(regex, text) {
  const results = [];
  const copy = new RegExp(regex.source, regex.flags);
  let match;
  while ((match = copy.exec(text)) !== null) {
    results.push(match[1]);
  }
  return results;
}

function collapseSpaces(text) {
  return String(text ?? "").trim().replace(/\s+/g, " ");
}

function nodeTextWithSpaces(node) {
  if (!node) return "";
  const chunks = [];
  function walk(current) {
    if (!current) return;
    if (current.nodeType === 3) {
      if (current.nodeValue) chunks.push(current.nodeValue);
      return;
    }
    if (current.childNodes) {
      for (const child of current.childNodes) {
        walk(child);
      }
    }
  }
  walk(node);
  return collapseSpaces(chunks.join(" "));
}

function removeSpaces(text) {
  return String(text ?? "").replace(/\s+/g, "");
}

function parseIsoDateTime(value) {
  const match = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?$/.exec(String(value ?? "").trim());
  if (!match) return null;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const hour = Number(match[4]);
  const minute = Number(match[5]);
  const second = match[6] ? Number(match[6]) : 0;
  if (hour > 23 || minute > 59 || second > 59) return null;
  const ms = Date.UTC(year, month - 1, day, hour, minute, second);
  const dt = new Date(ms);
  if (
    dt.getUTCFullYear() !== year ||
    dt.getUTCMonth() !== month - 1 ||
    dt.getUTCDate() !== day
  ) {
    return null;
  }
  return {
    ms,
    day: `${match[1]}-${match[2]}-${match[3]}`,
    clock: `${match[4]}:${match[5]}:${String(second).padStart(2, "0")}`,
  };
}

export function parsePlace(value) {
  const cleaned = collapseSpaces(value).replace(/：/g, ":");
  const colonIdx = cleaned.lastIndexOf(":");
  const location = colonIdx >= 0 ? cleaned.slice(0, colonIdx) : cleaned;
  const seat = colonIdx >= 0 ? cleaned.slice(colonIdx + 1) : "未标注座位";
  const dashIdx = location.indexOf("-");
  const hall = dashIdx >= 0 ? location.slice(0, dashIdx).trim() : location.trim();
  const room = dashIdx >= 0 ? location.slice(dashIdx + 1).trim().replace(/-/g, " · ") : "";
  return [hall || "未标注场馆", room || "未标注区域", seat.trim() || "未标注座位"];
}

function* iterReservations(headers, rows, seen) {
  const indexes = COLUMNS.map((name) => headers.indexOf(name));
  const maxIndex = Math.max(...indexes);
  for (const cells of rows) {
    if (cells.length <= maxIndex) {
      throw new ServiceError("图书馆座位预约记录缺少必要字段。");
    }
    const [number, place, start, end, status] = indexes.map((idx) => cells[idx].trim());
    if (!status) {
      throw new ServiceError("座位预约缺少使用状态，无法核对记录。");
    }
    const key = JSON.stringify([number, place, start, end]);
    if (seen.has(key)) {
      throw new ServiceError("图书馆座位预约分页出现重复记录，请重新查询。");
    }
    seen.add(key);
    yield { key, place, start, end, status: removeSpaces(status) };
  }
}

export function reservationRows(headers, rows, startDate, endDate, seen) {
  const result = [];
  for (const { place, start, end, status } of iterReservations(headers, rows, seen)) {
    if (status !== "已使用") {
      throw new ServiceError("座位系统返回的记录与「已使用」筛选条件不符，请重新查询。");
    }
    const begin = parseIsoDateTime(start);
    const finish = parseIsoDateTime(end);
    if (!begin || !finish) {
      throw new ServiceError("无法识别图书馆座位预约的开始或结束时间。");
    }
    if (finish.ms < begin.ms) {
      throw new ServiceError("图书馆座位预约的结束时间早于开始时间。");
    }
    if (begin.day < startDate || begin.day > endDate) continue;
    const [hall, room, seat] = parsePlace(place);
    result.push([begin.day, begin.clock, seat, finish.clock, hall, room, finish.day]);
  }
  return result;
}

export function readReservations(document) {
  const tables = [...document.querySelectorAll("table")].filter((table) =>
    (table.textContent || "").includes("预约空间"),
  );
  const login =
    Boolean(document.querySelector('input[type="password"], form[action*="login" i]')) ||
    [...document.querySelectorAll("a")].some((a) => {
      const label = (a.textContent || "").trim();
      return label === "登录" || label === "统一登录";
    });
  if (!tables.length && login) {
    throw new LoginRequired(EXPIRED);
  }
  if (
    tables.length !== 1 ||
    tables[0].getAttribute("aria-busy") === "true" ||
    Boolean(tables[0].querySelector('[aria-busy="true"]'))
  ) {
    throw new ServiceError("未能确认图书馆座位预约列表，请重新查询。");
  }
  const rows = [...tables[0].querySelectorAll("tr")].map((row) =>
    [...row.children]
      .filter((child) => child.tagName === "TH" || child.tagName === "TD")
      .map((cell) => nodeTextWithSpaces(cell)),
  );
  if (!rows.length || COLUMNS.some((name) => rows[0].filter((col) => col === name).length !== 1)) {
    throw new ServiceError("图书馆预约列表的列名已变化，无法确认预约记录。");
  }
  const [headers, ...records] = rows;
  const empty = records.length === 1 && records[0].length === 1 && EMPTY.test(records[0][0]);
  if ((empty || !records.length) && login) {
    throw new LoginRequired(EXPIRED);
  }
  if (empty) return { headers, records: [] };

  const pager = document.querySelector(".pagination");
  if (
    !records.length &&
    document.querySelector('select[name="status"]') &&
    pager &&
    !pager.querySelector("a") &&
    (!(pager.textContent || "").trim() || Boolean(pager.querySelector(".rows")))
  ) {
    return { headers, records: [] };
  }
  if (!records.length || records.some((record) => record.length !== headers.length)) {
    throw new ServiceError("图书馆座位预约列表没有完整记录或明确的空列表提示。");
  }
  return { headers, records };
}

function isBookingUrl(urlObj) {
  return origin(urlObj.toString()) === SEATS && BOOKING_PATH.test(urlObj.pathname);
}

function pageSizes(urlObj) {
  return [...matchAllFirstGroup(SIZE_PARAM, urlObj.pathname), ...urlObj.searchParams.getAll("r")];
}

function statuses(urlObj) {
  return [...matchAllFirstGroup(STATUS_PARAM, urlObj.pathname), ...urlObj.searchParams.getAll("status")];
}

export function bookingTarget(currentUrl, href, number, { redirect = false } = {}) {
  const base = currentUrl instanceof URL ? currentUrl : new URL(String(currentUrl));
  let target;
  try {
    target = new URL(String(href), base);
  } catch {
    if (redirect) throw new LoginRequired(EXPIRED);
    throw new ServiceError("无法确认图书馆座位预约列表的下一页。");
  }
  target.hash = "";
  if (target.protocol === "http:" && !target.port) {
    target.protocol = "https:";
  }
  if (!isBookingUrl(target)) {
    if (redirect) throw new LoginRequired(EXPIRED);
    throw new ServiceError("无法确认图书馆座位预约列表的下一页。");
  }
  const pages = matchAllFirstGroup(PAGE_PARAM, target.pathname);
  for (const [key, value] of target.searchParams.entries()) {
    if (key.toLowerCase() === "p" || key.toLowerCase() === "page") {
      pages.push(value);
    }
  }
  if ((!pages.length && number !== 1) || pages.some((value) => value !== String(number))) {
    throw new ServiceError(INCOMPLETE);
  }
  const sizes = pageSizes(target);
  const current = pageSizes(base);
  const size = current[0] ?? String(PAGE_SIZE);
  if (sizes.some((value) => value !== size)) {
    throw new ServiceError(INCOMPLETE);
  }
  if (!sizes.length && current.length) {
    target.searchParams.set("r", size);
  }
  const baseStatuses = statuses(base);
  if (baseStatuses.length === 1 && baseStatuses[0] === USED) {
    const targetStatuses = statuses(target);
    if (!targetStatuses.length) {
      target.searchParams.set("status", USED);
    } else if (targetStatuses.length !== 1 || targetStatuses[0] !== USED) {
      throw new ServiceError(INCOMPLETE);
    }
  }
  return target;
}

function isDisabledNode(link) {
  let node = link;
  while (node && node.nodeType === 1) {
    if (
      node.hasAttribute("disabled") ||
      (node.getAttribute("class") || "").split(/\s+/).includes("disabled") ||
      node.getAttribute("aria-disabled") === "true"
    ) {
      return true;
    }
    node = node.parentElement;
  }
  return false;
}

function nextPage(document, currentUrl, number, last, required, empty) {
  const pager = document.querySelector(".pagination, .pages, .pager");
  if (pager) {
    const current = pager.querySelector('.active, .current, [aria-current="page"]');
    if (current && (current.textContent || "").trim() !== String(number)) {
      throw new ServiceError(INCOMPLETE);
    }
  }
  const totals = new Set();
  const fullText = nodeTextWithSpaces(document.documentElement || document.body);
  for (const match of fullText.matchAll(/(?:共|\d+\s*\/)\s*(\d+)\s*页/g)) {
    totals.add(Number(match[1]));
  }
  if (last !== null) totals.add(last);
  if (totals.size > 1) throw new ServiceError(INCOMPLETE);
  const resolvedLast = totals.size === 1 ? [...totals][0] : null;
  if (resolvedLast !== null && number > resolvedLast && !(empty && number === 1 && resolvedLast === 0)) {
    throw new ServiceError(INCOMPLETE);
  }

  const numbered = new Map();
  let forward = null;
  const scope = pager || document;
  for (const link of scope.querySelectorAll("a")) {
    if (isDisabledNode(link)) continue;
    const label = (link.textContent || "").trim() || (link.getAttribute("aria-label") || "").trim();
    const href = link.getAttribute("href") || "";
    if (/^\d+$/.test(label) && (pager || /(?:[?&](?:page|p)=|\/(?:page|p)\/)\d+/i.test(href))) {
      numbered.set(Number(label), link);
    }
    const rels = (link.getAttribute("rel") || "").split(/\s+/);
    if (rels.includes("next") || /^(?:下一?页|[>›])$/.test(label)) {
      forward = link;
    } else if (!forward && /^[>›»]+$/.test(label)) {
      forward = link;
    }
  }
  const nextRequired = Math.max(required, ...numbered.keys());
  const successor = numbered.get(number + 1) || forward;
  if (!successor) {
    if ((resolvedLast && number < resolvedLast) || number < nextRequired) {
      throw new ServiceError(INCOMPLETE);
    }
    return { target: null, last: resolvedLast, required: nextRequired };
  }
  const href = (successor.getAttribute("href") || "").trim();
  if (empty || number === resolvedLast || !href || href.startsWith("#")) {
    throw new ServiceError(INCOMPLETE);
  }
  const target = bookingTarget(currentUrl, href, number + 1);
  return { target, last: resolvedLast, required: nextRequired };
}

function needsConfirmation(size, received, count, expected, last, more) {
  if (count > size || (more && count !== size) || (received > 0 && count === 0)) {
    throw new ServiceError(INCOMPLETE);
  }
  if (expected !== null) {
    if (count !== Math.min(size, expected - received) || more !== (received + count < expected)) {
      throw new ServiceError(INCOMPLETE);
    }
  }
  return count === 0 || (!more && expected === null && last === null && count === size);
}

async function* iterPages(client, { usedOnly }) {
  const size = usedOnly ? PAGE_SIZE : CHECK_SIZE;
  let url = new URL(BOOKINGS);
  if (usedOnly) url.searchParams.set("status", USED);
  url.searchParams.set("r", String(size));

  let number = 1;
  let last = null;
  let required = 1;
  let expected = null;
  const visited = new Set();
  let received = 0;

  while (url !== null) {
    if (!usedOnly && statuses(url).some(Boolean)) {
      throw new ServiceError("核对全部预约时学校返回了带状态筛选的链接，无法确认自习记录。");
    }
    const key = url.toString();
    if (visited.has(key)) {
      throw new ServiceError("图书馆座位预约列表的分页地址重复，请重新查询。");
    }
    visited.add(key);

    const response = await client.get(key);
    if (response.isRedirect) {
      if (!response.location) throw new LoginRequired(EXPIRED);
      url = bookingTarget(url, response.location, number, { redirect: true });
      continue;
    }
    const responseUrl = new URL(response.url || key);
    if (!isBookingUrl(responseUrl) || response.status === 401) {
      throw new LoginRequired(EXPIRED);
    }
    const { document } = parseHTML(response.text);
    const { headers, records } = readReservations(document);
    const selected = document.querySelector('select[name="status"] option[selected]');
    if (
      usedOnly &&
      (!selected ||
        selected.getAttribute("value") !== USED ||
        removeSpaces(selected.textContent || "") !== "已使用")
    ) {
      throw new ServiceError("座位系统没有确认「已使用」筛选条件，请重新查询。");
    }
    if (
      !usedOnly &&
      selected &&
      selected.getAttribute("value") &&
      !(selected.textContent || "").includes("全部")
    ) {
      throw new ServiceError("座位系统没有返回全部状态的预约，无法核对记录。");
    }
    const countNode = document.querySelector(".pagination .rows");
    if (countNode) {
      const match = /共\s*(\d+)\s*条/.exec((countNode.textContent || "").trim());
      if (!match || (expected !== null && Number(match[1]) !== expected)) {
        throw new ServiceError("座位预约总数无法核对或已发生变化，请重新查询。");
      }
      expected = Number(match[1]);
    }
    const next = nextPage(document, responseUrl, number, last, required, !records.length);
    url = next.target;
    last = next.last;
    required = next.required;
    const uncertain = needsConfirmation(size, received, records.length, expected, last, url !== null);
    received += records.length;
    yield { headers, rows: records, uncertain };
    number += 1;
  }
}

async function verifyUsed(client, used) {
  const seen = new Set();
  const confirmed = new Set();
  for await (const { headers, rows, uncertain } of iterPages(client, { usedOnly: false })) {
    if (uncertain && rows.length) {
      throw new ServiceError("全部预约的末页已满，学校未提供总数或后续页码，无法核对自习记录。");
    }
    for (const { key, status } of iterReservations(headers, rows, seen)) {
      if (status === "已使用") confirmed.add(key);
    }
  }
  const sameSize = confirmed.size === used.size;
  const sameEntries = sameSize && [...used].every((key) => confirmed.has(key));
  if (!sameEntries) {
    throw new ServiceError(
      `座位系统的两份预约列表不一致。筛选后有 ${used.size} 条，全部预约中有 ${confirmed.size} 条已使用，请重新查询。`,
    );
  }
  return seen.size;
}

function compareRows(a, b) {
  for (let i = 0; i < Math.min(a.length, b.length); i += 1) {
    if (a[i] < b[i]) return -1;
    if (a[i] > b[i]) return 1;
  }
  return a.length - b.length;
}

export async function libraryReport(client, startDate, endDate) {
  const seen = new Set();
  const result = [];
  let pages = 0;
  let uncertain = false;
  for await (const page of iterPages(client, { usedOnly: true })) {
    pages += 1;
    uncertain = page.uncertain;
    result.push(...reservationRows(page.headers, page.rows, startDate, endDate, seen));
  }
  const summary = { pages, used: seen.size };
  if (uncertain) {
    summary.checked_total = await verifyUsed(client, seen);
  }
  result.sort(compareRows);
  return { start: startDate, end: endDate, rows: result, summary };
}
