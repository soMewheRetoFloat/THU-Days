import campus_api
from campus_http import LoginRequired, service_client
from embedded_auth import EmbeddedLogin
from school_auth import INFO, LABELS, authorize_service, interactive_login, login_window


class CampusSession:
    def __init__(self, native=None):
        self.clients = {}
        self.cookies = []
        self.account = None
        # 即使最后一个业务会话过期，窗口仍可能保留该账号的报告。
        self.bound = False
        self.login = EmbeddedLogin(native) if native is not None else None

    def remember_sso(self, cookies):
        # 同一个应用窗口中可复用学校签发的统一认证会话，各项业务会话单独保管。
        self.cookies = [c for c in cookies if c["domain"].lstrip(".") in
                        {"id.tsinghua.edu.cn", "idp.tsinghua.edu.cn", "tsinghua.edu.cn"}]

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
            if service == "books":
                self.account = account
            self.bound = True

    async def authorize_browser(self, service, context, on_prompt):
        from playwright.async_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout

        step = "info"
        try:
            if not self.cookies:
                async with interactive_login(context, [], INFO, "info", on_prompt, bound=self.bound) as login:
                    self.remember_sso(await login.context.cookies())
                if not self.cookies:
                    raise LoginRequired("未能取得清华统一登录会话，请重试。")
            if service == "info":
                return
            step = service
            async with login_window(None, self.cookies, background=True) as background:
                headers, account, cookies, agent = await authorize_service(
                    background, step, context, on_prompt, bound=self.bound)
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
        except LoginRequired:
            expired = self.clients.pop(service)
            if service == "books":
                self.account = None
            if self.login is not None:
                self.login.invalidate(service, expired.headers)
            await expired.aclose()
            raise

    async def close(self, *, forget=False):
        if self.login is not None:
            await self.login.close(forget=forget)
        self.cookies.clear()
        self.account = None
        self.bound = False
        while self.clients:
            _, client = self.clients.popitem()
            await client.aclose()
