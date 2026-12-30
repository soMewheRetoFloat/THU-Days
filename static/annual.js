(() => {
  const byId = id => document.getElementById(id);
  const forget = byId("forget");
  const section = document.body.dataset.module;
  const desktop = typeof window.thuDaysRead === "function";
  const year = reportSession.year;
  if (window.thuDaysExtension && byId("privacy")) {
    byId("privacy").textContent = "浏览器扩展仅在本地读取记录，报告保存在当前标签页，不会上传至第三方服务器。切换账号会清空扩展会话绑定与报告；如需更换学校账号，请在学校页面退出或使用独立浏览器配置文件。";
  }
  if (window.thuDaysReloadQueries && byId("privacy")) {
    byId("privacy").textContent = "开发版会保留学校登录配置。点「切换账号」可清除。报告只供本次查看。";
    if (byId("trust")) {
      byId("trust").prepend("开发版可在当前窗口重新载入查询代码，复用有效的登录状态。");
      const refresh = document.createElement("button");
      refresh.className = "secondary";
      refresh.id = "reloadQueries";
      refresh.textContent = "重新载入查询代码";
      refresh.onclick = async () => {
        refresh.disabled = true;
        try {
          const result = await window.thuDaysReloadQueries();
          if (result.success) location.reload();
          else alert(result.error);
        } catch (error) {
          alert("载入查询代码失败。" + error.message);
        } finally {
          refresh.disabled = false;
        }
      };
      byId("generate").parentElement.append(refresh);
    }
  }
  const key = "thu-annual:" + year;
  const steps = [
    ["info", "统一登录"], ["dining", "食堂"], ["library", "自习"],
    ["courses", "课程"], ["sports", "场馆预约"], ["books", "借阅"],
  ];
  const reading = {
    info: "正在确认清华统一登录",
    dining: "正在后台查询食堂消费记录",
    library: "正在后台查询座位预约记录",
    courses: "正在后台查询课程安排",
    sports: "正在后台查询场馆预约记录",
    books: "正在后台查询当前借阅和借阅历史",
  };
  const describe = e => e.name === "QuotaExceededError"
    ? "当前窗口空间不足，请减少记录后重试。" : e.message;

  if (!forget) return;
  forget.hidden = false;
  forget.onclick = async () => {
    const promptText = window.thuDaysExtension
      ? "切换账号会清除当前扩展会话绑定和各年份报告，包括手动添加和导入的记录（浏览器内原有的学校网站 Cookie 保持不变）。确定继续吗？"
      : "切换账号会清除应用内的登录状态和各年份报告，包括手动添加和导入的记录。确定继续吗？";
    if (!confirm(promptText)) return;
    document.body.inert = true;
    reportSession.reset();
    try {
      if (desktop && !await window.thuDaysReset()) {
        throw new Error("请先停止正在进行的查询。");
      }
    } catch (error) {
      alert("未能清除登录状态，请勿交给其他人使用。" + describe(error));
    } finally {
      reportSession.reset();
      location.replace(reportSession.moduleUrl("overview"));
    }
  };
  if (!desktop) {
    if (byId("opening") && byId("months").hidden)
      byId("opening").textContent = "在线查询请使用 THU-Days 桌面版。你也可以在各栏目中添加或导入记录。";
    if (byId("notice"))
      byId("notice").textContent = "在线查询请使用 THU-Days 桌面版。你也可以在下方添加或导入记录。";
    return;
  }

  function lock(working) {
    if (byId("reloadQueries")) byId("reloadQueries").disabled = working;
    byId("year").disabled = forget.disabled = working;
    document.querySelector(".campus-inner nav").inert = working;
    document.querySelector(".campus-brand").inert = working;
    for (const el of document.querySelectorAll(
      ".chapters, .sources > :not(#singleProgress, #notice), .entries, .formbox a"
    )) el.inert = working;
  }

  const cancel = byId("stop");
  if (!cancel) return;
  const authBar = byId("authBar");
  const authHost = byId("authHost");
  const embedded = navigator.userAgent.endsWith("THUDaysDesktop/1");
  const singleProgress = byId("singleProgress");
  let running = false;
  let stopping = false;
  let waiting = false;

  function statusText(service) {
    if (stopping) return "正在停止查询…";
    if (waiting) return "请在清华统一认证页面完成验证。通过后，应用会自动继续查询。";
    return reading[service] + "…";
  }

  function updateStatus() {
    if (singleProgress) {
      byId("singleStage").textContent = statusText(section);
      singleProgress.dataset.waiting = String(waiting);
    } else {
      draw();
    }
  }

  function setWaiting(value) {
    waiting = value;
    if (!waiting) authHost.textContent = "";
    const open = waiting && (embedded || Boolean(authHost.textContent));
    authBar.hidden = !open;
    document.documentElement.classList.toggle("auth-open", open);
    for (const el of document.querySelectorAll(".campus-bar, main")) el.inert = open;
  }

  window.addEventListener("thu-auth-host", event => {
    if (!running || stopping) return;
    authHost.textContent = typeof event.detail === "string" ? event.detail : "";
    if (waiting) setWaiting(true);
  });
  window.addEventListener("thu-auth", event => {
    if (!running || stopping) return;
    setWaiting(event.detail === true);
    updateStatus();
  });
  async function stopQuery() {
    if (!running || stopping) return;
    stopping = true;
    setWaiting(false);
    cancel.disabled = true;
    updateStatus();
    await window.thuDaysCancel();
  }
  cancel.onclick = stopQuery;
  byId("cancelLogin").onclick = stopQuery;

  function setRunning(value) {
    running = value;
    stopping = false;
    setWaiting(false);
    cancel.disabled = false;
    lock(value);
  }

  if (singleProgress) {
    window.thuDaysSingle = async (startDate, endDate) => {
      setRunning(true);
      singleProgress.hidden = false;
      updateStatus();
      try {
        const result = await window.thuDaysRead(section, startDate, endDate);
        if (stopping || result.cancelled) return {cancelled: true, error: "查询已停止。"};
        return result;
      } finally {
        setRunning(false);
        singleProgress.hidden = true;
      }
    };
  }

  const single = byId("calendar") || byId("venues") || byId("borrow");
  if (single) {
    const message = byId("notice");
    const from = sessionStorage.getItem("thu-notice:" + section);
    if (from) {
      message.textContent = from;
      sessionStorage.removeItem("thu-notice:" + section);
    }
    single.hidden = false;
    for (const link of document.querySelectorAll(".sources a")) link.hidden = true;
    single.onclick = async () => {
      message.textContent = "";
      try {
        const result = await window.thuDaysSingle(year + "-01-01", year + "-12-31");
        if (!result.success) {
          message.textContent = result.error;
          return;
        }
        const count = reportSession.replaceOnline(section, result);
        sessionStorage.setItem("thu-notice:" + section, year + " 年查询完成，学校记录 " + count + " 条。");
        location.reload();
      } catch (error) {
        message.textContent = describe(error);
      }
    };
    return;
  }
  if (section !== "overview") return;

  const start = byId("generate");
  const retry = byId("retry");
  const skip = byId("skip");
  const intro = byId("begin");
  byId("trust").hidden = false;
  start.hidden = false;
  intro.hidden = byId("months").hidden;
  intro.className = "look-back";
  let state = JSON.parse(sessionStorage.getItem(key));

  function updateReport() {
    renderOverview();
    intro.hidden = byId("months").hidden;
  }

  function draw() {
    byId("annual").hidden = false;
    const done = state.index === steps.length;
    const paused = !running && !done;
    const completed = state.status.slice(1).filter(s => s?.ok).length;
    byId("progressCount").textContent = "已完成 " + completed + " / " + (steps.length - 1) + " 项";
    byId("annualMeter").value = completed;
    byId("annualTitle").textContent = done
      ? (completed === 5 ? year + " 年总结已生成" : "已汇总 " + completed + " 项查询")
      : running ? "正在生成 " + year + " 年总结" : "年度查询已暂停";
    const list = byId("steps");
    list.replaceChildren();
    steps.forEach(([, label], i) => {
      const item = document.createElement("li");
      const status = state.status[i];
      const current = i === state.index;
      item.dataset.state = current ? (running ? "active" : "wait") : status?.ok ? "ready" : status ? "wait" : "pending";
      const text = document.createElement("span");
      text.textContent = current && running
        ? (waiting ? "等待验证" : "进行中") : status?.label ?? (current ? "待继续" : "等待");
      item.append(label, text);
      list.append(item);
    });
    cancel.hidden = !running;
    retry.hidden = running || (done && completed === 5);
    retry.textContent = done ? "重试未完成的栏目"
      : state.status[state.index]?.error ? (state.index === 0 ? "重试登录" : "重试这一项") : "继续查询";
    skip.hidden = !paused || state.index === 0;
    start.disabled = running;
    intro.inert = running;
    start.textContent = running ? "正在查询…" : "重新生成年度总结 →";
    const failures = state.status.flatMap((s,i) => s?.error ? [steps[i][1] + " · " + s.error] : []);
    byId("failures").textContent = failures.join("\n");
    byId("failures").hidden = !failures.length;
    const tip = byId("months").hidden ? "可以在各栏目查看查询结果。" : "点击月份或栏目，查看记录。";
    byId("progress").textContent = done
      ? (completed === 5 ? tip : "未完成的栏目仅保留手动添加或导入的记录，可单独重试。")
      : running ? statusText(steps[state.index][0])
      : state.error || "已保留完成的查询，点击「继续查询」即可恢复。";
  }

  function save() {
    try {
      sessionStorage.setItem(key, JSON.stringify(state));
    } catch (error) {
      state.error = describe(error);
    }
    draw();
  }

  async function generate() {
    if (running) return;
    setRunning(true);
    state.error = "";
    let first = true;
    try {
      while (state.index < steps.length) {
        if (state.status[state.index]?.ok) {
          state.index++;
          continue;
        }
        setWaiting(false);
        state.status[state.index] = null;
        save();
        if (first) {
          byId("annual").scrollIntoView({block: "start"});
          first = false;
        }
        const service = steps[state.index][0];
        const result = await window.thuDaysRead(service, year + "-01-01", year + "-12-31");
        if (stopping || result.cancelled) {
          state.error = "已停止，完成的查询仍保留在本次窗口。";
          break;
        }
        if (!result.success) {
          const login = service === "info";
          const label = login ? "登录失败" : "查询失败";
          state.status[state.index] = {ok: false, label, error: result.error || label};
          state.error = login ? "已完成的查询会保留，请重试登录。"
            : "已完成的查询会保留。你可以重试这一项，或跳过后继续查询。";
          break;
        }
        if (reportSession.bind(result.report_scope)) {
          state = {index: 0, status: [], error: ""};
          updateReport();
          if (service !== "info") continue;
        }
        const count = service === "info" ? null : reportSession.replaceOnline(service, result);
        state.status[state.index++] = {ok: true, label: count === null ? "已登录" : count + (service === "dining" ? " 笔" : " 条")};
        if (service !== "info") updateReport();
      }
    } catch (error) {
      state.error = describe(error);
    } finally {
      try {
        await window.thuDaysFinish();
      } finally {
        setRunning(false);
      }
    }
    save();
    history.replaceState(null, "", reportSession.moduleUrl("overview") + "#annual");
    byId("annual").scrollIntoView({block: "start"});
  }

  start.onclick = () => {
    state = {index: 0, status: [], error: ""};
    reportSession.chooseYear(year);
    reportSession.beginAnnual();
    updateReport();
    generate();
  };
  retry.onclick = () => {
    if (state.index === steps.length) state.index = 1;
    generate();
  };
  skip.onclick = () => {
    if (running || state.index === 0) return;
    state.status[state.index] = {...state.status[state.index], ok: false, label: "已跳过"};
    state.index++;
    generate();
  };
  if (state) draw();
})();
