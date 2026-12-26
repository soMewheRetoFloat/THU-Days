import asyncio
import concurrent.futures
import json
import sys
import threading
import webbrowser
from uuid import uuid4

if sys.platform == "win32":
    from webview.platforms.edgechromium import Action, WebView2
    from Microsoft.Web.WebView2.Core import CoreWebView2WebResourceContext, CoreWebView2WebResourceRequestSourceKinds
    from System import DateTimeOffset, Exception as DotNetError, InvalidOperationException

from campus_http import SEATS, LoginRequired, ServiceError, diagnostic_url, origin
from library_seats import BOOKINGS
from school_auth import AUTH, external_auth_url, seat_callback


def _cookies(items):
    # WebView2 的 Cookie 属性只能在创建控件的界面线程上读取。
    records = []
    for item in items:
        domain = str(item.Domain)
        host = domain.lstrip(".").lower()
        if host != "tsinghua.edu.cn" and not host.endswith(".tsinghua.edu.cn"):
            continue
        records.append({
            "name": str(item.Name), "value": str(item.Value), "domain": domain,
            "path": str(item.Path), "secure": bool(item.IsSecure), "httpOnly": bool(item.IsHttpOnly),
            "expires": -1 if item.IsSession else DateTimeOffset(item.Expires).ToUnixTimeSeconds(),
        })
    return records


class LoginView:
    def __init__(self, window, allowed, *, persistent=False, forgetting=False, open_external=webbrowser.open_new_tab):
        self.window = window
        self.form = window.native
        self.allowed = allowed
        self.open_external = open_external
        self.view = None
        self.persistent = persistent
        self.profile_name = "thudaysdev" if persistent else "thudays" + uuid4().hex
        self.profile = None
        self.closing = None
        self.forgetting = forgetting
        self.close_after_clear = False
        self.closed = threading.Event()
        self.error = None
        self.navigation = None
        self.seat_navigation = None
        self.upgraded = False
        self.ready = False
        self.finished = False
        self.presented = False
        self.presented_origin = None

    def _closed(self):
        return self.closed.is_set() or self.window.events.closed.is_set()

    async def _ui(self, operation, convert=None, *, closing=False):
        # BeginInvoke 不阻塞服务线程。异步操作通过 WinForms 的同步上下文返回界面线程。
        result = concurrent.futures.Future()

        def finish(awaiter):
            try:
                value = awaiter.GetResult()
                result.set_result(None if self._closed() else convert(value))
            except Exception as error:
                result.set_exception(error)

        def run():
            if not result.set_running_or_notify_cancel():
                return
            try:
                value = None if self._closed() else operation()
                if convert is None or value is None:
                    result.set_result(value)
                else:
                    awaiter = value.GetAwaiter()
                    awaiter.OnCompleted(Action(lambda: finish(awaiter)))
            except Exception as error:
                result.set_exception(error)

        if not self._closed():
            try:
                self.form.BeginInvoke(Action(run))
            except InvalidOperationException as error:
                if not closing:
                    raise ServiceError("应用窗口已关闭，无法继续认证。") from error
                return
            waiter = asyncio.wrap_future(result)
            try:
                # 窗口关闭时，已排队的委托可能没有机会执行。
                while not waiter.done() and not self._closed():
                    await asyncio.wait([waiter], timeout=0.1)
                if waiter.done():
                    return waiter.result()
            except DotNetError as error:
                raise ServiceError("Windows 认证控件操作失败，请重新登录。") from error
            finally:
                waiter.cancel()
        if not closing:
            raise ServiceError("应用窗口已关闭，无法继续认证。")

    def _layout(self, *_):
        host = self.form.webview
        top = round(56 * self.form._scale * host.ZoomFactor)
        self.view.SetBounds(host.Left, host.Top + top, host.Width, max(0, host.Height - top))

    def _create(self):
        # 学校统一登录需要普通浏览会话。认证控件与主窗口使用不同的 WebView2 配置。
        host = self.form.webview
        environment = host.CoreWebView2.Environment
        options = environment.CreateCoreWebView2ControllerOptions()
        options.ProfileName = self.profile_name
        options.IsInPrivateModeEnabled = False
        self.view = WebView2()
        self.view.Visible = False
        self.view.TabStop = False
        self.form.Controls.Add(self.view)
        host.SizeChanged += self._layout
        host.LocationChanged += self._layout
        host.ZoomFactorChanged += self._layout
        self.form.FormClosing += self._form_closing
        self._layout()
        # 隐藏状态下也需要提前创建窗口句柄，才能初始化 WebView2。
        _ = self.view.Handle
        return self.view.EnsureCoreWebView2Async(environment, options)

    def _configure(self, _):
        core = self.view.CoreWebView2
        profile = core.Profile
        if str(profile.ProfileName) != self.profile_name or profile.IsInPrivateModeEnabled:
            raise ServiceError("未能为学校认证创建独立会话。")
        self.profile = profile
        settings = core.Settings
        settings.IsWebMessageEnabled = False
        settings.AreHostObjectsAllowed = False
        settings.AreDevToolsEnabled = False
        settings.AreDefaultContextMenusEnabled = False
        settings.AreBrowserAcceleratorKeysEnabled = False
        settings.IsPasswordAutosaveEnabled = False
        settings.IsGeneralAutofillEnabled = False
        self.view.AllowExternalDrop = False
        core.NewWindowRequested += self._new_window
        core.DownloadStarting += self._cancel
        core.LaunchingExternalUriScheme += self._cancel
        core.WebResourceRequested += self._block_http
        core.AddWebResourceRequestedFilter(
            "http://*", CoreWebView2WebResourceContext.All, CoreWebView2WebResourceRequestSourceKinds.All)
        core.NavigationStarting += self._starting
        core.DOMContentLoaded += self._loaded
        core.NavigationCompleted += self._completed
        core.ProcessFailed += self._failed

    async def start(self):
        try:
            await self._ui(self._create, self._configure)
        except BaseException:
            await self.close()
            raise

    def _new_window(self, _, args):
        args.Handled = True
        if self.presented and args.IsUserInitiated:
            target = external_auth_url(str(args.Uri), new_window=True)
            if target:
                self.open_external(target)

    @staticmethod
    def _cancel(_, args):
        args.Cancel = True

    @staticmethod
    def _block_http(core, args):
        # 导航事件处理期间 WebView2 可能提前请求资源。所有 HTTP 请求仅返回本地拒绝响应。
        args.Response = core.Environment.CreateWebResourceResponse(None, 403, "Forbidden", "Content-Length: 0")

    def _upgrade(self, target):
        self.upgraded = True
        # 取消导航的完成事件仍会带原来的编号。占用一个独立标记，避免误判及重复导航。
        pending = object()
        self.navigation = pending

        def resume():
            if self._closed() or self.closing is not None or self.navigation is not pending or self.error:
                return
            try:
                self.view.CoreWebView2.Navigate(target)
            except DotNetError:
                self.error = ServiceError("无法通过 HTTPS 打开图书馆座位认证页。")

        # 等当前导航事件处理完毕再进入 HTTPS 页面。
        try:
            self.form.BeginInvoke(Action(resume))
        except InvalidOperationException:
            self.error = ServiceError("应用窗口已关闭，无法继续认证。")

    def _starting(self, _, args):
        url = str(args.Uri)
        if self.presented:
            contact = url.lower().startswith(("mailto:", "tel:"))
            user_link = bool(args.IsUserInitiated and not args.IsRedirected and not self.allowed(url))
            external = None if contact else external_auth_url(url, user_link=user_link)
            if contact or external:
                args.Cancel = True
                if args.NavigationId == self.navigation:
                    # 重定向阶段取消时，原登录页文档尚未卸载，恢复既有就绪状态并忽略此次取消的完成事件。
                    self.navigation = None
                    self.ready = True
                    self.finished = True
                if external:
                    self.open_external(external)
                return
        # 在新页面开始显示之前隐藏认证控件，包括校方自动发起的重定向。
        self._hide_if_changed(url)
        self.ready = False
        self.finished = False
        self.navigation = args.NavigationId
        permitted = self.allowed(url)
        print(f"[dev] Windows nav action {'ALLOW' if permitted else 'BLOCK'}: {diagnostic_url(url)}",
              file=sys.stderr, flush=True)
        if not permitted:
            args.Cancel = True
            self._hide()
            target = seat_callback(url)
            if target and not self.upgraded and self.allowed(target):
                self._upgrade(target)
                return
            self.error = LoginRequired(
                f"学校登录页跳转到了未授权的地址（{diagnostic_url(url)}），已停止登录。")

    def _loaded(self, _, args):
        if args.NavigationId == self.navigation:
            self.ready = True

    def _completed(self, _, args):
        if args.NavigationId != self.navigation or self.error:
            return
        if not args.IsSuccess:
            self._hide()
            self.error = ServiceError(f"无法连接学校认证页，网络错误 {args.WebErrorStatus}。")
        self.ready = args.IsSuccess
        self.finished = args.IsSuccess

    def _failed(self, *_):
        self._hide()
        self.error = ServiceError("学校认证页已关闭，请重新登录。")

    def _ready(self):
        if self.error:
            raise self.error
        return self.ready

    async def navigate(self, url):
        def load():
            self._hide_if_changed(url)
            if not self.allowed(url):
                raise LoginRequired("学校登录地址无效。")
            self.error = None
            self.upgraded = False
            self.ready = False
            self.finished = False
            self.navigation = None
            self.view.CoreWebView2.Navigate(url)

        await self._ui(load)
        try:
            async with asyncio.timeout(45):
                while not await self._ui(self._ready):
                    await asyncio.sleep(0.05)
        except TimeoutError as error:
            raise ServiceError("学校认证页加载超时，请检查校园网。") from error

    async def evaluate(self, script):
        navigation = None

        def execute():
            nonlocal navigation
            if not self._ready():
                return None
            core = self.view.CoreWebView2
            source = str(core.Source)
            if not self.allowed(source):
                raise LoginRequired("学校认证地址已变化。")
            # 座位回调后的页面要等 NavigationCompleted 确认成功，再检查登录状态。
            site = origin(source)
            if site in (*AUTH, SEATS) and not self.finished:
                return None
            navigation = self.navigation
            self.seat_navigation = navigation if site == SEATS else None
            # 区分脚本执行失败、文档切换和表达式本身返回 null。
            return core.ExecuteScriptAsync(
                "document.readyState === 'loading' || location.href !== " + json.dumps(source)
                + " ? [] : [(" + script + ")]")

        def decode(text):
            if not self._ready() or navigation != self.navigation:
                return None
            data = json.loads(text)
            if not isinstance(data, list):
                raise ServiceError("无法检查学校认证状态。")
            return data[0] if data else None

        return await self._ui(execute, decode)

    def _hide_if_changed(self, url):
        if self.presented and origin(url) != self.presented_origin:
            self._hide()

    def _hide(self):
        if self.presented:
            self.view.Visible = False
            self.view.TabStop = False
            self.view.Enabled = False
            self.presented = False
            self.presented_origin = None
            self.form.webview.Focus()

    async def visible(self, host):
        def display():
            expected = "https://" + host
            if (expected not in AUTH or self.error or not self.finished
                    or origin(str(self.view.CoreWebView2.Source)) != expected):
                self._hide()
                return
            self._layout()
            self.view.TabStop = True
            self.view.Enabled = True
            self.view.BringToFront()
            self.view.Visible = True
            self.presented_origin = expected
            self.presented = True
            self.view.Focus()

        await self._ui(display)

    async def cookies(self):
        # 从检查页面到异步读取完成之间，座位系统仍可能发起下一次跳转。
        def check_seat():
            if self.seat_navigation is not None and (
                    not self._ready() or not self.finished or self.navigation != self.seat_navigation
                    or origin(str(self.view.CoreWebView2.Source)) != SEATS):
                raise LoginRequired("座位系统在确认登录时发生跳转，请重试自习查询。")

        def read():
            check_seat()
            url = BOOKINGS if self.seat_navigation is not None else None
            return self.view.CoreWebView2.CookieManager.GetCookiesAsync(url)

        def collect(items):
            check_seat()
            records = _cookies(items)
            if self.seat_navigation is not None and not any(entry["value"] for entry in records):
                raise LoginRequired("座位系统未返回可用于查询预约的登录信息，请重试。")
            return records

        return await self._ui(read, collect)

    async def clear_cookies(self, hosts):
        targets = {host.lstrip(".").lower() for host in hosts}

        def read():
            return self.view.CoreWebView2.CookieManager.GetCookiesAsync(None)

        def remove(items):
            manager = self.view.CoreWebView2.CookieManager
            for item in items:
                if str(item.Domain).lstrip(".").lower() in targets:
                    manager.DeleteCookie(item)

        await self._ui(read, remove)

    def _form_closing(self, _, args):
        if args.Cancel:
            return
        if self.persistent and self.forgetting:
            # 清理回调需要界面线程。保留消息循环，释放控件后再关闭主窗口。
            args.Cancel = True
            self.close_after_clear = True
            return
        self._dispose()

    def _dispose(self):
        if self.view is not None:
            self.presented = False
            self.presented_origin = None
            host = self.form.webview
            host.SizeChanged -= self._layout
            host.LocationChanged -= self._layout
            host.ZoomFactorChanged -= self._layout
            self.form.FormClosing -= self._form_closing
            try:
                # 仅删除正式版的临时配置。开发版切换账号后可在同一进程复用已清空的配置。
                if self.profile is not None and not self.persistent:
                    self.profile.Delete()
            finally:
                self.form.Controls.Remove(self.view)
                self.view.Dispose()
                self.view = None
                self.profile = None
        self.closed.set()
        if self.close_after_clear:
            self.form.BeginInvoke(Action(self.form.Close))

    async def _release(self):
        def clear():
            if self.profile is not None:
                self._hide()
                self.view.CoreWebView2.Stop()
                return self.profile.ClearBrowsingDataAsync()

        try:
            if not self.persistent or self.forgetting:
                cleared = await self._ui(clear, lambda _: True, closing=True)
                if self.persistent and not cleared:
                    raise ServiceError("未能清除开发版的学校登录状态。")
        finally:
            await self._ui(self._dispose, closing=True)

    async def close(self, *, forget=False):
        if self.closing is None:
            self.forgetting = forget or self.forgetting
            self.closing = asyncio.create_task(self._release())
        elif self.persistent and forget and not self.forgetting:
            raise ServiceError("认证控件已关闭，无法清除开发版的学校登录状态。")
        await asyncio.shield(self.closing)
