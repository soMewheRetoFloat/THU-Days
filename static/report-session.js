const isExtensionPage = location.protocol === "chrome-extension:" || location.protocol === "moz-extension:";
const extensionModulePages = {
  overview: "/overview.html",
  dining: "/dining.html",
  library: "/library-query.html",
  courses: "/courses.html",
  sports: "/sports.html",
  books: "/books.html",
};
const extensionPathModules = {
  "/overview.html": "overview",
  "/dining.html": "dining",
  "/library-query.html": "library",
  "/courses.html": "courses",
  "/sports.html": "sports",
  "/books.html": "books",
  "/report.html": "dining",
  "/library.html": "library",
};

const reportSession = {
  year: Number(sessionStorage.getItem("thu-year") || new Date().getFullYear()),
  modules: ["dining", "library", "courses", "sports", "books"],
  reports: isExtensionPage
    ? { dining: "/report.html", library: "/library.html" }
    : { dining: "/report", library: "/library" },
  moduleUrl(module) {
    if (isExtensionPage) return extensionModulePages[module] || "/overview.html";
    return module === "overview" ? "/" : "/?module=" + module;
  },
  key(module, year = this.year) {
    return `thu-report:${year}:${module}`;
  },
  reportKey(module, custom) {
    return this.key(module) + (custom ? ":custom" : "");
  },
  read(module = "dining", custom = false) {
    return JSON.parse(sessionStorage.getItem(this.reportKey(module, custom)));
  },
  isCustom(module, report) {
    return Boolean(this.reports[module]) &&
      (report.start !== this.year + "-01-01" || report.end !== this.year + "-12-31");
  },
  readPage(module) {
    return this.read(module, new URLSearchParams(location.search).get("range") === "custom");
  },
  destination(module, includeCustom = true) {
    if (module === "overview") return this.moduleUrl("overview");
    if (this.reports[module]) {
      if (sessionStorage.getItem(this.key(module))) return this.reports[module];
      if (includeCustom && sessionStorage.getItem(this.reportKey(module, true)))
        return this.reports[module] + "?range=custom";
    }
    return this.moduleUrl(module);
  },
  updateNavigation() {
    for (const link of document.querySelectorAll(".campus-inner nav a")) {
      const targetUrl = new URL(link.href);
      const module = link.dataset.section
        || targetUrl.searchParams.get("module")
        || extensionPathModules[targetUrl.pathname];
      if (!this.reports[module]) continue;
      link.dataset.section = module;
      link.href = this.destination(module);
    }
  },
  manualRows(module, rows) {
    const manual = rows.filter(row => !row.auto);
    // 手动录入的书名会保留，当前借阅状态仅来自本次学校查询。
    if (module === "books") for (const row of manual) delete row.kind;
    return manual;
  },
  beginAnnual() {
    sessionStorage.removeItem("thu-annual:" + this.year);
    for (const module of this.modules) {
      const key = this.key(module);
      const manual = this.reports[module] ? [] : this.manualRows(module, this.read(module)?.rows ?? []);
      if (manual.length) sessionStorage.setItem(key, JSON.stringify({rows: manual}));
      else sessionStorage.removeItem(key);
      sessionStorage.removeItem("thu-notice:" + module);
    }
  },
  updateProgress(module, count) {
    const key = "thu-annual:" + this.year;
    const state = JSON.parse(sessionStorage.getItem(key));
    if (!state) return;
    const index = this.modules.indexOf(module) + 1;
    state.status[index] = {ok: true, label: count + (module === "dining" ? " 笔" : " 条")};
    if (state.index === index) {
      while (state.status[state.index]?.ok) state.index++;
      state.error = "";
    }
    sessionStorage.setItem(key, JSON.stringify(state));
  },
  rowKey(row, module) {
    if (module === "books") return JSON.stringify([row.day, row.name]);
    const kind = row.kind || (module === "courses" ? "课表" : "运动");
    return JSON.stringify([row.day, row.time, row.name, kind, ...(module === "sports" ? [row.minutes, row.km] : [])]);
  },
  bookingLabel(row) {
    if (row.kind === "场馆预约") return "普通预约";
    return row.kind === "活动预约" ? "活动预约" : "";
  },
  bookingSummary(rows) {
    const bookings = rows.filter(row => this.bookingLabel(row));
    const activities = bookings.filter(row => row.kind === "活动预约").length;
    const count = bookings.length;
    return {count, total: count + " 条已结束预约", detail: `普通 ${count - activities} 条 · 活动 ${activities} 条`};
  },
  bind(scope) {
    if (!scope) return false;
    const previous = sessionStorage.getItem("thu-report-scope");
    const changed = Boolean(previous && previous !== scope);
    if (changed) {
      this.reset();
      this.chooseYear(this.year);
    }
    sessionStorage.setItem("thu-report-scope", scope);
    return changed;
  },
  replaceOnline(module, result) {
    const {report, report_scope: scope} = result;
    this.bind(scope);
    const onlineCount = report.rows?.length ?? report.count;
    let merged = report;
    if (["courses", "books", "sports"].includes(module)) {
      const manual = this.manualRows(module, this.read(module)?.rows ?? []);
      const known = new Map(manual.map(row => [this.rowKey(row, module), row]));
      const online = report.rows.filter(row => {
        const key = this.rowKey(row, module);
        if (!known.has(key)) return true;
        if (module === "books") known.get(key).kind = row.kind;
        known.delete(key);
        return false;
      });
      const rows = [...manual, ...online.map(row => ({ ...row, auto: true }))];
      rows.sort((a,b) => (b.day + b.time).localeCompare(a.day + a.time));
      merged = { ...report, rows };
    }
    this.save({...merged, onlineCount}, module);
    if (!this.isCustom(module, report)) this.updateProgress(module, onlineCount);
    return onlineCount;
  },
  reset() {
    for (const key of Object.keys(sessionStorage))
      if (key.startsWith("thu-")) sessionStorage.removeItem(key);
  },
  save(report, module) {
    const custom = this.isCustom(module, report);
    const count = report.rows?.length ?? report.count;
    if (!report.start && !count) sessionStorage.removeItem(this.key(module));
    else sessionStorage.setItem(this.reportKey(module, custom), JSON.stringify(report));
  },
  chooseYear(year) {
    this.year = Number(year);
    sessionStorage.setItem("thu-year", year);
    sessionStorage.setItem("thu-query-start_date", year + "-01-01");
    sessionStorage.setItem("thu-query-end_date", year + "-12-31");
  },
};

(() => {
  reportSession.updateNavigation();
  const picker = document.getElementById("year");
  if (!picker) return;
  const now = new Date().getFullYear();
  for (let year = now; year > now - 10; year--)
    picker.add(new Option(year === now ? year + " 年 · 今年" : year + " 年", year));
  picker.value = String(reportSession.year);
  if (!document.querySelector("#query")) {
    if (new URLSearchParams(location.search).get("range") === "custom") {
      picker.add(new Option("自选时段", "custom"));
      picker.value = "custom";
    }
    picker.addEventListener("change", () => {
      reportSession.chooseYear(picker.value);
      location.assign(reportSession.destination(picker.dataset.section, false));
    });
  }
  window.addEventListener("pageshow", event => {
    if (event.persisted) location.reload();
  });
})();
