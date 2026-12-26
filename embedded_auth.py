import asyncio
import hashlib
import json
import sys
from urllib.parse import urlencode, urlsplit

from campus_http import CARD, DISCOVERY, LEARN, SEATS, SPORTS, LoginRequired, ServiceError, origin
from school_auth import ACCOUNT_FORM, AUTH, INFO, INTERACTION, LABELS, NEW_ACCOUNT, READY, SELECT_LOGIN


ENTRIES = {
    "info": INFO,
    "dining": CARD + "/getTYSFLoginUrlRedirect",
    "library": SEATS + "/cas/index.php?" + urlencode({"callback": SEATS + "/home/web/f_second"}),
    "courses": LEARN + "/",
    "sports": SPORTS + "/venue/index.html",
    "books": DISCOVERY + "/ulink/hs/redirect/zh",
}
SITES = {origin(address) for address in ENTRIES.values()} | set(AUTH)


def allowed(url):
    return url == "about:blank" or origin(url) in SITES


def login_script(service):
    # 只在对应学校站点判断登录状态。登录表单和二次验证始终由本人操作。
    settings = json.dumps({"service": service, "dest": origin(ENTRIES[service]), "auth": AUTH})
    return """(() => {
        const {service, dest, auth} = """ + settings + """;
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
        if (location.origin !== dest) return {state:'away'};
        if (""" + READY[service] + """) {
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
        self.host = ""
        self.step = None
        self.signed_in = False
        self.rejected = {}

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
        else:
            raise ServiceError("当前系统不支持此认证控件。")
        view = LoginView(self.native.window, allowed, persistent=self.native.development, forgetting=forgetting)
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
        script = login_script(service)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 45
        await self.view.navigate(ENTRIES[service])
        while True:
            if self.native.stopping.is_set():
                raise asyncio.CancelledError
            if self.host and not self.view.presented:
                await self.hide()
            result = await self.view.evaluate(script)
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
                    if service != "dining" or any(c["name"] == "servicehall" and c["value"]
                            and c["domain"].lstrip(".") == urlsplit(CARD).hostname for c in cookies):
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
                await self.authenticate("info", bound=bound)
                self.signed_in = True
            if service == "info":
                return
            grant, cookies = await self.authenticate(service, bound=bound)
            headers = grant_headers(service, grant)
            self.rejected.pop(service, None)
            account = str(grant["account"]) if service == "books" else None
            return headers, account, cookies, grant["agent"]
        finally:
            self.step = None
            await self.hide()
            # 停止学校页面的脚本，应用内继续复用学校授权的会话。
            if self.view is not None and not self.native.stopping.is_set():
                await self.view.navigate("about:blank")

    async def close(self, *, forget=False):
        try:
            if forget and self.native.development and self.view is None:
                # 开发版刚启动时，也可以直接清除上次保留的登录状态。
                await self.start(forgetting=True)
            if self.view is not None:
                await self.view.close(forget=forget)
        finally:
            self.view = None
            self.signed_in = False
            self.rejected.clear()
            self.host = ""
            self.step = None
