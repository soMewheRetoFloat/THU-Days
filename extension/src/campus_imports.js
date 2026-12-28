import { Uint8ArrayReader, ZipReader, configure as configureZip } from "@zip.js/zip.js";
import { zipSync } from "fflate";
import ICAL from "ical.js";
import Papa from "papaparse";
import { readSheet } from "read-excel-file/universal-single-thread";
import {
  MAX_ROWS,
  formatYmd,
  parseDateTime,
  toShanghaiParts,
  validateName,
} from "./campus_common.js";

configureZip({ useWebWorkers: false });

export { MAX_ROWS, parseDateTime, validateName };
export const MAX_COLUMNS = 128;
export const MAX_FILE_BYTES = 5 * 1024 * 1024;
export const MAX_EXCEL_BYTES = 32 * 1024 * 1024;
export const MAX_ZIP_ENTRIES = 1000;
const MAX_EXPANSION_STEPS = 50_000;

const MONTH_DAYS = {
  1: 31, 2: 29, 3: 31, 4: 30, 5: 31, 6: 30,
  7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31,
};
const WEEKDAY_CODES = ["SU", "MO", "TU", "WE", "TH", "FR", "SA"];
const ALLOWED_RULE_KEYS = new Set([
  "FREQ", "INTERVAL", "COUNT", "UNTIL", "BYDAY", "BYMONTH",
  "BYMONTHDAY", "BYHOUR", "BYMINUTE", "BYSECOND", "WKST",
]);
const RULE_SPAN_YEARS = { DAILY: 10, WEEKLY: 30, MONTHLY: 100, YEARLY: 100 };
const MAX_INTERVAL_BY_FREQ = { DAILY: 3660, WEEKLY: 1590, MONTHLY: 1200, YEARLY: 100 };
const BYDAY_PATTERN = /^(?:([+-]?[1-5]))?(MO|TU|WE|TH|FR|SA|SU)$/;
const RESERVED_TZIDS = new Set(["UTC", "Z", "GMT", "FLOATING"]);
const TZ_PROP_NAMES = ["dtstart", "dtend", "exdate", "rdate", "recurrence-id"];

class ZipValidationError extends Error {}

const NAMES = {
  courses: ["课程名称", "课程名", "课程", "科目", "course", "summary"],
  sports: ["运动项目", "运动类型", "运动名称", "运动", "项目", "活动类型", "sport", "activity"],
  books: ["书名", "题名", "图书名称", "图书名", "书刊名", "题名与责任者", "title", "book"],
};
const DATES = {
  courses: ["上课日期", "课程日期", "开课日期"],
  sports: ["运动日期", "活动日期"],
  books: ["借阅日期", "借出日期", "借书日期"],
};
const TIMES = {
  courses: ["上课时间", "课程时间"],
  sports: ["运动时间", "活动时间"],
  books: ["借阅时间", "借出时间", "借书时间"],
};

function parseNumber(value, { minutes = false } = {}) {
  if (value === null || value === undefined) return null;
  const message = minutes ? "时长应为非负整数，单位为分钟" : "距离应为非负数字，单位为公里";
  if (typeof value === "boolean") throw new Error(message);
  const text = String(value).trim();
  if (!text) return null;
  const num = Number(text);
  if (!Number.isFinite(num) || num < 0 || (minutes && !Number.isInteger(num))) {
    throw new Error(message);
  }
  return minutes ? Math.trunc(num) : num;
}

function detectColumns(module, row) {
  const labels = row.map((cell) =>
    String(cell ?? "")
      .normalize("NFKC")
      .toLowerCase()
      .replace(/ /g, ""),
  );

  function find(...aliases) {
    for (const alias of aliases) {
      let count = 0;
      let idx = -1;
      for (let i = 0; i < labels.length; i += 1) {
        if (labels[i] === alias) {
          count += 1;
          if (idx === -1) idx = i;
        }
      }
      if (count > 1) throw new Error(`“${alias}”列重复，请只保留一列`);
      if (count === 1) return idx;
    }
    return null;
  }

  let day = find(...DATES[module], "日期", "开始日期", "date", "day");
  let clock = find(...TIMES[module], "开始时间", "时间", "time", "datetime");
  if (day === null) {
    day = clock;
    clock = null;
  }
  const name = find(...NAMES[module], "名称", "name");
  if (day === null || name === null) {
    throw new Error(`表头需要“日期”和“${NAMES[module][0]}”两列`);
  }
  return {
    stamp: day,
    clock,
    name,
    minutes: find("时长(分钟)", "时长(分)", "运动时长(分钟)", "时长", "分钟", "minutes"),
    km: find("距离(公里)", "距离(km)", "运动距离(公里)", "距离", "公里", "km"),
  };
}

function parseTable(module, rows, year) {
  let columns = null;
  let width = 0;
  const records = [];
  let index = 0;

  for (const rawRow of rows) {
    index += 1;
    if (index > MAX_ROWS + 1) {
      throw new Error(`表格不能超过 ${MAX_ROWS} 行数据`);
    }
    if (rawRow.length > MAX_COLUMNS) {
      throw new Error(`第 ${index} 行超过 ${MAX_COLUMNS} 列，请只保留需要的列`);
    }
    const row = rawRow.map((value) =>
      value === null || value === undefined || !String(value).trim() ? null : value,
    );
    if (!row.some((value) => value !== null)) continue;

    try {
      if (columns === null) {
        columns = detectColumns(module, row);
        width = row.length;
        continue;
      }
      if (row.length > width && row.slice(width).some((value) => value !== null)) {
        throw new Error("数据列数超过表头列数，请检查分隔符");
      }
      const field = (idx) => (idx !== null && idx < row.length ? row[idx] : null);
      const { day, clock } = parseDateTime(field(columns.stamp), field(columns.clock));
      let rawName = field(columns.name);
      if (typeof rawName === "number" && Number.isFinite(rawName)) {
        rawName = Number.isInteger(rawName) ? String(Math.trunc(rawName)) : String(rawName);
      }
      const name = validateName(rawName);
      const minutes = parseNumber(field(columns.minutes), { minutes: true });
      const km = parseNumber(field(columns.km));
      if (Number(day.slice(0, 4)) === year) {
        records.push({ day, name, minutes, km, time: clock });
      }
    } catch (error) {
      throw new Error(`第 ${index} 行，${error.message}`);
    }
  }
  if (columns === null) {
    throw new Error("表格为空，请检查首行表头");
  }
  return records;
}

function decodeUtf8Strict(bytes) {
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let text;
  try {
    text = decoder.decode(bytes);
  } catch {
    throw new Error("请将表格另存为 UTF-8 格式，或使用 XLSX 文件");
  }
  return text.startsWith("\uFEFF") ? text.slice(1) : text;
}

function parseDelimitedRows(bytes, delimiter) {
  const text = decodeUtf8Strict(bytes);
  const parsed = Papa.parse(text, {
    delimiter,
    skipEmptyLines: false,
    header: false,
  });
  const fatalError = parsed.errors.find(
    (err) => err.code === "InvalidQuotes" || err.code === "MissingQuotes" || err.code === "UndetectableDelimiter",
  );
  if (fatalError) {
    const line = (fatalError.row ?? 0) + 1;
    throw new Error(`第 ${line} 行格式错误，请检查引号和分隔符`);
  }
  return parsed.data;
}

async function sanitizeExcelZip(bytes) {
  if (bytes.byteLength < 4) {
    throw new Error("请使用有效的 XLSX 工作簿");
  }
  const reader = new ZipReader(new Uint8ArrayReader(bytes));
  const cleanFiles = Object.create(null);
  let actualBytes = 0;

  try {
    const entries = await reader.getEntries();
    if (!entries.length) {
      throw new ZipValidationError("请使用有效的 XLSX 工作簿");
    }
    if (entries.length > MAX_ZIP_ENTRIES) {
      throw new ZipValidationError("工作簿过大，请只导出需要的工作表");
    }

    let declaredBytes = 0;
    for (const entry of entries) {
      if (entry.encrypted) {
        throw new ZipValidationError("请导出未加密的工作簿");
      }
      if (entry.compressionMethod !== 0 && entry.compressionMethod !== 8) {
        throw new ZipValidationError("工作簿使用了不支持的压缩格式，请重新另存为标准 XLSX 文件");
      }
      if (typeof entry.uncompressedSize === "number" && entry.uncompressedSize >= 0) {
        declaredBytes += entry.uncompressedSize;
        if (declaredBytes > MAX_EXCEL_BYTES) {
          throw new ZipValidationError("工作簿过大，请只导出需要的工作表");
        }
      }
    }

    for (const entry of entries) {
      if (entry.directory) continue;
      if (entry.filename in cleanFiles) {
        throw new ZipValidationError("请使用有效的 XLSX 工作簿");
      }
      const chunks = [];
      let entrySize = 0;
      const controller = new AbortController();
      let limitError = null;
      const sink = new WritableStream({
        write(chunk) {
          actualBytes += chunk.byteLength;
          if (actualBytes > MAX_EXCEL_BYTES) {
            limitError = new ZipValidationError("工作簿过大，请只导出需要的工作表");
            controller.abort(limitError);
            throw limitError;
          }
          chunks.push(chunk);
          entrySize += chunk.byteLength;
        },
      });
      try {
        await entry.getData(sink, { signal: controller.signal });
      } catch (error) {
        if (limitError) throw limitError;
        throw error;
      }
      const merged = new Uint8Array(entrySize);
      let offset = 0;
      for (const chunk of chunks) {
        merged.set(chunk, offset);
        offset += chunk.byteLength;
      }
      cleanFiles[entry.filename] = merged;
    }

    return zipSync(cleanFiles, { level: 0 });
  } catch (error) {
    if (error instanceof ZipValidationError) throw error;
    throw new Error("请使用有效的 XLSX 工作簿");
  } finally {
    await reader.close().catch(() => {});
  }
}

async function parseExcelRows(bytes) {
  const cleanBytes = await sanitizeExcelZip(bytes);
  try {
    return await readSheet(cleanBytes, 1);
  } catch {
    throw new Error("无法读取第一个工作表，请将其另存为 XLSX 或 CSV");
  }
}

function createIanaTimezone(ianaTz) {
  const formatter = new Intl.DateTimeFormat("en-CA", {
    timeZone: ianaTz,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  });
  function offsetAt(utcMs) {
    const parts = {};
    for (const part of formatter.formatToParts(new Date(utcMs))) {
      if (part.type !== "literal") parts[part.type] = part.value;
    }
    const hour = Number(parts.hour) % 24;
    const asUtc = Date.UTC(
      Number(parts.year),
      Number(parts.month) - 1,
      Number(parts.day),
      hour,
      Number(parts.minute),
      Number(parts.second),
    );
    return (asUtc - utcMs) / 1000;
  }
  const tz = new ICAL.Timezone({ tzid: ianaTz });
  tz.utcOffset = (tt) => {
    const wallAsUtc = Date.UTC(tt.year, tt.month - 1, tt.day, tt.hour, tt.minute, tt.second);
    const off1 = offsetAt(wallAsUtc);
    const guess1 = wallAsUtc - off1 * 1000;
    const off2 = offsetAt(guess1);
    if (off2 === off1) return Math.round(off2);
    const guess2 = wallAsUtc - off2 * 1000;
    return Math.round(offsetAt(guess2));
  };
  return tz;
}

function icalTimeToShanghai(timeObj) {
  if (timeObj.isDate) {
    return {
      isDate: true,
      year: timeObj.year,
      day: formatYmd(timeObj.year, timeObj.month, timeObj.day),
      clock: "",
      jsDate: new Date(Date.UTC(timeObj.year, timeObj.month - 1, timeObj.day)),
    };
  }
  const hasZone = Boolean(timeObj.zone && timeObj.zone.tzid && timeObj.zone.tzid !== "floating");
  if (hasZone) {
    const jsDate = timeObj.toJSDate();
    const sh = toShanghaiParts(jsDate);
    return {
      isDate: false,
      year: sh.year,
      day: sh.day,
      clock: sh.clock,
      jsDate,
    };
  }
  // 浮动时间按墙钟时间作为亚洲/上海本地时间。
  const ms =
    Date.UTC(timeObj.year, timeObj.month - 1, timeObj.day, timeObj.hour, timeObj.minute, timeObj.second) -
    8 * 3600_000;
  return {
    isDate: false,
    year: timeObj.year,
    day: formatYmd(timeObj.year, timeObj.month, timeObj.day),
    clock: `${String(timeObj.hour).padStart(2, "0")}:${String(timeObj.minute).padStart(2, "0")}`,
    jsDate: new Date(ms),
  };
}

function validateAndCapRrule(vevent, index, year) {
  const rruleProps = vevent.getAllProperties("rrule");
  if (!rruleProps.length) return;
  const dtstartProp = vevent.getFirstProperty("dtstart");
  const dtstart = dtstartProp.getFirstValue();
  const startLocal = icalTimeToShanghai(dtstart);
  const startWeekday = WEEKDAY_CODES[new Date(Date.UTC(dtstart.year, dtstart.month - 1, dtstart.day)).getUTCDay()];

  for (const prop of rruleProps) {
    const rawStr = String(prop.toICALString()).replace(/^RRULE(?:;[^:]*)?:/i, "").trim();
    const parts = new Map();
    for (const seg of rawStr.split(";")) {
      if (!seg) continue;
      const eq = seg.indexOf("=");
      if (eq <= 0) {
        throw new Error(`日历第 ${index} 项的重复规则不适用于课表，请按天或按周导出`);
      }
      const key = seg.slice(0, eq).toUpperCase();
      const val = seg.slice(eq + 1);
      parts.set(key, val);
    }

    const freq = (parts.get("FREQ") || "").toUpperCase();
    for (const key of parts.keys()) {
      if (!ALLOWED_RULE_KEYS.has(key)) {
        throw new Error(`日历第 ${index} 项的重复规则不适用于课表，请按天或按周导出`);
      }
    }
    if (!(freq in RULE_SPAN_YEARS)) {
      throw new Error(`日历第 ${index} 项的重复规则不适用于课表，请按天或按周导出`);
    }

    const intervalRaw = parts.get("INTERVAL");
    const interval = intervalRaw === undefined ? 1 : Number(intervalRaw);
    if (
      !Number.isInteger(interval) ||
      interval < 1 ||
      interval > MAX_INTERVAL_BY_FREQ[freq] ||
      (intervalRaw !== undefined && !/^\d+$/.test(intervalRaw))
    ) {
      throw new Error(`日历第 ${index} 项的重复规则不适用于课表，请按天或按周导出`);
    }

    const countRaw = parts.get("COUNT");
    if (countRaw !== undefined) {
      const count = Number(countRaw);
      if (!/^\d+$/.test(countRaw) || !Number.isInteger(count) || count < 1 || count > MAX_ROWS) {
        throw new Error(`日历第 ${index} 项的重复规则不适用于课表，请按天或按周导出`);
      }
    }

    for (const timeKey of ["BYHOUR", "BYMINUTE", "BYSECOND"]) {
      const val = parts.get(timeKey);
      if (val !== undefined && val.split(",").length > 1) {
        throw new Error(`日历第 ${index} 项的重复规则不适用于课表，请按天或按周导出`);
      }
    }

    if (Math.abs(startLocal.year - year) > RULE_SPAN_YEARS[freq]) {
      throw new Error(`日历第 ${index} 项的重复起始年份距离所选年份过远，请按学期导出`);
    }

    const monthsRaw = parts.get("BYMONTH");
    let months = null;
    if (monthsRaw !== undefined) {
      months = monthsRaw.split(",").map((token) => (/^\d+$/.test(token) ? Number(token) : NaN));
      if (months.some((m) => !Number.isInteger(m) || m < 1 || m > 12)) {
        throw new Error(`日历第 ${index} 项的重复月份无效`);
      }
    }

    const monthdaysRaw = parts.get("BYMONTHDAY");
    let monthdays = null;
    if (monthdaysRaw !== undefined) {
      monthdays = monthdaysRaw.split(",").map((token) => (/^[+-]?\d+$/.test(token) ? Number(token) : NaN));
      if (monthdays.some((d) => !Number.isInteger(d) || d === 0 || Math.abs(d) > 31)) {
        throw new Error(`日历第 ${index} 项的重复日期无效`);
      }
    }

    if (months && monthdays) {
      const validPair = months.some((m) => monthdays.some((d) => Math.abs(d) >= 1 && Math.abs(d) <= MONTH_DAYS[m]));
      if (!validPair) {
        throw new Error(`日历第 ${index} 项的重复规则没有有效日期`);
      }
    }
    if (freq === "DAILY" && (months || monthdays)) {
      throw new Error(`日历第 ${index} 项的按天重复规则包含月或日筛选，不适用于课表`);
    }
    if (freq === "WEEKLY" && monthdays) {
      throw new Error(`日历第 ${index} 项的按周重复规则包含按日筛选，不适用于课表`);
    }

    const bydayRaw = parts.get("BYDAY");
    if (bydayRaw !== undefined) {
      const parsedWeekdays = new Set();
      for (const token of bydayRaw.split(",")) {
        const match = BYDAY_PATTERN.exec(token.toUpperCase());
        if (!match || (freq === "DAILY" && match[1] !== undefined)) {
          throw new Error(`日历第 ${index} 项的重复星期规则不适用于课表`);
        }
        parsedWeekdays.add(match[2]);
      }
      if (freq === "DAILY" && interval % 7 === 0 && !parsedWeekdays.has(startWeekday)) {
        throw new Error(`日历第 ${index} 项的按天重复规则没有匹配的星期`);
      }
    }

    if (countRaw === undefined) {
      const recur = prop.getFirstValue();
      const cap = dtstart.isDate
        ? ICAL.Time.fromDateString(`${year + 1}-01-03`)
        : ICAL.Time.fromData({ year: year + 1, month: 1, day: 3, hour: 0, minute: 0, second: 0 }, ICAL.Timezone.utcTimezone);
      if (!recur.until || recur.until.compare(cap) > 0) {
        recur.until = cap;
        prop.setValue(recur);
      }
    }
  }
}

function parseCalendarIcs(bytes, year) {
  const text = decodeUtf8Strict(bytes);
  let jcal;
  try {
    jcal = ICAL.parse(text);
  } catch {
    throw new Error("请使用有效的 ICS 课程日历");
  }
  const calendar = new ICAL.Component(jcal);
  if (calendar.name !== "vcalendar") {
    throw new Error("请使用有效的 ICS 课程日历");
  }

  const vevents = calendar.getAllSubcomponents("vevent");
  if (vevents.length > MAX_ROWS) {
    throw new Error(`课程日历不能超过 ${MAX_ROWS} 条记录`);
  }

  // 先触发 ICAL.TimezoneService 内置时区表初始化，避免冷启动时 has() 误判缺失或清理阶段删掉内置 UTC/GMT。
  ICAL.TimezoneService.get("UTC");

  // 隔离当前文件的自定义 VTIMEZONE 与标准 IANA 时区适配器，解析结束后按原状恢复全局注册表。
  const prevZones = new Map();
  function registerTempZone(tzid, tzObj) {
    if (!prevZones.has(tzid)) {
      const existing = ICAL.TimezoneService.get(tzid);
      prevZones.set(tzid, existing ?? null);
    }
    ICAL.TimezoneService.register(tzid, tzObj);
  }

  try {
    for (const vtz of calendar.getAllSubcomponents("vtimezone")) {
      const tz = new ICAL.Timezone(vtz);
      if (tz.tzid && RESERVED_TZIDS.has(tz.tzid.toUpperCase())) {
        calendar.removeSubcomponent(vtz);
        continue;
      }
      if (tz.tzid) {
        registerTempZone(tz.tzid, tz);
      }
    }

    let tzScanIndex = 0;
    for (const vevent of vevents) {
      tzScanIndex += 1;
      for (const propName of TZ_PROP_NAMES) {
        for (const prop of vevent.getAllProperties(propName)) {
          const tzid = prop.getParameter("tzid");
          if (!tzid) continue;
          const tzName = String(tzid);
          const upperName = tzName.toUpperCase();
          if (upperName === "FLOATING" || ICAL.TimezoneService.get(tzName)) {
            continue;
          }
          if (upperName === "UTC" || upperName === "Z" || upperName === "GMT") {
            registerTempZone(tzName, ICAL.Timezone.utcTimezone);
            continue;
          }
          try {
            registerTempZone(tzName, createIanaTimezone(tzName));
          } catch {
            throw new Error(`日历第 ${tzScanIndex} 项的时区无法识别`);
          }
        }
      }
    }

    const masterEvents = [];
    const overrides = new Map();
    let index = 0;

    for (const vevent of vevents) {
      index += 1;
      const status = String(vevent.getFirstPropertyValue("status") || "").toUpperCase();
      const cancelled = status === "CANCELLED";
      if (cancelled && !vevent.getFirstProperty("dtstart")) {
        const recId = vevent.getFirstProperty("recurrence-id");
        if (recId) {
          const dtProp = new ICAL.Property("dtstart");
          dtProp.setValue(recId.getFirstValue());
          vevent.addProperty(dtProp);
        } else {
          continue;
        }
      }
      const dtstartProp = vevent.getFirstProperty("dtstart");
      const summary = String(vevent.getFirstPropertyValue("summary") || "").trim();
      if (!dtstartProp || (!cancelled && !summary)) {
        throw new Error(`日历第 ${index} 项缺少课程名称或开始日期`);
      }
      validateAndCapRrule(vevent, index, year);

      const event = new ICAL.Event(vevent, { exceptions: [], strictExceptions: true });
      if (event.isRecurrenceException()) {
        const uid = event.uid || `__idx_${index}`;
        if (!overrides.has(uid)) overrides.set(uid, []);
        overrides.get(uid).push(event);
      } else {
        masterEvents.push(event);
      }
    }

    for (const master of masterEvents) {
      const list = master.uid ? overrides.get(master.uid) : null;
      if (list) {
        for (const exc of list) {
          master.relateException(exc);
        }
        overrides.delete(master.uid);
      }
    }

    const records = [];
    let expandedCount = 0;
    let totalSteps = 0;

    function pushOccurrence(startTime, endTime, itemEvent) {
      const status = String(itemEvent.component.getFirstPropertyValue("status") || "").toUpperCase();
      if (status === "CANCELLED") return;
      const start = icalTimeToShanghai(startTime);
      if (start.year !== year) return;
      expandedCount += 1;
      if (expandedCount > MAX_ROWS) {
        throw new Error(`本年课程展开后超过 ${MAX_ROWS} 条，请按学期导入`);
      }
      let minutes = null;
      if (!start.isDate && endTime) {
        const end = icalTimeToShanghai(endTime);
        const diffMs = end.jsDate.getTime() - start.jsDate.getTime();
        if (diffMs < 0) {
          throw new Error(`${start.day} 的课程结束时间早于开始时间`);
        }
        if (diffMs > 0) {
          minutes = Math.floor(diffMs / 60_000);
        }
      }
      records.push({
        day: start.day,
        name: validateName(itemEvent.summary),
        minutes,
        km: null,
        time: start.isDate ? "" : start.clock,
      });
    }

    function isBeforeTargetWindow(slot) {
      return slot.year < year - 1 || (slot.year === year - 1 && (slot.month < 12 || slot.day < 29));
    }

    function isAfterTargetWindow(slot) {
      return slot.year > year + 1 || (slot.year === year + 1 && (slot.month > 1 || slot.day > 3));
    }

    function findMatchingException(event, slot) {
      const localKey = slot.toString();
      if (Object.hasOwn(event.exceptions, localKey)) {
        return event.exceptions[localKey];
      }
      if (!slot.isDate) {
        const utcKey = slot.convertToZone(ICAL.Timezone.utcTimezone).toString();
        if (Object.hasOwn(event.exceptions, utcKey)) {
          return event.exceptions[utcKey];
        }
      }
      return null;
    }

    for (const event of masterEvents) {
      if (event.isRecurring()) {
        const iter = event.iterator();
        const visitedExceptions = new Set();
        const hasExceptions = Object.keys(event.exceptions).length > 0;
        let next;
        while ((next = iter.next())) {
          totalSteps += 1;
          if (totalSteps > MAX_EXPANSION_STEPS) {
            throw new Error("课程日历重复展开步数过多，请按学期导入");
          }
          // 循环终止必须基于未覆写的原始槽位 next，防止跨年改期截断本年后续课程。
          if (isAfterTargetWindow(next)) break;
          const matchedExc = hasExceptions ? findMatchingException(event, next) : null;
          if (isBeforeTargetWindow(next) && !matchedExc) {
            continue;
          }
          const occ = event.getOccurrenceDetails(next);
          if (matchedExc) {
            visitedExceptions.add(matchedExc);
          }
          if (occ.item !== event) {
            visitedExceptions.add(occ.item);
          }
          pushOccurrence(occ.startDate, occ.endDate, occ.item);
        }
        if (hasExceptions) {
          for (const excEvent of Object.values(event.exceptions)) {
            if (visitedExceptions.has(excEvent)) continue;
            pushOccurrence(excEvent.startDate, excEvent.endDate, excEvent);
          }
        }
      } else {
        pushOccurrence(event.startDate, event.endDate, event);
      }
    }

    for (const orphanList of overrides.values()) {
      for (const exc of orphanList) {
        pushOccurrence(exc.startDate, exc.endDate, exc);
      }
    }

    return records;
  } finally {
    for (const [tzid, prev] of prevZones.entries()) {
      if (prev === null) {
        ICAL.TimezoneService.remove(tzid);
      } else {
        ICAL.TimezoneService.register(tzid, prev);
      }
    }
  }
}

export async function parseRecords(module, filename, inputBytes, year) {
  if (!(module in NAMES) || !Number.isInteger(year) || year < 1900 || year > 9998) {
    throw new Error("请选择有效的栏目和年份");
  }
  const bytes = inputBytes instanceof Uint8Array ? inputBytes : new Uint8Array(inputBytes);
  if (bytes.byteLength > MAX_FILE_BYTES) {
    throw new Error("文件超过 5 MB，请按学期分开导入");
  }
  const dot = String(filename || "").lastIndexOf(".");
  const suffix = dot >= 0 ? String(filename).slice(dot).toLowerCase() : "";

  let records;
  if (suffix === ".ics" && module === "courses") {
    try {
      records = parseCalendarIcs(bytes, year);
    } catch (error) {
      throw new Error(`无法读取课表，${error.message}`);
    }
  } else if (suffix === ".xlsx") {
    records = parseTable(module, await parseExcelRows(bytes), year);
  } else if (suffix === ".csv" || suffix === ".tsv" || suffix === ".txt") {
    records = parseTable(module, parseDelimitedRows(bytes, suffix === ".csv" ? "," : "\t"), year);
  } else {
    throw new Error("请使用 CSV、TSV 或 XLSX 文件，课程也支持 ICS 日历");
  }

  return records.sort((a, b) => {
    if (a.day !== b.day) return a.day < b.day ? -1 : 1;
    if (a.time !== b.time) return a.time < b.time ? -1 : 1;
    return 0;
  });
}
