const year = reportSession.year;
const get = id => document.getElementById(id);
const opening = get("opening").textContent;
document.querySelector("[data-year]").textContent = year;
const chapters = [
  ["dining", "食堂", "查看食堂和宿舍消费"],
  ["library", "自习", "查询已使用的预约"],
  ["courses", "课程", "读取教学日历"],
  ["sports", "运动", "查看普通预约、活动预约与运动记录"],
  ["books", "借阅", "查看当前借阅和借阅历史"],
];
const days = new Map();
function node(tag, text) {
  const item = document.createElement(tag);
  item.textContent = text;
  return item;
}

function showFavorite(title, counts) {
  if (!counts.size) return;
  const [favorite, frequency] = [...counts].sort((a,b) => b[1] - a[1])[0];
  const fav = node("div", "");
  fav.className = "moment";
  fav.append(node("small", title), node("span", favorite), node("small", frequency + " 次"));
  get("favorites").append(fav);
}

function summarize(section, title, data) {
  const counts = new Map();
  const active = new Set();
  const bookings = new Map();
  let count = 0;
  function remember(day, time, name, n, description, booking = "") {
    if (!day.startsWith(year + "-")) return;
    if (!days.has(day)) days.set(day, []);
    days.get(day).push({ title, time, description });
    if (booking) {
      if (!bookings.has(booking)) bookings.set(booking, new Map());
      const names = bookings.get(booking);
      names.set(name, (names.get(name) ?? 0) + n);
      return;
    }
    counts.set(name, (counts.get(name) ?? 0) + n);
    active.add(day);
    count += n;
  }
  if (section === "dining") {
    const dormCounts = new Map();
    for (const hall of data.groups) {
      for (const [slot, [n]] of Object.entries(hall.time_slots ?? {})) {
        const [day, hour] = slot.split("T");
        remember(day, hour ? hour + " 时" : "", hall.name, n, hall.name + " · " + n + " 笔消费");
      }
    }
    for (const group of data.dorm?.groups ?? []) {
      for (const [slot, [n]] of Object.entries(group.time_slots)) {
        const [day, hour] = slot.split("T");
        if (!day.startsWith(year + "-")) continue;
        if (!days.has(day)) days.set(day, []);
        days.get(day).push({ title: "宿舍", time: hour ? hour + " 时" : "", description: group.name + " · " + n + " 笔消费" });
        dormCounts.set(group.name, (dormCounts.get(group.name) ?? 0) + n);
      }
    }
    showFavorite(title, counts);
    showFavorite("宿舍消费", dormCounts);
    // 消费总数包括缺少有效日期的流水，只有日期明确的记录进入月历。
    const dorm = data.dorm;
    return {
      count: data.count,
      total: data.count ? data.count + " 笔" : "食堂 0 笔",
      detail: active.size ? "食堂 " + active.size + " 天" : data.count ? "缺少有效日期" : "食堂支出",
      dormDetail: dorm?.count ? `宿舍 ${dorm.count} 笔` : "",
    };
  } else if (section === "library") {
    for (const [day, start, , end, hall] of data.rows)
      remember(day, start.slice(0,5), hall, 1, hall + " · 预约至 " + end.slice(0,5));
  } else {
    for (const r of data.rows) {
      const booking = section === "sports" && reportSession.bookingLabel(r);
      if (booking) {
        remember(r.day, r.time, r.name, 1, booking + " · " + r.name, booking);
        continue;
      }
      const label = [r.kind, r.name, r.minutes != null ? r.minutes + " 分钟" : "",
        r.km != null ? r.km + " 公里" : ""].filter(Boolean).join(" · ");
      remember(r.day, r.time, r.name, 1, label);
    }
  }
  const reservations = section === "sports" && data.start ? reportSession.bookingSummary(data.rows) : null;
  const loans = section === "books" && data.start
    ? `目前未还 ${data.rows.filter(r => r.kind === "借阅中").length} 本` : "";
  if (!count && loans) return {total: "0 次借阅", detail: loans};
  if (!count && section === "library" && data.summary)
    return {total: "0 次预约", detail: data.summary.used
      ? `共 ${data.summary.used} 条已使用预约，均在其他年份` : "学校未返回已使用的预约"};
  if (!count && !reservations)
    return {total: "0 条记录", detail: "全年查询完成"};
  showFavorite(title, counts);
  for (const [label, names] of bookings) showFavorite(label, names);
  if (!count) return reservations;
  const total = {
    library: count + " 次预约", courses: count + " 项安排",
    sports: count + " 次运动", books: count + " 次借阅",
  }[section];
  let detail = active.size ? active.size + " 天有记录" : "缺少有效日期";
  if (loans) detail += " · " + loans;
  if (section === "sports") {
    detail = "运动 " + active.size + " 天";
    if (reservations) detail += " · " + reservations.total + "（" + reservations.detail + "）";
  }
  if (!data.start) detail += " · 仅含自行添加的记录";
  return {total, detail};
}

function displayDay(day) {
  get("storyDay").textContent = +day.slice(5,7) + " 月 " + +day.slice(8) + " 日";
  get("moments").replaceChildren();
  const events = [...days.get(day)].sort((a, b) => (a.time || "99").localeCompare(b.time || "99"));
  for (const event of events) {
    const item = node("div", "");
    item.className = "moment";
    item.append(node("small", event.title), node("span", event.description), node("small", event.time));
    get("moments").append(item);
  }
  document.querySelectorAll("#monthDays button").forEach(b => b.setAttribute("aria-pressed", b.value === day));
}

function displayMonth(month, day) {
  const list = get("monthDays");
  list.replaceChildren();
  for (const date of month) {
    const b = node("button", +date.slice(8) + " 日");
    b.value = date;
    b.onclick = () => {
      get("highlight").textContent = "这一天";
      displayDay(date);
    };
    list.append(b);
  }
  document.querySelectorAll("#bars button").forEach(b => b.setAttribute("aria-pressed", b.value === day.slice(5,7)));
  displayDay(day);
}

function chapterLine(label, cents) {
  const line = node("span", "");
  line.className = "chapter-line";
  line.append(node("span", label), node("span", "¥" + (cents / 100).toFixed(2)));
  return line;
}

function renderOverview() {
  reportSession.updateNavigation();
  days.clear();
  for (const id of ["chapters", "bars", "favorites", "moments", "monthDays"]) get(id).replaceChildren();
  let queried = 0;
  for (const [i, [section, title, guide]] of chapters.entries()) {
    const entry = node("a", "");
    const data = reportSession.read(section);
    if (data?.start) queried++;
    let result = data && summarize(section, title, data);
    if (!data && reportSession.reports[section] && reportSession.read(section, true))
      result = {total: "自选时段", detail: "查看报告 · 未计入全年"};
    entry.href = reportSession.destination(section);
    const total = node("strong", result?.total ?? title);
    const summary = node("span", "");
    summary.className = "chapter-summary";
    if (section === "dining" && data) {
      total.dataset.count = result.count;
      summary.append(chapterLine(result.detail, data.total));
      if (result.dormDetail) summary.append(chapterLine(result.dormDetail, data.dorm.total));
    } else {
      summary.textContent = result?.detail ?? guide;
    }
    const arrow = node("span", "→");
    arrow.className = "chapter-arrow";
    arrow.setAttribute("aria-hidden", "true");
    const footer = node("span", "");
    footer.className = "chapter-footer";
    footer.append(summary, arrow);
    entry.append(node("small", "0" + (i + 1) + "   /   " + title), total, footer);
    get("chapters").append(entry);
  }
  get("months").hidden = get("story").hidden = !days.size;
  if (!days.size) {
    get("opening").textContent = queried ? `已查询 ${queried} 个栏目，暂无可按日期展示的记录。` : opening;
    get("begin").href = reportSession.destination("dining");
    get("begin").textContent = "查看校园卡账本 →";
    return;
  }
  const all = [...days.keys()].sort();
  const months = Array.from({length:12}, () => []);
  for (const day of all) months[+day.slice(5,7)-1].push(day);
  const variety = day => new Set(days.get(day).map(e => e.title)).size;
  const together = all.filter(day => variety(day) > 1);
  const best = all.reduce((a,b) => variety(b) > variety(a) ? b : a);
  get("opening").textContent = `这一年，有 ${days.size} 天留下了记录。` +
    (together.length ? `其中 ${together.length} 天，能从不同的记录里拼出同一天的故事。` : "");
  get("begin").href = "#months";
  get("begin").textContent = "翻看这一年 ↓";
  get("highlight").textContent = together.length ? "记录种类最多的一天" : "最早的一天";
  months.forEach((month, i) => {
    const b = node("button", "");
    b.value = String(i + 1).padStart(2,"0");
    b.disabled = !month.length;
    b.setAttribute("aria-label", `${i+1} 月，${month.length} 天有记录`);
    const bar = node("i", "");
    bar.style.height = (3 + month.length * 3) + "px";
    b.append(node("small", month.length ? month.length + " 天" : ""), bar, node("span", (i + 1) + "月"));
    b.onclick = () => {
      get("highlight").textContent = "这一天";
      displayMonth(month, month[0]);
    };
    get("bars").append(b);
  });
  displayMonth(months[+best.slice(5,7)-1], best);
}
renderOverview();
