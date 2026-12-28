export const MAX_ROWS = 20_000;

const shanghaiFormatter = new Intl.DateTimeFormat("en-CA", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});

export function toShanghaiParts(dateObj) {
  const parts = {};
  for (const part of shanghaiFormatter.formatToParts(dateObj)) {
    if (part.type !== "literal") parts[part.type] = part.value;
  }
  return {
    year: Number(parts.year),
    day: `${parts.year}-${parts.month}-${parts.day}`,
    hour: Number(parts.hour),
    minute: Number(parts.minute),
    second: Number(parts.second),
    clock: `${parts.hour}:${parts.minute}`,
  };
}

export function isValidYmd(year, month, day) {
  const dt = new Date(Date.UTC(year, month - 1, day));
  return dt.getUTCFullYear() === year && dt.getUTCMonth() === month - 1 && dt.getUTCDate() === day;
}

export function formatYmd(year, month, day) {
  return `${String(year).padStart(4, "0")}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
}

export function validateName(value) {
  if (typeof value !== "string" || !value.trim() || value.trim().length > 512) {
    throw new Error("名称不能为空，且不能超过 512 个字符");
  }
  return value.trim();
}

function parseClockOnly(value) {
  if (value instanceof Date) {
    const h = value.getUTCHours();
    const m = value.getUTCMinutes();
    return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`;
  }
  const text = String(value).trim();
  const match = /^(\d{1,2}):(\d{2})(?::(\d{2}))?$/.exec(text);
  if (!match) throw new Error("请检查日期和时间，日期用年-月-日，时间用时:分");
  const hour = Number(match[1]);
  const minute = Number(match[2]);
  const second = match[3] ? Number(match[3]) : 0;
  if (hour > 23 || minute > 59 || second > 59) {
    throw new Error("请检查日期和时间，日期用年-月-日，时间用时:分");
  }
  return `${String(hour).padStart(2, "0")}:${String(minute).padStart(2, "0")}`;
}

export function parseDateTime(stamp, clock) {
  let day;
  let embeddedClock = "";
  if (stamp instanceof Date) {
    if (Number.isNaN(stamp.getTime())) {
      throw new Error("请检查日期和时间，日期用年-月-日，时间用时:分");
    }
    day = formatYmd(stamp.getUTCFullYear(), stamp.getUTCMonth() + 1, stamp.getUTCDate());
    const h = stamp.getUTCHours();
    const m = stamp.getUTCMinutes();
    const s = stamp.getUTCSeconds();
    if (h !== 0 || m !== 0 || s !== 0) {
      embeddedClock = `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`;
    }
  } else {
    const text = String(stamp ?? "")
      .trim()
      .replace(/\//g, "-")
      .replace(/年/g, "-")
      .replace(/月/g, "-")
      .replace(/日/g, "");
    const isoTz = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?(Z|[+-]\d{2}:?\d{2})$/.exec(text);
    if (isoTz) {
      const y = Number(isoTz[1]);
      const mo = Number(isoTz[2]);
      const d = Number(isoTz[3]);
      const h = Number(isoTz[4]);
      const mi = Number(isoTz[5]);
      const s = isoTz[6] ? Number(isoTz[6]) : 0;
      const offsetPart = isoTz[7];
      let validOffset = true;
      if (offsetPart !== "Z") {
        const cleanOff = offsetPart.slice(1).replace(":", "");
        const offH = Number(cleanOff.slice(0, 2));
        const offM = Number(cleanOff.slice(2, 4));
        validOffset = offH <= 23 && offM <= 59;
      }
      if (!isValidYmd(y, mo, d) || h > 23 || mi > 59 || s > 59 || !validOffset) {
        throw new Error("请检查日期和时间，日期用年-月-日，时间用时:分");
      }
      const parsed = new Date(text);
      if (Number.isNaN(parsed.getTime())) {
        throw new Error("请检查日期和时间，日期用年-月-日，时间用时:分");
      }
      const sh = toShanghaiParts(parsed);
      day = sh.day;
      embeddedClock = sh.hour === 0 && sh.minute === 0 && sh.second === 0 ? "" : sh.clock;
    } else if (/^\d{8}$/.test(text)) {
      const y = Number(text.slice(0, 4));
      const mo = Number(text.slice(4, 6));
      const d = Number(text.slice(6, 8));
      if (!isValidYmd(y, mo, d)) throw new Error("请检查日期和时间，日期用年-月-日，时间用时:分");
      day = formatYmd(y, mo, d);
    } else {
      const m = /^(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?$/.exec(text);
      if (!m) throw new Error("请检查日期和时间，日期用年-月-日，时间用时:分");
      const y = Number(m[1]);
      const mo = Number(m[2]);
      const d = Number(m[3]);
      if (!isValidYmd(y, mo, d)) throw new Error("请检查日期和时间，日期用年-月-日，时间用时:分");
      day = formatYmd(y, mo, d);
      if (m[4] !== undefined) {
        const h = Number(m[4]);
        const mi = Number(m[5]);
        const s = m[6] ? Number(m[6]) : 0;
        if (h > 23 || mi > 59 || s > 59) {
          throw new Error("请检查日期和时间，日期用年-月-日，时间用时:分");
        }
        if (h !== 0 || mi !== 0 || s !== 0) {
          embeddedClock = `${String(h).padStart(2, "0")}:${String(mi).padStart(2, "0")}`;
        }
      }
    }
  }

  if (clock === null || clock === undefined) {
    return { day, clock: embeddedClock };
  }
  return { day, clock: parseClockOnly(clock) };
}
