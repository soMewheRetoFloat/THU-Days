import { LoginRequired, SPORTS, ServiceError, checkLoginPage } from "./campus_http.js";
import { history, record } from "./campus_history.js";
import { MAX_ROWS } from "./campus_common.js";

const RESERVATIONS = [
  ["场馆预约", `${SPORTS}/venue/site/api/reserve/reserveRecord`],
  ["活动预约", `${SPORTS}/venue/site/api/reserve/activityRecord`],
];
const PAGE_SIZE = 10;
const LOGIN_ERRORS = new Set([
  300, 301, 401, 1030002, 1130001, 1130002, 1130008, 1130009, 11300011, 11300012, 11300013,
]);
const STATUS = {
  RESV_UNEFFECT: "未生效",
  RESV_EFFECT: "生效中",
  RESV_END: "已结束",
};

function reservationStatus(item) {
  const flags = item.resvExtendStatus;
  if (typeof flags !== "number" || !Number.isInteger(flags)) {
    throw new ServiceError("无法确认场馆预约是否取消或违约。");
  }
  if (flags & 2) return "已取消";
  if (flags & 4) return "违约";
  if (item.sceneUseType === "SPORT_PERSON") {
    const members = item.resvMemberVos;
    if (
      !Array.isArray(members) ||
      !members.length ||
      !members[0] ||
      typeof members[0] !== "object" ||
      typeof members[0].status !== "number" ||
      !Number.isInteger(members[0].status)
    ) {
      throw new ServiceError("无法确认个人预约的使用状态。");
    }
    if (members[0].status & 64) return "已取消";
    if (members[0].status & 128) return "违约";
  }
  const status = item.resvStatus;
  if (typeof status !== "string" || !Object.hasOwn(STATUS, status)) {
    throw new ServiceError("无法确认场馆预约状态。");
  }
  return STATUS[status];
}

function parseReservation(item, year, kind) {
  const status = reservationStatus(item);
  if (status !== "已结束") return null;
  const sites = item.siteVoList;
  const period = item.resvTime;
  if (
    !Array.isArray(sites) ||
    !sites.length ||
    !sites[0] ||
    typeof sites[0] !== "object" ||
    typeof sites[0].siteName !== "string" ||
    !period ||
    typeof period !== "object" ||
    typeof period.startTime !== "string"
  ) {
    throw new ServiceError(`${kind}缺少场地名称或预约开始时间。`);
  }
  return record({ name: sites[0].siteName, date: period.startTime, status }, year, kind);
}

async function fetchPage(client, kind, endpoint, number) {
  const params = {
    resvStatus: 8,
    resvExtendStatus: "",
    resvCheckStatus: "",
    orderStatus: "",
    refundStatus: "",
    orderItems: "resvBeginTime",
    orderRule: "desc",
    pageSize: PAGE_SIZE,
    pageNum: number,
  };
  if (kind === "场馆预约") {
    params.containsActivity = false;
  }
  const response = await client.post(endpoint, {
    headers: {
      "x-api-version": "2.0.0",
      "Language-Set": "CN",
      Origin: SPORTS,
      Referer: `${SPORTS}/venue/index.html`,
    },
    json: params,
  });
  if (response.isRedirect) {
    throw new LoginRequired("体育场馆要求跳转，请重试并重新认证。");
  }
  let result;
  try {
    result = response.json();
  } catch {
    checkLoginPage(response.text);
    throw new ServiceError("体育场馆系统未返回可读取的预约列表。");
  }
  if (!result || typeof result !== "object" || typeof result.code !== "number" || !Number.isInteger(result.code)) {
    throw new ServiceError("无法读取体育场馆系统返回的预约信息。");
  }
  if (result.code !== 0) {
    const errorCode = result.errorCode;
    if (typeof errorCode === "number" && Number.isInteger(errorCode) && LOGIN_ERRORS.has(errorCode)) {
      throw new LoginRequired("体育场馆登录已过期，请重新认证。");
    }
    throw new ServiceError(`体育场馆系统未接受本次${kind}查询。`);
  }
  const { count, data: items } = result;
  if (typeof count !== "number" || !Number.isInteger(count) || count < 0 || !Array.isArray(items)) {
    throw new ServiceError("无法核对体育场馆返回的预约记录数量。");
  }
  return { count, items };
}

async function* iterReservations(client, kind, endpoint) {
  let { count: total, items } = await fetchPage(client, kind, endpoint, 1);
  if (total > MAX_ROWS) {
    throw new ServiceError(`${kind}记录过多，请按年导入文件。`);
  }
  const seen = new Set();
  while (true) {
    if (items.length !== Math.min(PAGE_SIZE, total - seen.size)) {
      throw new ServiceError(`${kind}分页记录数量不完整，请重新查询。`);
    }
    for (const item of items) {
      if (!item || typeof item !== "object" || typeof item.resvUuid !== "string" || !item.resvUuid) {
        throw new ServiceError(`${kind}记录缺少预约编号。`);
      }
      if (seen.has(item.resvUuid)) {
        throw new ServiceError(`${kind}分页出现重复记录，请重新查询。`);
      }
      seen.add(item.resvUuid);
      yield item;
    }
    if (seen.size === total) return;
    const next = await fetchPage(client, kind, endpoint, Math.floor(seen.size / PAGE_SIZE) + 1);
    if (next.count !== total) {
      throw new ServiceError(`${kind}数量发生变化，请重新查询。`);
    }
    items = next.items;
  }
}

export async function venueReport(client, year) {
  if (!client.headers.token) {
    throw new LoginRequired("请先在体育场馆网站完成学校认证。");
  }
  const rows = new Map();
  for (const [kind, endpoint] of RESERVATIONS) {
    for await (const item of iterReservations(client, kind, endpoint)) {
      const entry = parseReservation(item, year, kind);
      if (entry) {
        rows.set(item.resvUuid, entry);
      }
    }
  }
  return history(year, [...rows.values()]);
}
