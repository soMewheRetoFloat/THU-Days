import { DISCOVERY, LoginRequired, ServiceError, checkLoginPage } from "./campus_http.js";
import { MAX_ROWS, parseDateTime, validateName } from "./campus_common.js";

export function history(year, rows) {
  const sorted = [...rows].sort((a, b) => {
    if (a.day !== b.day) return a.day < b.day ? -1 : 1;
    if (a.time !== b.time) return a.time < b.time ? -1 : 1;
    return 0;
  });
  return { start: `${year}-01-01`, end: `${year}-12-31`, rows: sorted };
}

export function record(values, year, kind) {
  if (kind === "场馆预约" || kind === "活动预约") {
    const status = values.status;
    if (status === "未生效" || status === "生效中" || status === "违约" || status === "已取消") {
      return null;
    }
    if (status !== "已结束") {
      throw new ServiceError(`无法确认${kind}状态。`);
    }
  }
  let stamp = String(values.date ?? "").trim().replace(/\s+/g, " ");
  if (kind === "场馆预约" || kind === "活动预约") {
    stamp = stamp.replace(/(?<=\d)\s*[-–—~至]\s*\d{1,2}:\d{2}(?::\d{2})?$/, "");
  }
  let day;
  let clock;
  let name;
  try {
    ({ day, clock } = parseDateTime(stamp, null));
    name = validateName(values.name);
  } catch {
    throw new ServiceError(`${kind}记录缺少有效的日期或名称。`);
  }
  if (Number(day.slice(0, 4)) === year) {
    return { day, name, time: clock, minutes: null, km: null, kind };
  }
  return null;
}

async function fetchBookPage(client, endpoint, source, data) {
  const response = await client.post(`${DISCOVERY}/tsinghuasearch/primo/${endpoint}`, {
    form: data,
    headers: {
      Origin: DISCOVERY,
      Referer: `${DISCOVERY}/entrance/myLibEntrance/myLibIndex/${source}`,
    },
  });
  if (response.isRedirect) {
    throw new LoginRequired("图书馆要求重新登录，请重试。");
  }
  let payload;
  try {
    payload = response.json();
  } catch {
    checkLoginPage(response.text);
    throw new ServiceError("图书馆没有返回借阅清单。");
  }
  if (payload && typeof payload === "object" && (payload.code === 401 || payload.code === 403)) {
    throw new LoginRequired("图书馆登录已失效，请重试。");
  }
  if (!payload || typeof payload !== "object" || payload.code !== 200) {
    throw new ServiceError("图书馆未接受本次借阅查询。");
  }
  return payload;
}

async function* iterCurrentLoans(client) {
  const size = 10;
  let offset = 1;
  const seen = new Set();
  while (true) {
    const payload = await fetchBookPage(client, "loans", "myLibBorrowNow", {
      lang: "zh_CN",
      offset,
      bulk: size,
      type: "active",
    });
    const result = payload.data;
    if (!result || typeof result !== "object" || (result.status !== "ok" && result.status !== "success")) {
      throw new ServiceError("图书馆未确认当前借阅查询成功。");
    }
    const loans = result.data && typeof result.data === "object" ? result.data.loans : null;
    const showmore = loans?.showmore;
    const validShowmore =
      Array.isArray(showmore) && showmore.length === 1 && (showmore[0] === "Y" || showmore[0] === "N");
    if (!loans || typeof loans !== "object" || !validShowmore) {
      throw new ServiceError("无法确认当前借阅的分页信息。");
    }
    const items = loans.loan;
    const more = showmore[0] === "Y";
    if (
      !Array.isArray(items) ||
      items.length > size ||
      (more && items.length !== size) ||
      (offset > 1 && !items.length) ||
      seen.size + items.length > MAX_ROWS
    ) {
      throw new ServiceError("当前借阅分页数量异常，请重新查询。");
    }
    for (const item of items) {
      if (!item || typeof item !== "object" || typeof item.loandate !== "string") {
        throw new ServiceError("当前借阅缺少借出日期。");
      }
      const number = item.loanid;
      const validNumber =
        (typeof number === "number" && Number.isInteger(number)) || typeof number === "string";
      if (!validNumber || !String(number).trim()) {
        throw new ServiceError("当前借阅缺少借阅编号。");
      }
      const id = String(number);
      if (seen.has(id)) {
        throw new ServiceError("当前借阅分页出现重复记录，请重新查询。");
      }
      seen.add(id);
      yield item;
    }
    if (!more) return;
    offset += size;
  }
}

function stableJson(value) {
  if (value === null || typeof value !== "object") return JSON.stringify(value);
  if (Array.isArray(value)) return `[${value.map((item) => stableJson(item)).join(",")}]`;
  const keys = Object.keys(value).sort();
  return `{${keys.map((k) => `${JSON.stringify(k)}:${stableJson(value[k])}`).join(",")}}`;
}

function historyKey(item) {
  if (
    !item ||
    typeof item !== "object" ||
    typeof item.loandate !== "string" ||
    typeof item.booktitle !== "string"
  ) {
    throw new ServiceError("借阅历史缺少借出日期或书名。");
  }
  const number = item.loanid;
  if (
    ((typeof number === "number" && Number.isInteger(number)) || typeof number === "string") &&
    String(number).trim()
  ) {
    return { kind: "loanid", key: `loanid:${String(number).trim()}` };
  }
  const barcode = item.barcode;
  if (
    ((typeof barcode === "number" && Number.isInteger(barcode)) || typeof barcode === "string") &&
    String(barcode).trim()
  ) {
    return {
      kind: "barcode",
      key: JSON.stringify(["barcode", String(barcode).trim(), item.loandate, String(item.returntime || "")]),
    };
  }
  return { kind: "row", key: `row:${stableJson(item)}` };
}

async function* iterPastLoans(client, account) {
  const seen = new Set();
  let page = 1;
  const size = 20;
  let total = null;
  let processed = 0;

  while (true) {
    const payload = await fetchBookPage(client, "listUserLoanhistory", "myBorrowEntrance/myBorrowList", {
      accountid: account,
      pageNo: page,
      pageSize: size,
    });
    const items = payload.data;
    const count = payload.total;
    if (typeof count !== "number" || !Number.isInteger(count) || count < 0 || count > MAX_ROWS || !Array.isArray(items)) {
      throw new ServiceError("无法核对借阅清单总数。");
    }
    if (total === null) total = count;
    if (total !== count || items.length !== Math.min(size, total - processed)) {
      throw new ServiceError("借阅清单分页数量与总数不符，请重新查询。");
    }
    const pageKeys = new Set();
    for (const item of items) {
      const { kind, key } = historyKey(item);
      if (seen.has(key) || (kind === "loanid" && pageKeys.has(key))) {
        throw new ServiceError("借阅历史分页出现重复记录，请重新查询。");
      }
      pageKeys.add(key);
    }
    for (const key of pageKeys) seen.add(key);
    for (const item of items) yield item;
    processed += items.length;
    if (processed === total) return;
    page += 1;
  }
}

export async function bookReport(client, year, account) {
  if (!account || !client.headers.PrimoAuthorization) {
    throw new LoginRequired("请先在图书馆完成学校认证。");
  }
  const rows = [];
  const current = new Map();
  for await (const item of iterCurrentLoans(client)) {
    const entry = record({ date: item.loandate, name: item.title }, year, "借阅中");
    if (entry) {
      rows.push(entry);
      const key = JSON.stringify([entry.day, entry.name]);
      current.set(key, (current.get(key) ?? 0) + 1);
    }
  }
  for await (const item of iterPastLoans(client, account)) {
    const entry = record({ date: item.loandate, name: item.booktitle }, year, "借阅历史");
    if (entry) {
      const key = JSON.stringify([entry.day, entry.name]);
      const count = current.get(key) ?? 0;
      if (!item.returntime && count > 0) {
        current.set(key, count - 1);
      } else {
        rows.push(entry);
      }
    }
  }
  return history(year, rows);
}
