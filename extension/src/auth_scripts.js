// 注入学校标签页的纯函数：仅检测控件可见性与登录状态，绝不读取密码、账号或验证码输入框的值。

export function inspectAuthPage(config) {
  const { service, dest, auth, webvpn, useWebvpn } = config;
  if (!document.body || document.readyState === "loading") return null;

  const isVisible = (el) =>
    el.getClientRects().length > 0 && getComputedStyle(el).visibility === "visible";

  function syncSingleLogin() {
    const boxes = [...document.querySelectorAll('input[type="checkbox"][name="singleLogin"]')];
    if (!boxes.length) return true;
    const root = document.documentElement;
    for (const box of boxes) {
      if (!box.dataset.thuWatch) {
        box.dataset.thuWatch = "1";
        box.addEventListener("click", (event) => {
          if (!event.isTrusted) return;
          root.dataset.thuSingleLoginManual = "1";
          for (const other of boxes) {
            if (other !== box && !other.disabled) other.checked = box.checked;
          }
        });
      }
    }
    if (document.readyState !== "complete") return false;
    if (!root.dataset.thuSingleLoginManual) {
      for (const box of boxes) {
        if (!box.disabled && !box.checked) box.click();
      }
    }
    return true;
  }

  function hasAccountForm() {
    const selectors =
      'input[type="password"],input[autocomplete="username"],input[name="i_user"],input[name="username"],#smrzForm';
    const hasField = [...document.querySelectorAll(selectors)].some(
      (el) => isVisible(el) && !el.disabled,
    );
    if (hasField) return true;
    return /扫码登录|切换账号登录/.test(document.body.innerText.replace(/\s/g, ""));
  }

  function needsInteraction() {
    const selectors =
      'input[type="password"],input[autocomplete="one-time-code"],input[name="i_user"],input[name="username"],#smrzForm';
    const form = [...document.querySelectorAll(selectors)].some(
      (el) => isVisible(el) && !el.disabled,
    );
    const text = document.body.innerText.replace(/\s/g, "");
    const verify =
      /请输入验证码|请扫码|扫码登录|二次验证|双因子认证|请确认登录|请在手机|动态口令|请完成身份验证|请使用.*扫码|批准登录|验证身份|是否信任|信任此浏览器|信任此设备|记住此浏览器|实名认证登录/.test(
        text,
      );
    const consent = [...document.querySelectorAll('button,input[type="submit"],[role="button"]')].some(
      (el) =>
        isVisible(el) &&
        !el.disabled &&
        /确认授权|同意授权|继续登录|发送验证码|记为信任|信任此浏览器|暂不信任|不再提示/.test(
          el.innerText || el.value || "",
        ),
    );
    return form || verify || consent;
  }

  if (auth.includes(location.origin)) {
    if (!syncSingleLogin()) return null;
    if (!needsInteraction()) {
      delete window.thuPromptSince;
      return { state: "redirect", host: location.hostname };
    }
    window.thuPromptSince ??= performance.now();
    const waitMs = service === "info" ? 350 : 1500;
    return {
      state: performance.now() - window.thuPromptSince >= waitMs ? "prompt" : "redirect",
      host: location.hostname,
      accountForm: hasAccountForm(),
    };
  }

  const atWebvpn =
    service === "info" && useWebvpn && location.origin === webvpn && location.pathname === "/";
  const atDest = atWebvpn || location.origin === dest;
  if (!atDest) return { state: "away" };

  let ready = false;
  if (atWebvpn) {
    ready =
      !document.querySelector('input[type="password"], form[action*="login" i]') &&
      /退出|注销|安全退出|我的收藏|校内|资源|常用/.test(
        document.body.innerText.replace(/\s/g, ""),
      );
  } else if (service === "info") {
    ready = /我的工作台|教学日历|安全退出|退出登录/.test(
      document.body.innerText.replace(/\s/g, ""),
    );
  } else if (service === "dining") {
    ready = Boolean(document.querySelector("#logintype")?.value);
  } else if (service === "library") {
    ready =
      !location.pathname.startsWith("/cas/") &&
      location.pathname !== "/api/id_tsinghua_callback";
  } else if (service === "courses") {
    ready = location.pathname.startsWith("/f/wlxt/");
  } else if (service === "sports") {
    ready = Boolean(
      localStorage.getItem("token") && document.body.innerText.includes("个人中心"),
    );
  } else if (service === "books") {
    ready = Boolean(
      localStorage.getItem("primoExploreJwt") &&
        localStorage.getItem("userInfo") &&
        document.body.innerText.includes("借阅历史"),
    );
  }

  if (ready) {
    const grant = { state: "ready", agent: navigator.userAgent };
    if (service === "sports") {
      try {
        grant.token = JSON.parse(localStorage.getItem("token"));
      } catch {
        grant.token = null;
      }
    }
    if (service === "books") {
      grant.token = localStorage.getItem("primoExploreJwt");
      try {
        grant.account = JSON.parse(localStorage.getItem("userInfo"))?.accountid ?? null;
      } catch {
        grant.account = null;
      }
    }
    return grant;
  }

  if (!window.thuStarted) {
    let link = null;
    if (service === "courses" && location.pathname === "/f/login") {
      link = document.getElementById("loginButtonId");
    }
    if (service === "sports" || service === "books") {
      const label = service === "sports" ? "统一身份认证登录" : "统一认证";
      link = [...document.querySelectorAll("button,[role=button]")].find(
        (el) => el.getClientRects().length > 0 && !el.disabled && el.innerText.trim() === label,
      );
    }
    if (link) {
      window.thuStarted = true;
      link.click();
    }
  }
  return { state: "away" };
}

export function clearRejectedTokenInPage(site, storageKey) {
  if (location.origin !== site) return false;
  localStorage.removeItem(storageKey);
  return true;
}
