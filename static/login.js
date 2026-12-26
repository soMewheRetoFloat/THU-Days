const service = document.body.dataset.module;
const form = document.querySelector("#query");
const button = form.querySelector("[type=submit]");
const { start_date: start, end_date: end } = form.elements;
const statusLine = document.querySelector("#status");
const yearPicker = document.querySelector("#year");
const currentYear = reportSession.year;
function restoreDates() {
  start.value = sessionStorage.getItem("thu-query-start_date") ?? `${currentYear}-01-01`;
  end.value = sessionStorage.getItem("thu-query-end_date") ?? `${currentYear}-12-31`;
  syncYear();
}
function syncYear() {
  const year = start.value.slice(0, 4);
  const fullYear = start.value === `${year}-01-01` && end.value === `${year}-12-31`;
  yearPicker.value = fullYear && yearPicker.querySelector(`option[value="${year}"]`)
    ? year : "custom";
  end.setCustomValidity("");
}
function saveDates() {
  syncYear();
  if (start.value && yearPicker.querySelector(`option[value="${start.value.slice(0,4)}"]`)) {
    reportSession.year = Number(start.value.slice(0,4));
    sessionStorage.setItem("thu-year", reportSession.year);
  }
  for (const field of [start, end])
    sessionStorage.setItem("thu-query-" + field.name, field.value);
  reportSession.updateNavigation();
  syncResume();
}
function syncResume() {
  for (const id of ["resume", "resumeCustom"]) {
    const link = document.getElementById(id);
    const report = reportSession.read(service, id === "resumeCustom");
    link.hidden = !report;
    link.querySelector("small").textContent = report ? report.start + " — " + report.end : "";
  }
}
sessionStorage.removeItem("thu-query-idserial");
sessionStorage.removeItem("thu-report-owner");
if (new URLSearchParams(location.search).get("login") === "new") {
  reportSession.reset();
  history.replaceState(null, "", "/?module=" + service);
}
window.addEventListener("pageshow", () => {
  restoreDates();
  syncResume();
});
yearPicker.addEventListener("change", () => {
  const year = yearPicker.value;
  if (year === "custom") {
    start.focus();
    return;
  }
  start.value = `${year}-01-01`;
  end.value = `${year}-12-31`;
  saveDates();
});
for (const field of [start, end])
  field.addEventListener("input", saveDates);
if (typeof window.thuDaysRead !== "function") {
  button.disabled = true;
  statusLine.textContent = "在线查询请使用 THU-Days 桌面版。你也可以先看看样例。";
}
form.onsubmit = async (event) => {
  event.preventDefault();
  if (button.disabled) return;
  if (start.value > end.value) {
    end.setCustomValidity("结束日期不能早于开始日期");
    end.reportValidity();
    return;
  }
  button.disabled = true;
  yearPicker.disabled = start.disabled = end.disabled = true;
  statusLine.textContent = "";
  try {
    const result = await window.thuDaysSingle(start.value, end.value);
    finishQuery(result);
  } catch (error) {
    statusLine.textContent = error.name === "QuotaExceededError"
      ? "此窗口可用空间不足，请缩短查询日期后重试。" : error.message;
  } finally {
    button.disabled = false;
    yearPicker.disabled = start.disabled = end.disabled = false;
  }
};

function finishQuery(result) {
  if (!result.success) {
    statusLine.textContent = result.error || "查询失败，请重试。";
    return;
  }
  reportSession.replaceOnline(service, result);
  const target = reportSession.reports[service] +
    (reportSession.isCustom(service, result.report) ? "?range=custom" : "");
  location.replace(target);
}
