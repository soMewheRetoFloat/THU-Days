const section = document.body.dataset.module;
const year = reportSession.year;
const find = id => document.getElementById(id);
const notice = find("notice");
const manual = find("manual");
const inputs = manual.elements;
const file = find("file");
let records = reportSession.read(section)?.rows ?? [];
let limit = 15;
let busy = false;
document.querySelector("[data-year]").textContent = year;
inputs.day.min = year + "-01-01";
inputs.day.max = year + "-12-31";

function storeRows(rows) {
  reportSession.save({ ...reportSession.read(section), rows }, section);
  records = rows;
  render();
}

function add(rows) {
  const byKey = new Map(records.map((row, index) => [reportSession.rowKey(row, section), index]));
  const next = [...records];
  let added = 0;
  for (const row of rows) {
    const key = reportSession.rowKey(row, section);
    if (byKey.has(key)) {
      const existingIndex = byKey.get(key);
      const existing = next[existingIndex];
      if (existing.auto) {
        const upgraded = { ...existing, ...row };
        delete upgraded.auto;
        next[existingIndex] = upgraded;
        added++;
      }
      continue;
    }
    byKey.set(key, next.length);
    next.push(row);
    added++;
  }
  if (added) {
    next.sort((a, b) => (b.day + b.time).localeCompare(a.day + a.time));
    storeRows(next);
  }
  notice.textContent = added
    ? `已添加 ${added} 条` + (rows.length > added ? `，略过 ${rows.length - added} 条重复记录。` : "。")
    : "这些记录已经添加过了。";
}

function render() {
  const queried = Boolean(reportSession.read(section)?.start);
  let stats = [];
  if (section === "courses") {
    const classes = records.filter(r => !r.kind || r.kind === "课表");
    stats = [new Set(classes.map(r => r.name)).size + " 门课", classes.length + " 次排课",
      records.filter(r => r.kind === "调课").length + " 条调课",
      records.filter(r => r.kind === "考试").length + " 次考试"];
  } else if (section === "sports") {
    const workouts = records.filter(r => !reportSession.bookingLabel(r));
    if (queried) {
      const bookings = reportSession.bookingSummary(records);
      stats.push(bookings.total + "（" + bookings.detail + "）");
    }
    if (workouts.length) {
      stats.push("运动 " + new Set(workouts.map(r => r.day)).size + " 天", workouts.length + " 次运动");
      if (workouts.some(r => r.minutes != null))
        stats.push(workouts.reduce((n, r) => n + (r.minutes ?? 0), 0) + " 分钟");
      if (workouts.some(r => r.km != null))
        stats.push(+workouts.reduce((n, r) => n + (r.km ?? 0), 0).toFixed(2) + " 公里");
    }
    if (!workouts.length) stats.push("尚未添加实际运动记录");
  } else {
    const days = new Set(records.map(r => r.day)).size;
    stats = [days + " 天", records.length + " 次借阅", new Set(records.map(r => r.name)).size + " 种书名"];
    if (queried) stats.push(`目前未还 ${records.filter(r => r.kind === "借阅中").length} 本`);
  }
  const empty = queried ? "查询完成，当前报告有 0 条记录。" : "尚未查询或添加记录。";
  find("stats").textContent = records.length || (queried && (section === "sports" || section === "books"))
    ? stats.join(" · ") : year + " 年" + empty;
  const list = find("entries");
  list.replaceChildren();
  if (!records.length) {
    const img = document.createElement("img");
    img.src = "/static/library-desk.svg";
    img.alt = "";
    list.append(img);
  }
  for (const [i, row] of records.slice(0, limit).entries()) {
    const line = document.createElement("div");
    line.className = "record";
    const date = document.createElement("time");
    date.textContent = row.day.slice(5) + " " + row.time;
    const text = document.createElement("span");
    const booking = section === "sports" && reportSession.bookingLabel(row);
    text.textContent = booking
      ? booking + " · " + row.name
      : [row.kind, row.name, row.minutes != null ? row.minutes + " 分钟" : "",
        row.km != null ? row.km + " 公里" : ""].filter(Boolean).join(" · ");
    const remove = document.createElement("button");
    remove.textContent = "移除";
    remove.setAttribute("aria-label", "移除 " + row.day + " " + row.name);
    remove.onclick = () => {
      if (confirm("从本次报告中移除「" + row.name + "」？")) {
        storeRows(records.toSpliced(i, 1));
        notice.textContent = "已从本次报告移除。";
      }
    };
    line.append(date, text, remove);
    list.append(line);
  }
  find("more").hidden = records.length <= limit;
}
find("more").onclick = () => { limit += 30; render(); };

async function collect(message, read) {
  if (busy) return;
  busy = true;
  notice.textContent = message;
  const controls = document.querySelectorAll(".sources button, #year, #forget");
  controls.forEach(el => el.disabled = true);
  try {
    const rows = await read();
    if (!rows.length) throw new Error(year + " 年没有找到记录，请核对年份。");
    add(rows);
  } catch (error) {
    notice.textContent = error.name === "QuotaExceededError"
      ? "当前窗口空间不足，请减少记录后重试。" : error.message;
  } finally {
    busy = false;
    controls.forEach(el => el.disabled = false);
  }
}

async function parse(kind, body) {
  if (body.size > 5 * 1024 * 1024) throw new Error("文件超过 5 MB，请按学期分开导入。");
  if (typeof window.thuDaysImport === "function") {
    return window.thuDaysImport(section, year, kind, body);
  }
  const response = await fetch(`/api/import/${section}/${year}/${kind}`, { method: "POST", body });
  if (!response.headers.get("content-type")?.includes("application/json"))
    throw new Error("本机程序未能解析文件，请核对文件格式。");
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail);
  return data.rows;
}

find("chooseFile").onclick = () => file.click();
file.onchange = () => {
  const entry = file.files[0];
  if (!entry) return;
  file.value = "";
  collect("正在读取文件…", () => {
    const ext = entry.name.split(".").pop().toLowerCase();
    if (!file.accept.split(",").includes("." + ext)) throw new Error("请选择页面提示的文件格式。");
    return parse(ext, entry);
  });
};
find("paste").onsubmit = event => {
  event.preventDefault();
  const value = event.target.elements.text.value;
  collect("正在读取表格…", () => parse(value.includes("\t") ? "tsv" : "csv", new Blob([value])));
};
manual.onsubmit = event => {
  event.preventDefault();
  const values = Object.fromEntries(new FormData(manual));
  collect("正在添加…", () => [{
    day: values.day, name: values.name.trim(), time: values.time || "",
    minutes: values.minutes ? Number(values.minutes) : null,
    km: values.km ? Number(values.km) : null,
  }]);
};
render();
