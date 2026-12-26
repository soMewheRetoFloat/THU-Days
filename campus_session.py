import hashlib

import campus_api
from campus_http import LoginRequired, service_client
from embedded_auth import EmbeddedLogin
from school_auth import INFO, LABELS, authorize_service, interactive_login, login_window


def _token_digest(service, headers):
    if service == "sports":
        token = headers.get("token")
    elif service == "books":
        token = headers.get("PrimoAuthorization", "").removeprefix("Bearer ")
    else:
        return None
    return hashlib.sha256(token.encode()).digest() if token else None


class CampusSession:
    def __init__(self, native=None):
        self.clients = {}
        self.cookies = []
        self.account = None
        # 即使最后一个业务会话过期，窗口仍可能保留该账号的报告。
        self.bound = False
        self.webvpn_refresh = False
        self.rejected = {}
        self.login = EmbeddedLogin(native) if native is not None else None

    def remember_sso(self, cookies):
        # 同一个应用窗口中可复用学校签发的统一认证与 WebVPN 会话，各项业务会话单独保管。
        self.cookies = [c for c in cookies if c["domain"].lstrip(".").lower() in {
            "id.tsinghua.edu.cn", "idp.tsinghua.edu.cn", "tsinghua.edu.cn",
            "webvpn.tsinghua.edu.cn", "oauth.tsinghua.edu.cn",
        }]

    async def authorize(self, service, context, on_prompt):
        if service in self.clients:
            return
        if self.login is not None:
            grant = await self.login.authorize(service, bound=self.bound)
        else:
            grant = await self.authorize_browser(service, context, on_prompt)
        if service != "info":
            # 认证窗口退出成功后，业务会话和账号标记一起生效。
            headers, account, cookies, agent = grant
            self.clients[service] = service_client(service, cookies, agent, headers)
            self.rejected.pop(service, None)
            if service == "books":
                self.account = account
            self.bound = True

    async def authorize_browser(self, service, context, on_prompt):
        from playwright.async_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout

        step = "info"
        try:
            if not self.cookies or self.webvpn_refresh:
                if self.webvpn_refresh and context is not None:
                    for domain in (
                        "webvpn.tsinghua.edu.cn", ".webvpn.tsinghua.edu.cn",
                        "oauth.tsinghua.edu.cn", ".oauth.tsinghua.edu.cn",
                    ):
                        await context.clear_cookies(domain=domain)
                seed_cookies = list(self.cookies) if self.webvpn_refresh else []
                async with interactive_login(context, seed_cookies, INFO, "info", on_prompt, bound=self.bound) as login:
                    self.remember_sso(await login.context.cookies())
                self.webvpn_refresh = False
                if not self.cookies:
                    raise LoginRequired("未能取得清华统一登录会话，请重试。")
            if service == "info":
                return
            step = service
            async with login_window(None, self.cookies, background=True) as background:
                headers, account, cookies, agent = await authorize_service(
                    background, step, context, on_prompt, bound=self.bound, rejected=self.rejected.get(step))
                self.remember_sso(cookies)
                return headers, account, cookies, agent
        except PlaywrightTimeout as error:
            raise LoginRequired(f"{LABELS[step]}登录未完成，请检查认证页后重试。") from error
        except PlaywrightError as error:
            raise LoginRequired("认证页已关闭或学校网站连接中断，请重试。") from error

    async def read(self, service, start, end, context, on_prompt):
        # 入口只完成统一认证，业务系统的授权和重试归各自栏目处理。
        await self.authorize(service, context, on_prompt)
        if service == "info":
            return None
        try:
            return await campus_api.query(service, self.clients[service], self.account, start, end)
        except LoginRequired as error:
            expired = self.clients.pop(service)
            if service == "books":
                self.account = None
            if error.webvpn:
                if self.login is not None:
                    self.login.invalidate_webvpn()
                else:
                    self.cookies = [c for c in self.cookies
                                    if c["domain"].lstrip(".").lower() not in {"webvpn.tsinghua.edu.cn", "oauth.tsinghua.edu.cn"}]
                    self.webvpn_refresh = True
            if self.login is not None:
                self.login.invalidate(service, expired.headers)
            else:
                digest = _token_digest(service, expired.headers)
                if digest is not None:
                    self.rejected[service] = digest
            await expired.aclose()
            raise

    async def close(self, *, forget=False):
        first_error = None
        try:
            if self.login is not None:
                await self.login.close(forget=forget)
        except Exception as error:
            first_error = error
        finally:
            self.cookies.clear()
            self.account = None
            self.bound = False
            self.webvpn_refresh = False
            self.rejected.clear()
            while self.clients:
                _, client = self.clients.popitem()
                try:
                    await client.aclose()
                except Exception as error:
                    if first_error is None:
                        first_error = error
        if first_error is not None:
            raise first_error
