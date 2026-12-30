import asyncio
import hashlib
import json
import os
import webbrowser
from contextlib import AsyncExitStack, asynccontextmanager
from urllib.parse import unquote, urlencode, urlsplit

from campus_http import (
    CARD, DISCOVERY, LEARN, LOGIN, ORIGINS, SEATS, SPORTS, TSINGHUA_HOST, WEBVPN,
    LoginRequired, _has_unsafe_path, is_oauth_auth_url, is_webvpn_portal_url, needs_webvpn, origin,
)


INFO = "https://info.tsinghua.edu.cn/f/info/gxfw_fg/common/index"
INFO_HOST = urlsplit(INFO).hostname.lower()
WEBVPN_PORTAL = WEBVPN + "/"
AUTH = (LOGIN, "https://idp.tsinghua.edu.cn")
AUTH_HELP = ("/f/recovery/", "/f/activation/", "/ui/activation/", "/f/register/", "/f/help/", "/res/")
IN_APP_ORIGINS = {origin(INFO), *AUTH, *(site for sites in ORIGINS.values() for site in sites)}


def external_auth_url(url, *, new_window=False, user_link=False):
    if not url or any(ord(ch) <= 0x20 or ord(ch) == 0x7f for ch in url):
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    host = parts.hostname
    if (parts.scheme != "https" or not host or port not in (None, 443)
            or parts.username is not None or parts.password is not None
            or (host != "tsinghua.edu.cn" and not TSINGHUA_HOST.fullmatch(host))
            or _has_unsafe_path(parts.path)):
        return None
    if new_window:
        return url
    path = unquote(parts.path).lower()
    if f"https://{host}" in AUTH:
        return url if path.startswith(AUTH_HELP) or path.endswith(".pdf") else None
    return url if user_link else None


def seat_callback(url):
    # 座位系统指定的回调使用 HTTP。仅对这个入口保留查询参数并使用 HTTPS。
    parts = urlsplit(url)
    if (parts.scheme == "http" and parts.netloc == urlsplit(SEATS).netloc
            and parts.path == "/api/id_tsinghua_callback" and parts.query and not parts.fragment):
        return parts._replace(scheme="https").geturl()
    return None


LABELS = {"info": "信息门户", "dining": "校园卡", "library": "图书馆座位",
          "courses": "网络学堂", "sports": "体育场馆", "books": "图书馆借阅"}
SELECT_LOGIN = """() => {
    const boxes = [...document.querySelectorAll('input[type=checkbox][name=singleLogin]')];
    if (!boxes.length) return true;
    const root = document.documentElement;
    for (const box of boxes) {
        if (!box.dataset.thuWatch) {
            box.dataset.thuWatch = "1";
            box.addEventListener('click', event => {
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
}"""


async def login_page(context):
    page = await context.new_page()
    session = await context.new_cdp_session(page)

    async def secure_request(event):
        # 在 Chromium 发出明文请求前处理每次跳转，座位回调只向对应的 HTTPS 入口发送。
        target = seat_callback(event["request"]["url"])
        params = {"requestId": event["requestId"]}
        if target and event["request"]["method"] == "GET":
            await session.send("Fetch.fulfillRequest", {
                **params, "responseCode": 307, "responseHeaders": [{"name": "Location", "value": target}],
            })
        else:
            await session.send("Fetch.failRequest", {**params, "errorReason": "BlockedByClient"})

    session.on("Fetch.requestPaused", secure_request)
    await session.send("Fetch.enable", {"patterns": [{"urlPattern": "http://*", "requestStage": "Request"}]})
    return page


@asynccontextmanager
async def login_window(context, cookies, *, background):
    # Linux 桌面窗口和浏览器测试使用 Playwright。
    from playwright.async_api import async_playwright

    if not background:
        if context is None:
            raise LoginRequired("需要在应用内完成认证。")
        await context.add_cookies(cookies)
        page = await login_page(context)
        try:
            yield page
        finally:
            if not page.is_closed():
                await page.close()
        return
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=True, chromium_sandbox=True,
            channel="chromium" if os.environ.get("PLAYWRIGHT_BROWSERS_PATH") else "chrome",
            ignore_default_args=["--password-store=basic", "--use-mock-keychain"],
        )
        try:
            ctx = await browser.new_context(no_viewport=True, accept_downloads=False, locale="zh-CN",
                                            storage_state={"cookies": cookies, "origins": []})
            yield await login_page(ctx)
        finally:
            await browser.close()


READY = {
    "info": r"/我的工作台|教学日历|安全退出|退出登录/.test(document.body.innerText.replace(/\s/g,''))",
    "dining": "document.querySelector('#logintype')?.value",
    "library": "!location.pathname.startsWith('/cas/') && location.pathname !== '/api/id_tsinghua_callback'",
    "courses": "location.pathname.startsWith('/f/wlxt/')",
    "sports": "localStorage.getItem('token') && document.body.innerText.includes('个人中心')",
    "books": "localStorage.getItem('primoExploreJwt') && localStorage.getItem('userInfo') && "
             "document.body.innerText.includes('借阅历史')",
}
WEBVPN_READY = (
    "!document.querySelector('input[type=password], form[action*=\"login\" i]') && "
    r"/退出|注销|安全退出|我的收藏|校内|资源|常用/.test(document.body.innerText.replace(/\s/g,''))"
)

# 只检查登录方式是否可见，不读取账号、密码和验证码。
ACCOUNT_FORM = r"""() => {
    const visible = el => el.getClientRects().length && getComputedStyle(el).visibility === 'visible';
    return [...document.querySelectorAll(
        'input[type=password],input[autocomplete=username],input[name=i_user],input[name=username],#smrzForm'
    )].some(el => visible(el) && !el.disabled) ||
        /扫码登录|切换账号登录/.test(document.body.innerText.replace(/\s/g, ''));
}"""
NEW_ACCOUNT = "学校要求重新输入账号。请先点右上角「切换账号」清除原有登录和报告，再登录。"

# 自动跳转也会经过认证域名。只有持续显示本人操作控件或明确验证提示时才弹窗。
INTERACTION = r"""() => {
    if (!document.body || document.readyState === 'loading') return false;
    const visible = el => el.getClientRects().length && getComputedStyle(el).visibility === 'visible';
    const form = [...document.querySelectorAll(
        'input[type=password],input[autocomplete=one-time-code],input[name=i_user],input[name=username],#smrzForm'
    )].some(el => visible(el) && !el.disabled);
    const text = document.body.innerText.replace(/\s/g, '');
    const verify = /请输入验证码|请扫码|扫码登录|二次验证|双因子认证|请确认登录|请在手机|动态口令|请完成身份验证|请使用.*扫码|批准登录|验证身份|是否信任|信任此浏览器|信任此设备|记住此浏览器|实名认证登录/.test(text);
    const consent = [...document.querySelectorAll('button,input[type=submit],[role=button]')]
        .some(el => visible(el) && !el.disabled && /确认授权|同意授权|继续登录|发送验证码|记为信任|信任此浏览器|暂不信任|不再提示/.test(el.innerText || el.value));
    return form || verify || consent;
}"""


async def login_state(page, service, *, foreground, bound=False, webvpn=False):
    dest = origin(INFO) if service == "info" else ORIGINS[service][0]
    state = """({auth, dest, webvpn, useWebvpn, foreground}) => {
        const atWebvpn = useWebvpn && location.origin === webvpn && location.pathname === '/';
        const atDest = atWebvpn || location.origin === dest;
        if (atDest && document.body && (atWebvpn ? (""" + WEBVPN_READY + """) : (""" + READY[service] + """))) return 'ready';
        if (!auth.includes(location.origin)) return false;
        if (foreground && !(""" + SELECT_LOGIN + """)()) return false;
        if (!(""" + INTERACTION + """)()) {
            delete window.thuPromptSince;
            return false;
        }
        window.thuPromptSince ??= performance.now();
        if (performance.now() - window.thuPromptSince < (foreground ? 650 : 1500)) return false;
        return (""" + ACCOUNT_FORM + """)() ? 'account' : 'prompt';
    }"""
    check = await page.wait_for_function(
        state, arg={"auth": list(AUTH), "dest": dest, "webvpn": WEBVPN,
                    "useWebvpn": service == "info" and bool(webvpn),
                    "foreground": foreground}, polling=150, timeout=45000)
    result = await check.json_value()
    if result == "account":
        if bound:
            raise LoginRequired(NEW_ACCOUNT)
        return "prompt"
    return result


async def _clear_rejected_token(page, service, headers, rejected):
    if not rejected or service not in ("sports", "books"):
        return False
    token = headers.get("token") if service == "sports" else headers.get("PrimoAuthorization", "").removeprefix("Bearer ")
    if not token or hashlib.sha256(token.encode()).digest() != rejected:
        return False
    storage_key = {"sports": "token", "books": "primoExploreJwt"}[service]
    site = ORIGINS[service][0]
    cleared = await page.evaluate(
        "([site, key]) => { if (location.origin !== site) return false; localStorage.removeItem(key); return true; }",
        [site, storage_key],
    )
    if not cleared:
        raise LoginRequired(f"{LABELS[service]}登录页面发生变化，请重试。")
    return True


def _is_loopback_http(url):
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    return (parts.scheme == "http" and parts.hostname == "127.0.0.1"
            and parts.username is None and parts.password is None and port is not None)


@asynccontextmanager
async def _route_auth_links(page, *, open_external=webbrowser.open_new_tab):
    from playwright.async_api import Error as PlaywrightError

    context = page.context
    popups = set()

    async def navigate(route):
        request = route.request
        try:
            frame = request.frame
        except PlaywrightError:
            frame = None
        if frame is None:
            if (request.is_navigation_request() and origin(page.url) in AUTH
                    and not _is_loopback_http(request.url)):
                # 使用 blockedbyclient 让新标签页立即完成初始化并触发 popup 事件关闭空白页。
                await route.abort("blockedbyclient")
                if request.method == "GET":
                    target = external_auth_url(request.url, new_window=True)
                    if target:
                        await asyncio.to_thread(open_external, target)
                return
            await route.continue_()
            return
        if frame.page in popups:
            await route.abort("aborted")
            if request.method == "GET" and request.is_navigation_request() and origin(page.url) in AUTH:
                target = external_auth_url(request.url, new_window=True)
                if target:
                    await asyncio.to_thread(open_external, target)
            return
        if (frame == page.main_frame and request.method == "GET"
                and request.is_navigation_request() and origin(page.url) in AUTH):
            user_link = request.redirected_from is None and origin(request.url) not in IN_APP_ORIGINS
            target = external_auth_url(request.url, user_link=user_link)
            if target:
                await route.abort("aborted")
                await asyncio.to_thread(open_external, target)
                return
        await route.continue_()

    async def popup(window):
        if origin(page.url) not in AUTH:
            return
        popups.add(window)
        try:
            if not window.is_closed():
                await window.close()
        except PlaywrightError:
            pass
        finally:
            popups.discard(window)

    await context.route("**/*", navigate)
    page.on("popup", popup)
    try:
        yield
    finally:
        page.remove_listener("popup", popup)
        try:
            await context.unroute("**/*", navigate)
        except PlaywrightError:
            pass


@asynccontextmanager
async def interactive_login(context, cookies, url, service, on_prompt, *, bound=False, rejected=None):
    info_entry = service == "info" and (
        url == INFO or is_oauth_auth_url(url) or is_webvpn_portal_url(url)
    )
    if not info_entry and origin(url) not in AUTH:
        raise LoginRequired("学校认证入口已变化，请重新登录。")
    shown = False
    pending_rejected = rejected
    use_webvpn = await needs_webvpn(INFO, INFO_HOST) if service == "info" else False
    entry = WEBVPN_PORTAL if (service == "info" and use_webvpn and url == INFO) else url
    try:
        async with login_window(context, cookies, background=False) as page, _route_auth_links(page):
            await page.goto(entry, wait_until="domcontentloaded")
            while True:
                while await login_state(page, service, foreground=True, bound=bound,
                                        webvpn=use_webvpn) == "prompt":
                    if not shown:
                        await page.bring_to_front()
                        await on_prompt(True)
                        shown = True
                    # 等待本人操作期间不限制时长。离开认证站后只等待校方确认结果。
                    await page.wait_for_function("""auth => !auth.includes(location.origin) ||
                        (document.body && (""" + ACCOUNT_FORM + """)() && """ +
                        json.dumps(bound) + ")", arg=list(AUTH), timeout=0)
                    if origin(page.url) in AUTH:
                        raise LoginRequired(NEW_ACCOUNT)
                if pending_rejected and service in ("sports", "books"):
                    headers, _ = await service_grant(page, service)
                    if await _clear_rejected_token(page, service, headers, pending_rejected):
                        pending_rejected = None
                        await start_service(page, service)
                        continue
                break
            yield page
    finally:
        if shown:
            await on_prompt(False)


async def start_service(page, service):
    if service == "dining":
        await page.goto(CARD + "/getTYSFLoginUrlRedirect", wait_until="domcontentloaded")
    elif service == "library":
        params = urlencode({"callback": SEATS + "/home/web/f_second"})
        await page.goto(SEATS + "/cas/index.php?" + params, wait_until="domcontentloaded")
    elif service == "courses":
        await page.goto(LEARN + "/", wait_until="domcontentloaded")
        if origin(page.url) == LEARN and page.url.split("?")[0] == LEARN + "/f/login":
            await page.locator("#loginButtonId").click()
    elif service == "sports":
        await page.goto(SPORTS + "/venue/index.html", wait_until="domcontentloaded")
        login = page.get_by_role("button", name="统一身份认证登录", exact=True)
        center = page.get_by_role("menuitem", name="个人中心", exact=True)
        await login.or_(center).filter(visible=True).first.wait_for()
        if origin(page.url) == SPORTS and await login.is_visible():
            await login.click()
    elif service == "books":
        await page.goto(DISCOVERY + "/ulink/hs/redirect/zh", wait_until="domcontentloaded")
        login = page.get_by_role("button", name="统一认证", exact=True)
        await login.or_(page.get_by_role("link", name="借阅历史", exact=True)).filter(visible=True).first.wait_for()
        if origin(page.url) == DISCOVERY and await login.is_visible():
            await login.click()
    else:
        raise ValueError("没有此项学校服务。")


async def service_grant(page, service):
    if origin(page.url) != ORIGINS[service][0]:
        raise LoginRequired("学校登录页面发生变化，请重新认证。")
    if service == "dining":
        for _ in range(60):
            if any(c["name"] == "servicehall" and c["value"]
                   for c in await page.context.cookies(CARD + "/business/querySelfTradeList")):
                return {}, None
            await asyncio.sleep(0.25)
        raise LoginRequired("校园卡尚未签发服务凭证。")
    if service == "sports":
        token = await page.evaluate("site => location.origin === site && localStorage.getItem('token')", SPORTS)
        if not token:
            raise LoginRequired("场馆系统未建立登录会话。")
        value = json.loads(token)
        if not isinstance(value, str) or not value:
            raise LoginRequired("无法确认场馆系统的登录状态。")
        return {"token": value}, None
    if service == "books":
        grant = await page.evaluate("""site => {
            if (location.origin !== site) return null;
            return {token: localStorage.getItem('primoExploreJwt'),
                    account: JSON.parse(localStorage.getItem('userInfo'))?.accountid};
        }""", DISCOVERY)
        if not grant or not grant.get("token") or not grant.get("account"):
            raise LoginRequired("图书馆未确认读者身份。")
        return {"PrimoAuthorization": "Bearer " + grant["token"]}, str(grant["account"])
    return {}, None


async def authorize_service(background, service, context, on_prompt, *, bound=False, rejected=None):
    await start_service(background, service)
    async with AsyncExitStack() as windows:
        page = background
        if await login_state(background, service, foreground=False, bound=bound) == "prompt":
            cookies = await background.context.cookies([*AUTH, *ORIGINS[service]])
            page = await windows.enter_async_context(
                interactive_login(context, cookies, background.url, service, on_prompt, bound=bound, rejected=rejected))
            await background.context.add_cookies(await page.context.cookies(list(AUTH)))
        headers, account = await service_grant(page, service)
        if page is background and await _clear_rejected_token(background, service, headers, rejected):
            await start_service(background, service)
            if await login_state(background, service, foreground=False, bound=bound) == "prompt":
                cookies = await background.context.cookies([*AUTH, *ORIGINS[service]])
                page = await windows.enter_async_context(
                    interactive_login(context, cookies, background.url, service, on_prompt,
                                      bound=bound, rejected=rejected))
                await background.context.add_cookies(await page.context.cookies(list(AUTH)))
            headers, account = await service_grant(page, service)
        return headers, account, await page.context.cookies(), await page.evaluate("navigator.userAgent")
