import asyncio
import hashlib
import json
import sys
import threading
from urllib.parse import urlencode, urlsplit

from campus_http import (
    CARD, DISCOVERY, LEARN, REGISTRAR_HOST, SEATS, SPORTS, WEBVPN,
    LoginRequired, ServiceError, is_oauth_auth_url, is_webvpn_portal_url,
    needs_webvpn, origin,
)
from school_auth import (
    ACCOUNT_FORM, AUTH, INFO, INTERACTION, LABELS, NEW_ACCOUNT, READY,
    SELECT_LOGIN, WEBVPN_PORTAL, WEBVPN_READY,
)


ENTRIES = {
    "info": INFO,
    "dining": CARD + "/getTYSFLoginUrlRedirect",
    "library": SEATS + "/cas/index.php?" + urlencode({"callback": SEATS + "/home/web/f_second"}),
    "courses": LEARN + "/",
    "sports": SPORTS + "/venue/index.html",
    "books": DISCOVERY + "/ulink/hs/redirect/zh",
}
SITES = {origin(address) for address in ENTRIES.values()} | set(AUTH)
# 网络学堂登录完成后会跳转到教务系统，需允许该合法主框架地址。
SITES.add(f"https://{REGISTRAR_HOST}")
INFO_HOST = urlsplit(INFO).hostname.lower()


def allowed(url):
    if url == "about:blank":
        return True
    try:
        address = urlsplit(str(url))
        port = address.port
    except ValueError:
        return False
    if origin(url) in SITES:
        return True
    # 扫码回调偶尔显式带上 HTTPS 默认端口；其它端口仍必须拒绝。
    return address.scheme == "https" and port == 443 and \
        f"https://{address.hostname}" in SITES


class NavigationPolicy:
    # 仅在校外首次登录（info 阶段）启用 WebVPN 门户与 OAuth 回调白名单，其余阶段关闭。
    def __init__(self):
        self._lock = threading.Lock()
        self._webvpn_enabled = False

    @property
    def webvpn_enabled(self):
        with self._lock:
            return self._webvpn_enabled

    def configure(self, service, *, webvpn=False):
        with self._lock:
            self._webvpn_enabled = service == "info" and bool(webvpn)

    def __call__(self, url):
        if allowed(url):
            return True
        with self._lock:
            if not self._webvpn_enabled:
                return False
            return is_oauth_auth_url(url) or is_webvpn_portal_url(url)


def login_script(service, *, webvpn=False):
    # 只在对应学校站点判断登录状态。登录表单和二次验证始终由本人操作。
    settings = json.dumps({
        "service": service, "dest": origin(ENTRIES[service]), "auth": AUTH,
        "webvpn": WEBVPN, "useWebvpn": bool(webvpn),
    })
    return """(() => {
        const {service, dest, auth, webvpn, useWebvpn} = """ + settings + """;
        if (!document.body || document.readyState === 'loading') return null;
        if (auth.includes(location.origin)) {
            if (!(""" + SELECT_LOGIN + """)()) return null;
            if (!(""" + INTERACTION + """)()) {
                delete window.thuPromptSince;
                return {state:'redirect', host:location.hostname};
            }
            window.thuPromptSince ??= performance.now();
            return {state:performance.now() - window.thuPromptSince >= (service==='info' ? 350 : 1500)
                ? 'prompt' : 'redirect', host:location.hostname, accountForm:(""" + ACCOUNT_FORM + """)()};
        }
        const atWebvpn = service === 'info' && useWebvpn && location.origin === webvpn && location.pathname === '/';
        const atDest = atWebvpn || location.origin === dest;
        if (!atDest) return {state:'away'};
        const ready = atWebvpn ? (""" + WEBVPN_READY + """) : (""" + READY[service] + """);
        if (ready) {
            const grant = {state:'ready', agent:navigator.userAgent};
            if (service === 'sports') grant.token = JSON.parse(localStorage.getItem('token'));
            if (service === 'books') {
                grant.token = localStorage.getItem('primoExploreJwt');
                grant.account = JSON.parse(localStorage.getItem('userInfo'))?.accountid;
            }
            return grant;
        }
        if (!window.thuStarted) {
            let link;
            if (service === 'courses' && location.pathname === '/f/login')
                link = document.getElementById('loginButtonId');
            if (service === 'sports' || service === 'books') {
                const label = service === 'sports' ? '统一身份认证登录' : '统一认证';
                link = [...document.querySelectorAll('button,[role=button]')].find(el =>
                    el.getClientRects().length && !el.disabled && el.innerText.trim() === label);
            }
            if (link) {
                window.thuStarted = true;
                link.click();
            }
        }
        return {state:'away'};
    })()"""


def grant_headers(service, grant):
    if service not in ("sports", "books"):
        return {}
    token = grant.get("token")
    if not isinstance(token, str) or not token:
        raise LoginRequired(f"{LABELS[service]}未确认登录，请重试。")
    if service == "sports":
        return {"token": token}
    if not grant.get("account"):
        raise LoginRequired("图书馆未确认读者身份。")
    return {"PrimoAuthorization": "Bearer " + token}


class EmbeddedLogin:
    def __init__(self, native):
        self.native = native
        self.view = None
        self.policy = NavigationPolicy()
        self.host = ""
        self.step = None
        self.signed_in = False
        self.webvpn_refresh = False
        self.rejected = {}

    def invalidate_webvpn(self):
        self.signed_in = False
        self.webvpn_refresh = True

    def invalidate(self, service, headers):
        if service == "sports":
            token = headers.get("token")
        elif service == "books":
            token = headers.get("PrimoAuthorization", "").removeprefix("Bearer ")
        else:
            return
        if token:
            self.rejected[service] = hashlib.sha256(token.encode()).digest()

    async def start(self, *, forgetting=False):
        if self.view is not None:
            return
        if sys.platform == "darwin":
            from embedded_macos import LoginView
        elif sys.platform == "win32":
            from embedded_windows import LoginView
        elif sys.platform == "linux":
            from embedded_linux import LoginView
        else:
            raise ServiceError("当前系统不支持此认证控件。")
        self.policy = NavigationPolicy()
        view = LoginView(self.native.window, self.policy, persistent=self.native.development, forgetting=forgetting)
        await view.start()
        self.view = view

    async def show(self, host):
        if "https://" + host not in AUTH:
            raise LoginRequired("请在清华统一认证页完成登录。")
        if host == self.host and self.view.presented:
            return
        self.host = host
        await self.native.auth(True, host)
        await self.view.visible(host)

    async def hide(self):
        if not self.host:
            return
        if self.native.stopping.is_set() or self.view is None:
            self.host = ""
            return
        try:
            await self.view.visible("")
            await self.native.auth(False)
        finally:
            if self.view is None or not self.view.presented:
                self.host = ""

    async def authenticate(self, service, *, bound):
        self.step = service
        label = LABELS[service]
        use_webvpn = await needs_webvpn(INFO, INFO_HOST) if service == "info" else False
        if self.native.stopping.is_set():
            raise asyncio.CancelledError
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 45
        self.policy.configure(service, webvpn=use_webvpn)
        entry = WEBVPN_PORTAL if (service == "info" and use_webvpn) else ENTRIES[service]
        await self.view.navigate(entry)
        while True:
            if self.native.stopping.is_set():
                raise asyncio.CancelledError
            if self.host and not self.view.presented:
                await self.hide()
            result = await self.view.evaluate(login_script(service, webvpn=use_webvpn))
            if result:
                state = result["state"]
                if state == "prompt" or (self.host and state == "redirect"):
                    if bound and result.get("accountForm"):
                        raise LoginRequired(NEW_ACCOUNT)
                    await self.show(result["host"])
                    deadline = loop.time() + 45
                elif state in ("away", "ready"):
                    await self.hide()
                if state == "ready":
                    token = result.get("token")
                    if (service in self.rejected and isinstance(token, str)
                            and hashlib.sha256(token.encode()).digest() == self.rejected[service]):
                        # 只清除应用内已被对应系统拒绝的业务登录，保留统一认证。
                        storage_key = {"sports": "token", "books": "primoExploreJwt"}[service]
                        site = origin(ENTRIES[service])
                        cleared = await self.view.evaluate(f"""(() => {{
                            if (location.origin !== {json.dumps(site)}) return false;
                            localStorage.removeItem({json.dumps(storage_key)});
                            return true;
                        }})()""")
                        if not cleared:
                            raise LoginRequired(f"{label}登录页面发生变化，请重试。")
                        del self.rejected[service]
                        await self.view.navigate(ENTRIES[service])
                        continue
                    cookies = await self.view.cookies()
                    has_webvpn = (not use_webvpn or any(
                        c["value"] and c["domain"].lstrip(".").lower() == "webvpn.tsinghua.edu.cn"
                        for c in cookies))
                    has_card = (service != "dining" or any(
                        c["name"] == "servicehall" and c["value"]
                        and c["domain"].lstrip(".") == urlsplit(CARD).hostname for c in cookies))
                    if has_webvpn and has_card:
                        return result, cookies
            if loop.time() >= deadline:
                raise LoginRequired(f"{label}授权超时，请检查校园网后重试。")
            await asyncio.sleep(0.18)

    async def authorize(self, service, *, bound):
        if service == "info" and self.signed_in:
            return
        try:
            await self.start()
            if not self.signed_in:
                if self.webvpn_refresh:
                    await self.view.clear_cookies(("webvpn.tsinghua.edu.cn", "oauth.tsinghua.edu.cn"))
                await self.authenticate("info", bound=bound)
                self.signed_in = True
                self.webvpn_refresh = False
            if service == "info":
                return
            grant, cookies = await self.authenticate(service, bound=bound)
            headers = grant_headers(service, grant)
            self.rejected.pop(service, None)
            account = str(grant["account"]) if service == "books" else None
            return headers, account, cookies, grant["agent"]
        finally:
            self.step = None
            try:
                await self.hide()
                # 停止学校页面的脚本，应用内继续复用学校授权的会话。
                if self.view is not None and not self.native.stopping.is_set():
                    await self.view.navigate("about:blank")
            finally:
                self.policy.configure(None)

    async def close(self, *, forget=False):
        try:
            if forget and self.native.development and self.view is None:
                # 开发版刚启动时，也可以直接清除上次保留的登录状态。
                await self.start(forgetting=True)
            if self.view is not None:
                await self.view.close(forget=forget)
        finally:
            self.view = None
            self.policy = NavigationPolicy()
            self.signed_in = False
            self.webvpn_refresh = False
            self.rejected.clear()
            self.host = ""
            self.step = None
