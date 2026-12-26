import asyncio
import concurrent.futures
import json
from pathlib import Path
import sys
from uuid import UUID, uuid4

import AppKit
import Foundation
import objc
import WebKit
from PyObjCTools import AppHelper

from campus_http import LoginRequired, ServiceError, diagnostic_url, origin
from school_auth import AUTH, external_auth_url, seat_callback


def open_external_browser(url):
    target = Foundation.NSURL.URLWithString_(url)
    if target is not None:
        AppKit.NSWorkspace.sharedWorkspace().openURL_(target)


class SchoolNavigationDelegate(Foundation.NSObject):
    def webView_decidePolicyForNavigationAction_decisionHandler_(self, view, action, decide):
        target = action.targetFrame()
        request = action.request()
        url = str(request.URL().absoluteString())
        visible_get = self.owner.presented and request.HTTPMethod() == "GET"
        if target is None:
            decide(WebKit.WKNavigationActionPolicyCancel)
            if visible_get and external_auth_url(url, new_window=True):
                self.owner.open_external(url)
            return
        if action.shouldPerformDownload():
            decide(WebKit.WKNavigationActionPolicyCancel)
            return
        if not target.isMainFrame():
            if url.lower().startswith("http://"):
                decide(WebKit.WKNavigationActionPolicyCancel)
                return
            decide(WebKit.WKNavigationActionPolicyAllow)
            return
        permitted = self.owner.allowed(url)
        if visible_get:
            is_link = action.navigationType() == WebKit.WKNavigationTypeLinkActivated
            if is_link and url.lower().startswith(("mailto:", "tel:")):
                self.owner.external_cancelled = True
                decide(WebKit.WKNavigationActionPolicyCancel)
                return
            if external_auth_url(url, user_link=is_link and not permitted):
                self.owner.external_cancelled = True
                decide(WebKit.WKNavigationActionPolicyCancel)
                self.owner.open_external(url)
                return
        print(f"[dev] macOS nav action {'ALLOW' if permitted else 'BLOCK'}: {diagnostic_url(url)}",
              file=sys.stderr, flush=True)
        if not permitted:
            secure = seat_callback(url)
            if secure and request.HTTPMethod() == "GET" and not self.owner.upgraded:
                self.owner.upgraded = True
                decide(WebKit.WKNavigationActionPolicyCancel)
                request = Foundation.NSURLRequest.requestWithURL_(Foundation.NSURL.URLWithString_(secure))
                view.loadRequest_(request)
                return
            self.owner.error = LoginRequired(
                f"学校登录页跳转到了未授权的地址（{diagnostic_url(url)}），已停止登录。")
            decide(WebKit.WKNavigationActionPolicyCancel)
            return
        self.owner.external_cancelled = False
        decide(WebKit.WKNavigationActionPolicyAllow)

    def webView_decidePolicyForNavigationResponse_decisionHandler_(self, view, response, decide):
        if response.isForMainFrame():
            url = str(response.response().URL().absoluteString())
            if not self.owner.allowed(url):
                print(f"[dev] macOS nav response BLOCK: {diagnostic_url(url)}", file=sys.stderr, flush=True)
                self.owner.error = LoginRequired(
                    f"学校登录页跳转到了未授权的地址（{diagnostic_url(url)}），已停止登录。")
                decide(WebKit.WKNavigationResponsePolicyCancel)
                return
            if self.owner.presented and origin(url) != self.owner.presented_origin:
                # 在 WebKit 绘制新页面之前隐藏登录控件。
                self.owner.dismiss()
        if response.isForMainFrame() and not response.canShowMIMEType():
            self.owner.error = ServiceError("学校登录页没有返回可显示的网页。")
            decide(WebKit.WKNavigationResponsePolicyCancel)
            return
        decide(WebKit.WKNavigationResponsePolicyAllow)

    def webView_didFailProvisionalNavigation_withError_(self, view, navigation, error):
        # 同一页发出下一次导航时，WebKit 会取消前一次请求；重定向进入外链并主动取消时会返回 WebKitError 102。
        if error.code() == Foundation.NSURLErrorCancelled:
            return
        if self.owner.external_cancelled and str(error.domain()) == "WebKitErrorDomain" and error.code() == 102:
            self.owner.external_cancelled = False
            return
        if self.owner.error is None:
            self.owner.error = ServiceError(f"无法连接学校认证页，网络错误 {error.code()}。")

    def webView_didFailNavigation_withError_(self, view, navigation, error):
        self.webView_didFailProvisionalNavigation_withError_(view, navigation, error)

    def webViewWebContentProcessDidTerminate_(self, view):
        self.owner.error = ServiceError("学校认证页已关闭，请重新登录。")


async def on_main(operation):
    # AppKit 和 WebKit 只在主线程访问。取消查询时，异步回调仍可能到达。
    future = concurrent.futures.Future()

    def complete(value=None, error=None):
        if future.done():
            return
        if error is not None:
            future.set_exception(error)
        else:
            future.set_result(value)

    def run():
        if not future.set_running_or_notify_cancel():
            return
        try:
            operation(complete)
        except Exception as error:
            complete(error=error)

    AppHelper.callAfter(run)
    return await asyncio.wrap_future(future)


def cookie_record(cookie):
    expires = cookie.expiresDate()
    return {
        "name": str(cookie.name()), "value": str(cookie.value()), "domain": str(cookie.domain()),
        "path": str(cookie.path()), "secure": bool(cookie.isSecure()), "httpOnly": bool(cookie.isHTTPOnly()),
        "expires": expires.timeIntervalSince1970() if expires is not None else -1,
    }


def development_identifier():
    # 项目内只记录 WebKit 数据目录的标识。网站数据由 WebKit 自行管理。
    path = Path(__file__).resolve().parent / ".thu-days" / "dev" / "webkit-id"
    if not path.exists():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with path.open("x", encoding="ascii") as output:
            output.write(str(uuid4()))
    identifier = UUID(path.read_text(encoding="ascii"))
    return Foundation.NSUUID.alloc().initWithUUIDString_(str(identifier))


class LoginView:
    def __init__(self, window, allowed, *, persistent=False, forgetting=False, open_external=open_external_browser):
        self.window = window
        self.allowed = allowed
        self.open_external = open_external
        self.persistent = persistent
        self.forgetting = forgetting
        self.error = None
        self.view = None
        self.delegate = None
        self.identifier = None
        self.closing = None
        self.presented_origin = ""
        self.upgraded = False
        self.external_cancelled = False

    @property
    def presented(self):
        return bool(self.presented_origin)

    def dismiss(self):
        self.view.setHidden_(True)
        self.presented_origin = ""
        self.window.native.makeFirstResponder_(self.window.native.contentView())

    async def start(self):
        def create(done):
            host = self.window.native.contentView()
            size = host.bounds().size
            rect = AppKit.NSMakeRect(0, 56 if host.isFlipped() else 0, size.width, size.height - 56)
            # 统一登录需要普通浏览模式。只有开发版复用独立的网站数据目录。
            if not hasattr(WebKit.WKWebsiteDataStore, "dataStoreForIdentifier_"):
                raise ServiceError("应用内统一登录需要 macOS 14 或更高版本。")
            config = WebKit.WKWebViewConfiguration.alloc().init()
            self.identifier = development_identifier() if self.persistent else Foundation.NSUUID.UUID()
            config.setWebsiteDataStore_(WebKit.WKWebsiteDataStore.dataStoreForIdentifier_(self.identifier))
            config.preferences().setJavaScriptCanOpenWindowsAutomatically_(False)
            self.view = WebKit.WKWebView.alloc().initWithFrame_configuration_(rect, config)
            self.delegate = SchoolNavigationDelegate.alloc().init()
            self.delegate.owner = self
            self.view.setNavigationDelegate_(self.delegate)
            self.view.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)
            self.view.setHidden_(True)
            host.addSubview_positioned_relativeTo_(self.view, AppKit.NSWindowAbove, None)
            done()

        try:
            await on_main(create)
        except BaseException:
            await self.close()
            raise

    async def navigate(self, url):
        def load(done):
            if self.presented and origin(url) != self.presented_origin:
                self.dismiss()
            if not self.allowed(url):
                raise LoginRequired("学校登录地址无效。")
            self.upgraded = False
            self.external_cancelled = False
            self.error = None
            request = Foundation.NSURLRequest.requestWithURL_(Foundation.NSURL.URLWithString_(url))
            self.view.loadRequest_(request)
            done()

        await on_main(load)

    async def visible(self, host):
        def display(done):
            current = self.view.URL()
            expected = "https://" + host
            if (expected in AUTH and current is not None and not self.view.isLoading()
                    and origin(current.absoluteString()) == expected):
                self.presented_origin = expected
                self.view.setHidden_(False)
                self.window.native.makeFirstResponder_(self.view)
            else:
                self.dismiss()
            done()

        await on_main(display)

    async def evaluate(self, script):
        def evaluate_on_main(done):
            if self.error:
                raise self.error
            if self.view.isLoading() or self.view.URL() is None:
                done()
                return
            current = self.view.URL()
            if not self.allowed(str(current.absoluteString())):
                raise LoginRequired("学校认证地址已变化。")

            def complete(result, error):
                if self.view is None or self.view.isLoading() or self.view.URL() != current:
                    done()
                elif error is not None:
                    done(error=ServiceError(f"无法检查学校认证状态，WebKit 错误 {error.code()}。"))
                else:
                    done(str(result) if result is not None else None)

            self.view.evaluateJavaScript_completionHandler_("JSON.stringify((" + script + "))", complete)

        text = await on_main(evaluate_on_main)
        return json.loads(text) if text is not None else None

    async def cookies(self):
        def read(done):
            def collect(items):
                try:
                    result = [cookie_record(cookie) for cookie in items
                              if str(cookie.domain()).lstrip(".").endswith(".tsinghua.edu.cn")
                              or str(cookie.domain()).lstrip(".") == "tsinghua.edu.cn"]
                except Exception as error:
                    done(error=error)
                    return
                done(result)

            store = self.view.configuration().websiteDataStore().httpCookieStore()
            store.getAllCookies_(collect)

        return await on_main(read)

    async def clear_cookies(self, hosts):
        targets = {host.lstrip(".").lower() for host in hosts}

        def clear(done):
            store = self.view.configuration().websiteDataStore().httpCookieStore()

            def collect(items):
                try:
                    matched = [cookie for cookie in items
                               if str(cookie.domain()).lstrip(".").lower() in targets]
                    if not matched:
                        done()
                        return
                    remaining = len(matched)

                    def deleted():
                        nonlocal remaining
                        remaining -= 1
                        if remaining == 0:
                            done()

                    for cookie in matched:
                        store.deleteCookie_completionHandler_(cookie, deleted)
                except Exception as error:
                    done(error=error)

            store.getAllCookies_(collect)

        await on_main(clear)

    async def _release(self, forget):
        clear = forget or not self.persistent

        def dispose(done):
            previous = None
            if self.view is not None:
                previous = objc.WeakRef(self.view)
                self.view.setNavigationDelegate_(None)
                self.view.stopLoading()
                self.dismiss()
                self.view.removeFromSuperview()
                if self.delegate is not None:
                    self.delegate.owner = None
                self.delegate = None
                self.view = None
            if self.identifier is None or not clear:
                done((previous, None))
                return
            store = WebKit.WKWebsiteDataStore.dataStoreForIdentifier_(self.identifier)
            previous_store = objc.WeakRef(store)
            store.removeDataOfTypes_modifiedSince_completionHandler_(
                WebKit.WKWebsiteDataStore.allWebsiteDataTypes(), Foundation.NSDate.distantPast(),
                lambda: done((previous, previous_store)))

        def remove(done):
            def complete(error):
                if error is not None:
                    done(error=ServiceError(f"无法删除本次登录配置，WebKit 错误 {error.code()}。"))
                    return
                self.identifier = None
                done()

            WebKit.WKWebsiteDataStore.removeDataStoreForIdentifier_completionHandler_(self.identifier, complete)

        references = await on_main(dispose)
        # 配置清理完成时，控件和数据目录仍可能被 WebKit 的异步操作引用。
        if clear:
            try:
                async with asyncio.timeout(5):
                    while await on_main(lambda done: done(any(ref and ref() is not None for ref in references))):
                        await asyncio.sleep(0.05)
            except TimeoutError as error:
                raise ServiceError("WebKit 未能及时释放本次登录控件。") from error
        if clear and self.identifier is not None:
            await on_main(remove)

    async def close(self, *, forget=False):
        if self.closing is None:
            self.forgetting = forget or self.forgetting
            self.closing = asyncio.create_task(self._release(self.forgetting))
        elif self.persistent and forget and not self.forgetting:
            raise ServiceError("认证控件已关闭，无法清除开发版的学校登录状态。")
        await asyncio.shield(self.closing)
