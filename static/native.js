(() => {
  if (!navigator.userAgent.endsWith("THUDaysDesktop/1") || window !== window.top) return;
  if (location.protocol !== "http:" || !["127.0.0.1", "localhost", "[::1]"].includes(location.hostname)) return;
  const ready = new Promise(resolve => {
    if (window.pywebview?.api?.desktop) resolve();
    else window.addEventListener("pywebviewready", resolve, {once: true});
  });
  const actions = ["Read", "Finish", "Reset", "Cancel"];
  if (navigator.userAgent.includes("THUDaysRelease/1")) actions.push("Update");
  for (const name of actions) {
    window["thuDays" + name] = async (...args) => {
      await ready;
      return window.pywebview.api.desktop(name, args);
    };
  }
  if (navigator.userAgent.includes("THUDaysDev/1")) {
    window.thuDaysReloadQueries = async () => {
      await ready;
      return window.pywebview.api.desktop("ReloadQueries", []);
    };
  }
})();
