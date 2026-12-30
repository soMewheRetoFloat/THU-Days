import asyncio
from datetime import date
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock

import httpx
import uvicorn
from bs4 import BeautifulSoup

from app import CardQueryRejected, analyze_records, app, check_card_page, dining_report, dorm_report
from campus_api import query
from campus_calendar import course_report
from campus_http import (
    CARD, OAUTH, ORIGINS, REGISTRAR_HOST, SEATS, WEBVPN,
    LoginRequired, ServiceError, is_oauth_auth_url, is_webvpn_login_url, is_webvpn_portal_url,
    lbredirect_host, needs_webvpn, origin, resolve_lbredirect_prefix, service_client, service_cookies, webvpn_prefix,
)
from campus_session import CampusSession
from desktop import DesktopTab
from embedded_auth import ENTRIES, EmbeddedLogin, NavigationPolicy, allowed
from library_seats import BOOKINGS, PAGE_SIZE, _booking_target
from linux_env import (
    format_unsupported_message, host_subprocess_env, probe_linux_environment,
    sanitize_frozen_gtk_env, select_webkit_versions,
)
from native_window import NativeServer, _enable_check_watchdog, check_window, wait_loaded
from school_auth import (
    ACCOUNT_FORM, AUTH, INFO, INFO_HOST, INTERACTION, SELECT_LOGIN,
    _clear_rejected_token, _route_auth_links, external_auth_url, login_state, seat_callback,
)


class AuthLinkTests(unittest.TestCase):
    def test_external_auth_url(self):
        for site in AUTH:
            for path in ("/f/recovery/password/reset", "/f/activation/start", "/ui/activation/start",
                         "/f/register/start", "/F/HELP/index", "/res/pdf/SMRZ_guide_cn.pdf", "/guide.PDF?v=1"):
                self.assertEqual(external_auth_url(site + path), site + path)
            for path in ("/do/off/ui/auth/login/check", "/f/common/public/locale/change", "/idp/sso",
                         "/cas/login", "/f/login?next=/res/a.pdf", "/f/recovery-other/", "/do/off/ui/auth/webauthn"):
                self.assertIsNone(external_auth_url(site + path, user_link=True), path)
        for url in ("https://tsinghua.edu.cn/", "https://www.tsinghua.edu.cn/help", WEBVPN + "/",
                    OAUTH + "/thu-oauth/auth", INFO):
            self.assertIsNone(external_auth_url(url))
            self.assertEqual(external_auth_url(url, new_window=True), url)
            self.assertEqual(external_auth_url(url, user_link=True), url)
        for url in ("", "/f/help/", "https:///res/a", "http://id.tsinghua.edu.cn/res/a",
                    "https://@id.tsinghua.edu.cn/", "https://user:pwd@tsinghua.edu.cn/",
                    "https://nottsinghua.edu.cn/", "https://id.tsinghua.edu.cn.example.org/",
                    "https://example.org\\.tsinghua.edu.cn/", "https://[invalid/", AUTH[0] + ":bad/",
                    AUTH[0] + ":8443/do/off/ui/auth/login/check", "https://tsinghua.edu.cn:8443/",
                    "mailto:its@tsinghua.edu.cn", "tel:01062784859",
                    *(AUTH[0] + "/res/" + part for part in ("../a", "..;v=1/a", "%2e%2E/a", "%252e%252e/a",
                                                          "a\\b", "a%5cb", "a b", "a\nb", "a\x7fb"))):
            self.assertIsNone(external_auth_url(url, new_window=True, user_link=True), url)

    @unittest.skipUnless(sys.platform == "darwin", "需要 macOS WebKit")
    def test_macos_navigation_delegate(self):
        import Foundation
        import WebKit
        from embedded_macos import LoginView, SchoolNavigationDelegate

        opened = []
        policy = NavigationPolicy()
        policy.configure("info", webvpn=True)
        owner = LoginView(None, policy, open_external=opened.append)
        delegate = SchoolNavigationDelegate.alloc().init()
        delegate.owner = owner

        def navigate(url, *, popup=False, link=True, method="GET"):
            request = Foundation.NSMutableURLRequest.requestWithURL_(Foundation.NSURL.URLWithString_(url))
            request.setHTTPMethod_(method)
            frame = None if popup else SimpleNamespace(isMainFrame=lambda: True)
            action = SimpleNamespace(request=lambda: request, targetFrame=lambda: frame,
                                     shouldPerformDownload=lambda: False,
                                     navigationType=lambda: (WebKit.WKNavigationTypeLinkActivated if link
                                                             else WebKit.WKNavigationTypeOther))
            decisions = []
            delegate.webView_decidePolicyForNavigationAction_decisionHandler_(None, action, decisions.append)
            self.assertEqual(len(decisions), 1)
            return decisions[0]

        cancel = WebKit.WKNavigationActionPolicyCancel
        allow = WebKit.WKNavigationActionPolicyAllow
        reset = AUTH[0] + "/f/recovery/password/reset"
        guide = AUTH[0] + "/res/pdf/SMRZ_guide_cn.pdf"
        popup = AUTH[0] + "/res/pdf/webauthn-guide-cn.pdf"
        help_page = "https://its.tsinghua.edu.cn/help"
        self.assertEqual(navigate(reset), allow)
        self.assertEqual(navigate(popup, popup=True), cancel)
        self.assertEqual(opened, [])
        owner.presented_origin = AUTH[0]
        for url in (reset, guide, help_page, "mailto:its@tsinghua.edu.cn", "tel:01062784859"):
            self.assertEqual(navigate(url), cancel)
        self.assertEqual(navigate(popup, popup=True), cancel)
        self.assertEqual(navigate(popup, popup=True, method="POST"), cancel)
        self.assertEqual(navigate(reset, method="POST"), allow)
        self.assertEqual(navigate(AUTH[0] + "/do/off/ui/auth/login/check", link=False, method="POST"), allow)
        self.assertEqual(navigate(WEBVPN + "/"), allow)
        self.assertEqual(navigate(OAUTH + "/thu-oauth/auth", link=False), allow)
        self.assertEqual(opened, [reset, guide, help_page, popup])
        self.assertIsNone(owner.error)
        self.assertEqual(owner.presented_origin, AUTH[0])
        # 302 重定向命中外链取消后，WebKit 会回调 WebKitErrorDomain 102，不得误报中断登录。
        self.assertEqual(navigate(AUTH[0] + "/do/off/ui/auth/login/redirect", link=False), allow)
        self.assertEqual(navigate(reset, link=False), cancel)
        interrupted = Foundation.NSError.errorWithDomain_code_userInfo_("WebKitErrorDomain", 102, None)
        delegate.webView_didFailProvisionalNavigation_withError_(None, None, interrupted)
        self.assertIsNone(owner.error)
        self.assertFalse(owner.external_cancelled)
        self.assertEqual(opened, [reset, guide, help_page, popup, reset])
        # 正常导航遇到非外链取消的 102 或网络错误，仍必须记录错误。
        delegate.webView_didFailProvisionalNavigation_withError_(None, None, interrupted)
        self.assertIsInstance(owner.error, ServiceError)
        owner.error = None
        self.assertEqual(navigate(help_page, link=False), cancel)
        self.assertIsInstance(owner.error, LoginRequired)
        self.assertEqual(len(opened), 5)

    def test_windows_navigation_events(self):
        from embedded_windows import LoginView

        opened = []
        view = LoginView(SimpleNamespace(native=None), allowed, open_external=opened.append)
        view.ready = view.finished = view.presented = True
        view.presented_origin = AUTH[0]
        view.navigation = 7
        reset = AUTH[0] + "/f/recovery/password/reset"
        guide = AUTH[0] + "/res/pdf/webauthn-guide-cn.pdf"
        help_page = "https://its.tsinghua.edu.cn/help"
        for url in (reset, help_page, "mailto:its@tsinghua.edu.cn", "tel:01062784859"):
            args = SimpleNamespace(Uri=url, NavigationId=8, IsUserInitiated=True, IsRedirected=False,
                                   Cancel=False, IsSuccess=False)
            view._starting(None, args)
            self.assertTrue(args.Cancel, url)
            view._completed(None, args)
        for initiated in (True, False):
            popup = SimpleNamespace(Uri=guide, IsUserInitiated=initiated, Handled=False)
            view._new_window(None, popup)
            self.assertTrue(popup.Handled)
        self.assertEqual(opened, [reset, help_page, guide])
        self.assertTrue(view.presented and view.ready and view.finished)
        self.assertEqual(view.navigation, 7)
        self.assertIsNone(view.error)
        # 同域 302 重定向进入辅助链接并取消时，恢复就绪状态并忽略 OperationCanceled 完成事件。
        redirect_start = SimpleNamespace(Uri=AUTH[0] + "/f/login", NavigationId=8, IsUserInitiated=True,
                                         IsRedirected=False, Cancel=False)
        view._starting(None, redirect_start)
        self.assertFalse(redirect_start.Cancel)
        self.assertEqual(view.navigation, 8)
        self.assertFalse(view.ready or view.finished)
        redirect_hit = SimpleNamespace(Uri=reset, NavigationId=8, IsUserInitiated=True, IsRedirected=True,
                                       Cancel=False, IsSuccess=False, WebErrorStatus="OperationCanceled")
        view._starting(None, redirect_hit)
        self.assertTrue(redirect_hit.Cancel)
        view._completed(None, redirect_hit)
        self.assertTrue(view.presented and view.ready and view.finished)
        self.assertIsNone(view.navigation)
        self.assertIsNone(view.error)
        self.assertEqual(opened, [reset, help_page, guide, reset])
        # 未授权自动重定向或非用户发起跳转仍必须中断登录。
        for initiated, redirected in ((True, True), (False, False)):
            view.presented = view.ready = view.finished = True
            view.presented_origin = AUTH[0]
            view.error = None
            view.form = SimpleNamespace(webview=SimpleNamespace(Focus=lambda: None))
            view.view = SimpleNamespace(Visible=True, TabStop=True, Enabled=True)
            args = SimpleNamespace(Uri=help_page, NavigationId=10, IsUserInitiated=initiated,
                                   IsRedirected=redirected, Cancel=False)
            view._starting(None, args)
            self.assertTrue(args.Cancel)
            self.assertIsInstance(view.error, LoginRequired)
        view.presented = False
        view._new_window(None, SimpleNamespace(Uri=guide, IsUserInitiated=True, Handled=False))
        self.assertEqual(opened, [reset, help_page, guide, reset])

    def test_linux_navigation_events_and_cookies(self):
        from embedded_linux import HTTP_BLOCK_RULES, LoginView, _dedupe_cookies, cookie_record

        rules = json.loads(HTTP_BLOCK_RULES.decode("utf-8"))
        self.assertEqual(rules[0]["trigger"]["url-filter"], "^http://")
        self.assertEqual(rules[0]["action"]["type"], "block")
        self.assertEqual(rules[1]["action"]["type"], "ignore-previous-rules")
        self.assertEqual(rules[1]["trigger"]["load-context"], ["top-frame"])

        opened = []
        policy = NavigationPolicy()
        policy.configure("info", webvpn=True)
        view = LoginView(SimpleNamespace(native=None), policy, open_external=opened.append)
        reset = AUTH[0] + "/f/recovery/password/reset"
        guide = AUTH[0] + "/res/pdf/SMRZ_guide_cn.pdf"
        popup = AUTH[0] + "/res/pdf/webauthn-guide-cn.pdf"
        help_page = "https://its.tsinghua.edu.cn/help"

        self.assertEqual(view._handle_navigation(reset), "use")
        self.assertEqual(view._handle_new_window(popup, method="GET", user_gesture=True), "ignore")
        self.assertEqual(opened, [])

        view.presented_origin = AUTH[0]
        for url in (reset, guide, help_page, "mailto:its@tsinghua.edu.cn", "tel:01062784859"):
            self.assertEqual(view._handle_navigation(url, method="GET", is_link=True), "ignore")
        self.assertEqual(view._handle_new_window(popup, method="GET", user_gesture=True), "ignore")
        self.assertEqual(view._handle_new_window(popup, method="GET", user_gesture=False), "ignore")
        self.assertEqual(view._handle_new_window(popup, method="POST", user_gesture=True), "ignore")
        self.assertEqual(view._handle_navigation(reset, method="POST", is_link=True), "use")
        self.assertEqual(view._handle_navigation(AUTH[0] + "/do/off/ui/auth/login/check", method="POST"), "use")
        # 子帧加载 about:blank 不得误隐藏当前已显示的认证控件。
        self.assertEqual(view._handle_navigation("about:blank"), "use")
        self.assertEqual(view.presented_origin, AUTH[0])
        self.assertEqual(opened, [reset, guide, help_page, popup])
        self.assertIsNone(view.error)
        self.assertEqual(view.presented_origin, AUTH[0])

        # evaluate 异常仅输出整数错误码或固定提示，禁止透传底层错误文本。
        leaked = SimpleNamespace(code=42, __str__=lambda self: "SyntaxError: secret-token-value")
        err_with_code = LoginView._eval_error(leaked)
        self.assertIsInstance(err_with_code, ServiceError)
        self.assertIn("42", str(err_with_code))
        self.assertNotIn("secret-token-value", str(err_with_code))
        err_no_code = LoginView._eval_error(RuntimeError("raw-secret"))
        self.assertNotIn("raw-secret", str(err_no_code))

        # 302 重定向命中外链取消后，WebKit2GTK 的 102 政策中断不得误报错误。
        self.assertEqual(view._handle_navigation(AUTH[0] + "/do/off/ui/auth/login/redirect"), "use")
        self.assertEqual(view._handle_navigation(reset, is_redirect=True), "ignore")
        self.assertTrue(view._handle_load_failed(policy_interrupted=True, code=102))
        self.assertIsNone(view.error)
        self.assertFalse(view.external_cancelled)
        self.assertTrue(view._handle_load_failed(policy_interrupted=True, code=102))
        self.assertIsInstance(view.error, ServiceError)

        # 座位回调 HTTP 仅定向升级一次，升级触发的 102 政策中断正常忽略。
        view.error = None
        view.presented_origin = ""
        seat_http = "http://seat.lib.tsinghua.edu.cn/api/id_tsinghua_callback?ticket=abc"
        self.assertEqual(
            view._handle_navigation(seat_http),
            ("upgrade", "https://seat.lib.tsinghua.edu.cn/api/id_tsinghua_callback?ticket=abc"),
        )
        self.assertTrue(view._handle_load_failed(policy_interrupted=True, code=102))
        self.assertIsNone(view.error)
        self.assertEqual(view._handle_navigation(seat_http), "ignore")
        self.assertIsInstance(view.error, LoginRequired)

        # 响应拦截：未授权主文档、跨源隐藏、不支持 MIME 均按约定处理。
        view.error = None
        view.presented_origin = AUTH[0]
        self.assertEqual(view._handle_response(SEATS + "/home", is_main_frame=True, mime_supported=True), "use")
        self.assertEqual(view.presented_origin, "")
        self.assertEqual(view._handle_response(help_page, is_main_frame=True, mime_supported=True), "ignore")
        self.assertIsInstance(view.error, LoginRequired)
        view.error = None
        self.assertEqual(view._handle_response(AUTH[0] + "/doc", is_main_frame=True, mime_supported=False), "ignore")
        self.assertIsInstance(view.error, ServiceError)

        # Cookie 转换兼容 Soup 3.0 (to_unix) 与 Soup 2.4 (to_time_t) 并过滤非清华域名。
        soup3 = SimpleNamespace(
            get_name=lambda: "sid", get_value=lambda: "v1", get_domain=lambda: ".tsinghua.edu.cn",
            get_path=lambda: "/", get_secure=lambda: True, get_http_only=lambda: True,
            get_expires=lambda: SimpleNamespace(to_unix=lambda: 1800000000),
        )
        soup2 = SimpleNamespace(
            get_name=lambda: "tgc", get_value=lambda: "v2", get_domain=lambda: "id.tsinghua.edu.cn",
            get_path=lambda: "/do", get_secure=lambda: True, get_http_only=lambda: False,
            get_expires=lambda: SimpleNamespace(to_time_t=lambda: 1800000100),
        )
        session_cookie = SimpleNamespace(
            get_name=lambda: "sess", get_value=lambda: "v3", get_domain=lambda: "card.tsinghua.edu.cn",
            get_path=lambda: None, get_secure=lambda: False, get_http_only=lambda: False,
            get_expires=lambda: None,
        )
        other = SimpleNamespace(
            get_name=lambda: "ext", get_value=lambda: "x", get_domain=lambda: "example.com",
            get_path=lambda: "/", get_secure=lambda: True, get_http_only=lambda: True,
            get_expires=lambda: None,
        )
        self.assertIsNone(cookie_record(other))
        records = _dedupe_cookies([soup3, soup3, soup2, session_cookie, other])
        self.assertEqual(len(records), 3)
        self.assertEqual(records[0]["expires"], 1800000000)
        self.assertEqual(records[1]["expires"], 1800000100)
        self.assertEqual(records[2]["expires"], -1)
        self.assertEqual(records[2]["path"], "/")

    def test_linux_env_probe_and_frozen_env_sanitize(self):
        fake_libs = {"girepository-1.0", "gtk-3", "cairo", "cairo-gobject", "webkit2gtk-4.1", "soup-3.0"}
        ok_gi = lambda: {
            "gtk": {"3.0"}, "gdk": {"3.0"}, "webkit2": {"4.1"}, "soup": {"3.0"},
            "pair": ("4.1", "3.0"), "webkit_version": (2, 44, 0),
        }
        self.assertEqual(
            probe_linux_environment(
                env={"DISPLAY": ":0"},
                lib_finder=lambda name: name if name in fake_libs else None,
                spec_finder=lambda name: object() if name in ("gi", "cairo") else None,
                gi_probe=ok_gi,
            ),
            [],
        )
        # WebKit2GTK 4.0 + Soup 2.4 同样满足要求。
        fake_libs_40 = {"girepository-1.0", "gtk-3", "cairo", "cairo-gobject", "webkit2gtk-4.0", "soup-2.4"}
        self.assertEqual(
            probe_linux_environment(
                env={"WAYLAND_DISPLAY": "wayland-0"},
                lib_finder=lambda name: name if name in fake_libs_40 else None,
                spec_finder=lambda name: object() if name in ("gi", "cairo") else None,
                gi_probe=lambda: {
                    "gtk": {"3.0"}, "gdk": {"3.0"}, "webkit2": {"4.0"}, "soup": {"2.4"},
                    "pair": ("4.0", "2.4"), "webkit_version": (2, 40, 0),
                },
            ),
            [],
        )
        # 缺少显示会话、共享库与 Python 绑定时应一次性报告所有缺失项。
        missing = probe_linux_environment(
            env={},
            lib_finder=lambda name: None,
            spec_finder=lambda name: None,
            gi_probe=ok_gi,
        )
        text = format_unsupported_message(missing)
        self.assertIn("DISPLAY", text)
        self.assertIn("WebKit2GTK", text)
        self.assertIn("PyGObject", text)
        self.assertIn("apt install", text)
        # WebKit2GTK 版本低于 2.40 时明确拒绝。
        old_issues = probe_linux_environment(
            env={"DISPLAY": ":0"},
            lib_finder=lambda name: name if name in fake_libs else None,
            spec_finder=lambda name: object() if name in ("gi", "cairo") else None,
            gi_probe=lambda: {
                "gtk": {"3.0"}, "gdk": {"3.0"}, "webkit2": {"4.1"}, "soup": {"3.0"},
                "pair": ("4.1", "3.0"), "webkit_version": (2, 38, 6),
            },
        )
        self.assertEqual(len(old_issues), 1)
        self.assertIn("2.38.6", old_issues[0])

        repo = SimpleNamespace(enumerate_versions=lambda ns: ["4.0", "4.1"] if ns == "WebKit2" else ["3.0"])
        self.assertEqual(select_webkit_versions(repo), ("4.1", "3.0"))
        repo_none = SimpleNamespace(enumerate_versions=lambda ns: ["4.1"] if ns == "WebKit2" else ["2.4"])
        self.assertIsNone(select_webkit_versions(repo_none))

        # 冻结环境变量清洗：仅删除指向 _MEIPASS 的变量并还原 LD_LIBRARY_PATH，保留宿主原有路径。
        env = {
            "GI_TYPELIB_PATH": "/opt/app/_internal/gi_typelibs",
            "GIO_MODULE_DIR": "/opt/app/_internal/gio_modules",
            "GTK_PATH": "/custom/gtk",
            "GDK_PIXBUF_MODULE_FILE": "/opt/app/_internal/lib/gdk-pixbuf/loaders.cache",
            "XDG_DATA_DIRS": "/opt/app/_internal/share:/usr/local/share:/usr/share",
            "LD_LIBRARY_PATH": "/opt/app/_internal:/usr/local/lib",
            "LD_LIBRARY_PATH_ORIG": "/usr/local/lib",
        }
        sanitize_frozen_gtk_env(env, meipass="/opt/app/_internal")
        self.assertNotIn("GI_TYPELIB_PATH", env)
        self.assertNotIn("GIO_MODULE_DIR", env)
        self.assertNotIn("GDK_PIXBUF_MODULE_FILE", env)
        self.assertEqual(env["GTK_PATH"], "/custom/gtk")
        self.assertEqual(env["XDG_DATA_DIRS"], "/usr/local/share:/usr/share")
        self.assertEqual(env["LD_LIBRARY_PATH"], "/usr/local/lib")

        env_no_orig = {"LD_LIBRARY_PATH": "/opt/app/_internal"}
        sanitize_frozen_gtk_env(env_no_orig, meipass="/opt/app/_internal")
        self.assertNotIn("LD_LIBRARY_PATH", env_no_orig)
        with mock.patch.object(sys, "_MEIPASS", "/app/_internal", create=True):
            cleaned = host_subprocess_env({"LD_LIBRARY_PATH": "/app/_internal", "LD_LIBRARY_PATH_ORIG": "/usr/lib"})
            self.assertEqual(cleaned["LD_LIBRARY_PATH"], "/usr/lib")
            cleaned_empty = host_subprocess_env({"LD_LIBRARY_PATH": "/app/_internal"})
            self.assertNotIn("LD_LIBRARY_PATH", cleaned_empty)

    def test_linux_prune_system_libs(self):
        script = Path(__file__).resolve().parent / "packaging" / "linux" / "prune_system_libs.py"
        spec = importlib.util.spec_from_file_location("thu_prune_system_libs", script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        work = Path(__file__).resolve().parent / ".thu-days" / "work"
        work.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=work) as folder:
            internal = Path(folder) / "_internal"
            for rel in (
                "gi_typelibs/WebKit2-4.1.typelib",
                "gio_modules/libgiognutls.so",
                "share/icons/hicolor/index.theme",
                "libwebkit2gtk-4.1.so.0",
                "libgtk-3.so.0",
                "libglib-2.0.so.0",
                "libgirepository-1.0.so.1",
                "liblzma.so.5",
                "libcrypto.so.3",
                "libssl.so.3",
                "libuuid.so.1",
                "libOpenGL.so.0",
                "libpython3.12.so.1.0",
                "libbz2.so.1.0",
                "gi/_gi.cpython-312-x86_64-linux-gnu.so",
                "cairo/_cairo.cpython-312-x86_64-linux-gnu.so",
                "templates/campus.html",
                "THU-Days.png",
            ):
                target = internal / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"x")
            module.prune_internal(internal)
            for gone in ("gi_typelibs", "gio_modules", "share", "libwebkit2gtk-4.1.so.0",
                         "libgtk-3.so.0", "libglib-2.0.so.0", "libgirepository-1.0.so.1",
                         "liblzma.so.5", "libcrypto.so.3", "libssl.so.3", "libuuid.so.1", "libOpenGL.so.0"):
                self.assertFalse((internal / gone).exists(), gone)
            for kept in ("libpython3.12.so.1.0", "libbz2.so.1.0",
                         "gi/_gi.cpython-312-x86_64-linux-gnu.so",
                         "cairo/_cairo.cpython-312-x86_64-linux-gnu.so", "templates/campus.html", "THU-Days.png"):
                self.assertTrue((internal / kept).exists(), kept)

    def test_qr_and_trust_browser_script_constants(self):
        self.assertIn("thuSingleLoginManual", SELECT_LOGIN)
        self.assertIn("#smrzForm", ACCOUNT_FORM)
        self.assertIn("#smrzForm", INTERACTION)
        self.assertIn("信任此浏览器", INTERACTION)
        self.assertIn("记为信任", INTERACTION)

    @unittest.skipUnless(importlib.util.find_spec("playwright") is not None, "需要 playwright")
    def test_playwright_route_auth_links(self):
        from playwright.async_api import Error as PlaywrightError

        async def run():
            routes = []
            unrouted = []
            listeners = {}

            class FakeContext:
                async def route(self, pattern, handler):
                    routes.append((pattern, handler))

                async def unroute(self, pattern, handler):
                    unrouted.append((pattern, handler))

            main_frame = SimpleNamespace(page=None)

            class FakePage:
                def __init__(self):
                    self.url = AUTH[0] + "/do/off/ui/auth/login/form/abc/0"
                    self.main_frame = main_frame
                    self.context = FakeContext()

                def on(self, event, handler):
                    listeners[event] = handler

                def remove_listener(self, event, handler):
                    if listeners.get(event) is handler:
                        del listeners[event]

            page = FakePage()
            main_frame.page = page
            opened = []

            class FakeRoute:
                def __init__(self, url, *, method="GET", nav=True, frame=main_frame, redirected=None):
                    self.aborted = False
                    self.abort_reason = None
                    self.continued = False
                    self.request = self
                    self.url = url
                    self.method = method
                    self._nav = nav
                    self._frame = frame
                    self.redirected_from = redirected

                def is_navigation_request(self):
                    return self._nav

                @property
                def frame(self):
                    if self._frame is PlaywrightError:
                        raise PlaywrightError("Frame not created")
                    return self._frame

                async def abort(self, reason=None):
                    self.aborted = True
                    self.abort_reason = reason

                async def continue_(self):
                    self.continued = True

            async with _route_auth_links(page, open_external=opened.append):
                self.assertEqual(len(routes), 1)
                handler = routes[0][1]
                popup_handler = listeners["popup"]
                # 同窗口找回密码与非 AUTH 清华域链接转交系统浏览器。
                r_reset = FakeRoute(AUTH[0] + "/f/recovery/password/reset")
                r_help = FakeRoute("https://its.tsinghua.edu.cn/help")
                # 正常登录提交与跳往校内目标站点继续留在应用内。
                r_login = FakeRoute(AUTH[0] + "/do/off/ui/auth/login/check", method="POST")
                r_info = FakeRoute(INFO)
                r_redirect = FakeRoute("https://its.tsinghua.edu.cn/help", redirected=object())
                # target="_blank" 弹窗在建帧前即拦截：清华 HTTPS 转交外链，明文 HTTP 与伪造本机 userinfo 仅阻断，真实本机回环放行。
                r_popup_ok = FakeRoute(AUTH[0] + "/res/pdf/webauthn-guide-cn.pdf", frame=PlaywrightError)
                r_popup_http = FakeRoute("http://evil.example/x", frame=PlaywrightError)
                r_popup_spoof = FakeRoute("http://127.0.0.1:80@evil.example/p", frame=PlaywrightError)
                r_popup_local = FakeRoute("http://127.0.0.1:8000/report", frame=PlaywrightError)
                for route in (r_reset, r_help, r_login, r_info, r_redirect,
                              r_popup_ok, r_popup_http, r_popup_spoof, r_popup_local):
                    await handler(route)
                self.assertEqual((r_reset.abort_reason, r_help.abort_reason), ("aborted", "aborted"))
                self.assertEqual((r_popup_ok.abort_reason, r_popup_http.abort_reason, r_popup_spoof.abort_reason),
                                 ("blockedbyclient", "blockedbyclient", "blockedbyclient"))
                self.assertTrue(r_login.continued and r_info.continued and r_redirect.continued
                                and r_popup_local.continued)
                self.assertEqual(opened, [
                    AUTH[0] + "/f/recovery/password/reset",
                    "https://its.tsinghua.edu.cn/help",
                    AUTH[0] + "/res/pdf/webauthn-guide-cn.pdf",
                ])
                # 弹窗关闭即使遭遇已关闭异常也不得向外抛出。
                closed = []

                class FakePopup:
                    def __init__(self, fail=False):
                        self.fail = fail

                    def is_closed(self):
                        return False

                    async def close(self):
                        if self.fail:
                            raise PlaywrightError("already closed")
                        closed.append(True)

                await popup_handler(FakePopup())
                await popup_handler(FakePopup(fail=True))
                self.assertEqual(closed, [True])
            self.assertEqual(len(unrouted), 1)
            self.assertNotIn("popup", listeners)

        asyncio.run(run())


class CampusApiTests(unittest.TestCase):
    def test_dining_page_rejects_repeats_even_when_reordered(self):
        rows = json.loads(Path(__file__).with_name("sample_dining.json").read_bytes())
        seen = set()
        check_card_page(rows, seen)
        with self.assertRaisesRegex(CardQueryRejected, "重复"):
            check_card_page(rows, seen)
        with self.assertRaisesRegex(CardQueryRejected, "重复"):
            check_card_page(rows[::-1], seen)
        self.assertEqual(len(seen), len(rows))
        check_card_page(rows, set())

    def test_dining_page_keeps_distinct_visits_to_the_same_stall(self):
        rows = json.loads(Path(__file__).with_name("sample_dining.json").read_bytes())
        groups = {}
        for row in rows:
            groups.setdefault((row["mername"], row["txamt"]), {})[row["txdate"]] = row
        visits = next(group for group in groups.values() if len(group) > 1)
        seen = set()
        for visit in visits.values():
            check_card_page([visit], seen)
        self.assertEqual(len(seen), len(visits))

    def test_query_modules_import_without_browser(self):
        # 在新进程中检查，避免桌面程序已经导入的认证组件影响结果。
        probe = subprocess.run(
            [sys.executable, "-B", "-c",
             "import campus_api, sys; print(*sorted({'playwright', 'webview'} & sys.modules.keys()))"],
            cwd=Path(__file__).parent, check=True, stdout=subprocess.PIPE, text=True,
        )
        self.assertEqual(probe.stdout.strip(), "")

    def test_native_window_import_without_playwright(self):
        probe = subprocess.run(
            [sys.executable, "-B", "-c", "import native_window, sys; print('playwright' in sys.modules)"],
            cwd=Path(__file__).parent, check=True, stdout=subprocess.PIPE, text=True,
        )
        self.assertEqual(probe.stdout.strip(), "False")

    def test_embedded_auth_sites(self):
        self.assertEqual(set(ENTRIES), {"info", *ORIGINS})
        for url in (*ENTRIES.values(), "https://id.tsinghua.edu.cn/", "https://idp.tsinghua.edu.cn/", "about:blank"):
            self.assertTrue(allowed(url), url)
        for url in ("http://id.tsinghua.edu.cn/", "https://id.tsinghua.edu.cn.example.org/",
                    "https://id.tsinghua.edu.cn@example.org/", "https://id.tsinghua.edu.cn:1234/",
                    "https://evil@id.tsinghua.edu.cn:443/f/login", "https://@id.tsinghua.edu.cn:443/f/login",
                    "https://user:pass@id.tsinghua.edu.cn:443/f/login", "https://[invalid/",
                    "https://id.tsinghua.edu.cn:0443/f/login", "https://id.tsinghua.edu.cn:bad/f/login",
                    "http://127.0.0.1/", "file:///", "about:srcdoc"):
            self.assertFalse(allowed(url), url)
        self.assertTrue(allowed("https://id.tsinghua.edu.cn:443/f/login"))
        self.assertTrue(allowed("HTTPS://ID.TSINGHUA.EDU.CN:443/f/login"))
        self.assertTrue(allowed("https://info.tsinghua.edu.cn:443/f/info/gxfw_fg/common/index"))
        self.assertTrue(allowed("https://zhjw.cic.tsinghua.edu.cn/"))
        self.assertEqual(origin("https://id.tsinghua.edu.cn:443/f/login"), "https://id.tsinghua.edu.cn")
        self.assertEqual(origin("https://evil@id.tsinghua.edu.cn:443/f/login"), "https://evil@id.tsinghua.edu.cn:443")
        self.assertEqual(origin("https://user:pass@id.tsinghua.edu.cn:443/f/login"),
                         "https://user:pass@id.tsinghua.edu.cn:443")
        self.assertEqual(origin("https://[::1]:443/"), "https://[::1]")
        self.assertEqual(origin("https://[::1]:0443/"), "https://[::1]:0443")
        self.assertEqual(origin("https://[invalid/"), "")

    def test_navigation_policy_enables_readonly_webvpn_portal_only_for_info(self):
        policy = NavigationPolicy()
        vpn_proxy_url = WEBVPN + "/https/" + "a1b2c3d4" * 8 + "/f/info/gxfw_fg/common/index"
        # 默认以及校内直连（webvpn=False）时，拒绝全部 WebVPN 与 OAuth 地址。
        self.assertFalse(policy(WEBVPN + "/"))
        self.assertFalse(policy(WEBVPN + "/login"))
        self.assertFalse(policy(vpn_proxy_url))
        policy.configure("info", webvpn=False)
        self.assertFalse(policy.webvpn_enabled)
        self.assertFalse(policy(OAUTH + "/thu-oauth/auth?client_id=WEBVPN"))
        self.assertFalse(policy(WEBVPN + "/"))
        self.assertFalse(policy(WEBVPN + "/login"))
        # 校外 info 阶段启用后，只放行 WebVPN 门户与 OAuth 回调，拒绝一切任意代理前缀和 lbredirect。
        policy.configure("info", webvpn=True)
        self.assertTrue(policy.webvpn_enabled)
        self.assertTrue(policy(WEBVPN + "/"))
        self.assertTrue(policy(WEBVPN + "/login?oauth_login=true&code=abc"))
        self.assertTrue(policy(OAUTH + "/thu-oauth/auth?client_id=WEBVPN"))
        self.assertTrue(policy(OAUTH + "/thu-oauth/callback?code=1"))
        self.assertFalse(policy(vpn_proxy_url))
        self.assertFalse(policy(OAUTH + "/lb-auth/lbredirect?scheme=https&host=info.tsinghua.edu.cn&port=443&uri=/"))
        self.assertFalse(policy(OAUTH + "/thu-oauth/../other"))
        # 切换到其他业务栏目或重置后，一律关闭 WebVPN/OAuth 白名单。
        policy.configure("dining", webvpn=True)
        self.assertFalse(policy.webvpn_enabled)
        self.assertFalse(policy(WEBVPN + "/"))
        self.assertFalse(policy(WEBVPN + "/login"))
        policy.configure(None)
        self.assertFalse(policy(WEBVPN + "/"))

    def test_webvpn_and_oauth_url_helpers_reject_traversal_and_malformed_uri(self):
        good_prefix = "/https/" + "a1b2c3d4" * 8
        self.assertEqual(webvpn_prefix(WEBVPN + good_prefix + "/f/info"), good_prefix)
        for bad_vpn in (
            WEBVPN + good_prefix + "/../../https/" + "f0e1d2c3" * 8 + "/x",
            WEBVPN + good_prefix + "/%2e%2e/other",
            WEBVPN + good_prefix + "/%252e%252e/other",
            WEBVPN + good_prefix + "/%25252e%25252e/other",
            WEBVPN + good_prefix + "/..;param/other",
            WEBVPN + good_prefix + "/a\\b",
            WEBVPN + good_prefix + "/a\r\nb",
            WEBVPN + good_prefix + "/ok?x=\x00",
        ):
            with self.subTest(bad_vpn=bad_vpn):
                self.assertIsNone(webvpn_prefix(bad_vpn))
        for bad_oauth in (
            OAUTH + "/thu-oauth/../lb-auth/lbredirect",
            OAUTH + "/thu-oauth/%2e%2e/lb-auth/lbredirect",
            OAUTH + "/thu-oauth/%252e%252e/x",
            OAUTH + "/thu-oauth/%25252e%25252e/x",
            OAUTH + "/thu-oauth/..;v=1/x",
            OAUTH + "/thu-oauth/a\\b",
            OAUTH + "/thu-oauth/auth\r\n",
        ):
            with self.subTest(bad_oauth=bad_oauth):
                self.assertFalse(is_oauth_auth_url(bad_oauth))
        self.assertTrue(is_webvpn_login_url(WEBVPN + "/login?oauth_login=true"))
        self.assertTrue(is_webvpn_portal_url(WEBVPN))
        self.assertTrue(is_webvpn_portal_url(WEBVPN + "/"))
        self.assertTrue(is_webvpn_portal_url(WEBVPN + "/login?oauth_login=true"))
        self.assertFalse(is_webvpn_portal_url(WEBVPN + "/other"))
        self.assertFalse(is_webvpn_login_url(WEBVPN + "/login\r\n"))
        self.assertFalse(is_webvpn_login_url(WEBVPN + "/login?a=\x00"))

    def test_lbredirect_host_rejects_malformed_and_external_uri(self):
        self.assertEqual(
            lbredirect_host(
                OAUTH + "/lb-auth/lbredirect?scheme=https&host=zhjw.cic.tsinghua.edu.cn&port=443&uri=/j_acegi_login.do?url=/&ticket=abc",
                {REGISTRAR_HOST},
            ),
            REGISTRAR_HOST,
        )
        for bad_uri in ("//evil.org/x", "https://evil.org/", "/../../etc/passwd", "/%2e%2e/x",
                        "/a\\b", "/a%23/../x", "/a\r\nb"):
            with self.subTest(bad_uri=bad_uri):
                self.assertIsNone(lbredirect_host(
                    f"{OAUTH}/lb-auth/lbredirect?scheme=https&host={REGISTRAR_HOST}&port=443&uri={bad_uri}",
                    {REGISTRAR_HOST},
                ))

    def test_seat_callback_uses_https(self):
        callback = "http://seat.lib.tsinghua.edu.cn/api/id_tsinghua_callback"
        url = callback + "?service=seat%2Flib"
        secure = "https://seat.lib.tsinghua.edu.cn/api/id_tsinghua_callback?service=seat%2Flib"
        self.assertFalse(allowed(url))
        self.assertEqual(seat_callback(url), secure)
        self.assertTrue(allowed(secure))
        for other in (secure, callback, url.replace(".cn", ".cn.example.org"),
                      url.replace("/api/", "/other/"), url.replace(".cn", ".cn:8000")):
            self.assertIsNone(seat_callback(other), other)

    def test_seat_page_links(self):
        start = httpx.URL(BOOKINGS)
        for link in ("?p=2", "?page=2", "/user/index/book/p/2", "/user/index/book/page/2.html",
                     "/index.php/User/Index/book/p/2.html", "/user/index/book/status/1/keyword//p/2.html",
                     "http://seat.lib.tsinghua.edu.cn/user/index/book/p/2.html#list"):
            with self.subTest(link=link):
                target = _booking_target(start, link, 2)
                self.assertEqual(target.scheme, "https")
                self.assertEqual(target.host, start.host)
                self.assertFalse(target.fragment)
                self.assertEqual(target.path, start.join(link).path)
                self.assertEqual(target.query, start.join(link).query)

    def test_seat_history_page_size_and_number(self):
        self.assertEqual(PAGE_SIZE, 5)
        current = httpx.URL(BOOKINGS, params={"r": PAGE_SIZE})
        for page in (2, 3, 4):
            path = f"/user/index/book/r/5/p/{page}"
            current = _booking_target(current, path, page)
            self.assertEqual(current.path, path)
            self.assertFalse(current.query)
        self.assertEqual(_booking_target(current, "/user/index/book?p=5", 5).params["r"], "5")

    def test_used_seat_filter_survives_page_navigation(self):
        first = httpx.URL(BOOKINGS, params={"status": 4, "r": 5})
        second = _booking_target(first, "/user/index/book/status/4/r/5/p/2", 2)
        self.assertEqual(second.path, "/user/index/book/status/4/r/5/p/2")
        third = _booking_target(second, "/user/index/book?p=3", 3)
        self.assertEqual(third.params["status"], "4")
        self.assertEqual(third.params["r"], "5")
        with self.assertRaises(ServiceError):
            _booking_target(first, "/user/index/book/status/3/r/5/p/2", 2)

    def test_seat_page_rejects_other_targets_and_skipped_pages(self):
        start = httpx.URL(BOOKINGS)
        for link in ("?page=3", "?p=1", "?p=2&page=4", "/user/index/book/p/2.html?page=3",
                     "/user/index/book/p/3.html", "/user/index/book", "/user/index/other/p/2",
                     "/user/index/book/r/5/p/3", "/user/index/book/r/10/p/2",
                     "/user/index/book/r/5/p/2?r=20", "?r=10&p=2",
                     "//example.org/user/index/book/p/2", "http://seat.lib.tsinghua.edu.cn:8888/user/index/book?p=2",
                     "javascript:void(0)"):
            with self.subTest(link=link), self.assertRaises(ServiceError):
                _booking_target(start, link, 2)

    def test_seat_redirect_preserves_page_and_login_errors(self):
        start = httpx.URL(BOOKINGS)
        self.assertEqual(_booking_target(start, "/user/index/book.html", 1, redirect=True).path,
                         "/user/index/book.html")
        with self.assertRaises(LoginRequired):
            _booking_target(start, "/cas/index.php", 1, redirect=True)
        with self.assertRaises(ServiceError):
            _booking_target(start, "/user/index/book.html", 2, redirect=True)

    def test_analyze_records_matches_dining_report_and_parses_short_dates(self):
        rows = [
            {"txdate": "2025-1-5 12:10:00", "mername": "桃李园_烤烙组", "txamt": 10, "txname": "持卡人消费"},
            {"txdate": "2025-01-06 12:20:00", "mername": "桃李园_烤烙组", "txamt": 20, "txname": "持卡人消费"},
            {"txdate": "2025-01-06 22:00:00", "mername": "紫荆公寓1号楼_淋浴", "txamt": 150, "txname": "持卡人消费"},
            {"txdate": "2025-01-07 09:00:00", "mername": "桃李园_烤烙组", "txamt": 500, "txname": "圈存充值"},
            {"txdate": "2025-01-07 10:00:00", "mername": "桃李园_烤烙组", "txamt": -100, "txname": "持卡人消费"},
        ]
        result = analyze_records(rows, "2025-01-01", "2025-12-31")
        self.assertTrue(result["success"])
        self.assertEqual(result["total"], 0.3)
        self.assertEqual(result["report"]["total"], 30)
        self.assertEqual(result["report"]["count"], 2)
        self.assertEqual(result["report"]["monthly"], {"2025-01": 30})
        self.assertIn("2025-01-05T12", result["report"]["groups"][0]["time_slots"])
        self.assertEqual(result["monthly_trends"]["2025-01"]["total"], 0.3)
        self.assertEqual(result["dorm"]["total"], 150)
        self.assertEqual(result["dorm"]["count"], 1)
        self.assertEqual(result["dorm"]["groups"][0]["name"], "洗澡淋浴")

    def test_dorm_spending_classifies_shower_water_laundry_and_guards_dining_names(self):
        rows = [
            {"txdate": "2025-03-01 22:15:00", "mername": "紫荆公寓1号楼_淋浴", "txamt": 180, "txname": "持卡人消费"},
            {"txdate": "2025-03-02 08:30:00", "mername": "国铁科林BOT", "txamt": 20, "txname": "持卡人消费"},
            {"txdate": "2025-03-02 19:10:00", "mername": "国铁科林bot_紫荆2号楼", "txamt": 15, "txname": "持卡人消费"},
            {"txdate": "2025-03-03 10:00:00", "mername": "南区10号楼_开水", "txamt": 10, "txname": "持卡人消费"},
            {"txdate": "2025-03-04 20:00:00", "mername": "紫荆公寓1号楼_洗衣机", "txamt": 300, "txname": "持卡人消费"},
            {"txdate": "2025-03-05 21:00:00", "mername": "紫荆公寓1号楼_热水表", "txamt": 500, "txname": "持卡人消费"},
            # 以下均为餐饮/非宿舍设施，禁止误归入宿舍消费。
            {"txdate": "2025-03-06 12:00:00", "mername": "桃李园_冷饮组", "txamt": 200, "txname": "持卡人消费"},
            {"txdate": "2025-03-06 12:05:00", "mername": "紫荆园_三层大伙", "txamt": 800, "txname": "持卡人消费"},
            {"txdate": "2025-03-06 18:00:00", "mername": "桃李园_开水白菜", "txamt": 1200, "txname": "持卡人消费"},
            {"txdate": "2025-03-06 19:00:00", "mername": "紫荆公寓便利店_饮料", "txamt": 400, "txname": "持卡人消费"},
            {"txdate": "2025-03-07 09:00:00", "mername": "国铁科林BOT", "txamt": 500, "txname": "圈存充值"},
        ]
        report = dining_report(rows, "2025-01-01", "2025-12-31")
        dorm = report["dorm"]
        self.assertEqual(dorm, dorm_report(rows, "2025-01-01", "2025-12-31"))
        # 餐饮共 4 笔（200 + 800 + 1200 + 400 = 2600 分），不含宿舍流水。
        self.assertEqual(report["count"], 4)
        self.assertEqual(report["total"], 2600)
        # 宿舍共 6 笔（180 + 20 + 15 + 10 + 300 + 500 = 1025 分），按金额降序分 4 类。
        self.assertEqual(dorm["count"], 6)
        self.assertEqual(dorm["total"], 1025)
        by_cat = {g["name"]: g for g in dorm["groups"]}
        self.assertEqual(set(by_cat), {"洗澡淋浴", "接水饮水", "洗衣烘干", "宿舍其他"})
        self.assertEqual(by_cat["接水饮水"]["amount"], 45)
        self.assertEqual(by_cat["接水饮水"]["count"], 3)
        self.assertEqual({s["name"] for s in by_cat["接水饮水"]["stalls"]},
                         {"国铁科林BOT", "国铁科林bot · 紫荆2号楼", "南区10号楼 · 开水"})
        self.assertEqual(by_cat["洗澡淋浴"]["amount"], 180)
        self.assertIn("2025-03-01T22", by_cat["洗澡淋浴"]["time_slots"])
        self.assertEqual(by_cat["洗衣烘干"]["amount"], 300)
        self.assertEqual(by_cat["宿舍其他"]["amount"], 500)
        self.assertEqual(dorm["monthly"], {"2025-03": 1025})


class DesktopTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        listener = self.enterContext(socket.create_server(("127.0.0.1", 0)))
        host, port = listener.getsockname()
        self.home = f"http://{host}:{port}/"
        config = uvicorn.Config(app, host=host, port=port, log_config=None, access_log=False, ws="none")
        self.server = NativeServer(config, window=None, home=self.home)
        self.serving = asyncio.create_task(self.server.serve(sockets=[listener]))
        self.addAsyncCleanup(self.stop_server)
        ready = asyncio.wrap_future(self.server.ready)
        done, _ = await asyncio.wait([ready, self.serving], timeout=10, return_when=asyncio.FIRST_COMPLETED)
        if self.serving in done:
            await self.serving
            self.fail("本机服务提前退出")
        self.assertIn(ready, done, "本机服务启动超时")
        await ready
        self.http = await self.enterAsyncContext(httpx.AsyncClient(base_url=self.home, trust_env=False))
        self.year = date.today().year
        self.start = f"{self.year}-01-01"
        self.end = f"{self.year}-12-31"

    async def stop_server(self):
        self.server.stop()
        await self.serving

    async def source(self, path):
        page = await self.http.get(path)
        page.raise_for_status()
        return str(page.url)

    async def test_service_clients_reject_other_origins(self):
        target = await self.source("/")
        for service in ORIGINS:
            with self.subTest(service=service):
                async with service_client(service, [], self.http.headers["user-agent"], {}) as client:
                    self.assertFalse(client.follow_redirects)
                    with self.assertRaisesRegex(ServiceError, "超出当前学校服务的范围"):
                        await client.get(target)

    async def test_card_form_is_local_post_only(self):
        self.assertEqual((await self.http.get("/api/analyze")).status_code, 405)
        self.assertEqual((await self.http.post("/api/analyze")).status_code, 403)
        response = await self.http.post("/api/analyze", headers={"Origin": self.home.rstrip("/")})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["success"])

    async def test_card_ledger_entry_and_empty_report(self):
        query = BeautifulSoup((await self.http.get("/?module=dining")).text, "html.parser")
        self.assertEqual(query.title.string, "我的校园卡账本 · THU-Days")
        self.assertEqual(query.h1.string, "我的校园卡账本")
        self.assertIn("食堂消费和宿舍消费", query.select_one(".scene-title p").text)
        self.assertEqual(query.select_one("#resume")["href"], "/report")
        report = BeautifulSoup((await self.http.get("/report")).text, "html.parser")
        self.assertEqual(report.title.string, "校园卡消费账本 · THU-Days")
        self.assertEqual(report.select_one("#ledgerEmpty")["role"], "status")
        self.assertTrue(report.select_one("#metrics").has_attr("hidden"))
        self.assertEqual(report.select_one(".back")["href"], "/?module=dining")

    async def test_report_example_includes_dining_and_dorm_ledgers(self):
        response = await self.http.get("/report/example")
        self.assertEqual(response.status_code, 200)
        soup = BeautifulSoup(response.text, "html.parser")
        self.assertIsNotNone(soup.select_one('[data-ledger="dorm"]'))
        payload = json.loads(soup.select_one("#exampleData").string)
        self.assertGreater(payload["count"], 0)
        dorm = payload["dorm"]
        self.assertGreater(dorm["count"], 0)
        by_cat = {g["name"]: g for g in dorm["groups"]}
        self.assertEqual(set(by_cat), {"洗澡淋浴", "接水饮水", "洗衣烘干"})
        self.assertIn("国铁科林BOT", {s["name"] for s in by_cat["接水饮水"]["stalls"]})

    async def test_update_check_mode_suppresses_auto_changelog_modal(self):
        class FakeUpdater:
            def __init__(self):
                self.actions = []

            def request(self, action):
                self.actions.append(action)
                return {"current": "1.0.3", "enabled": True, "state": "current",
                        "error": None, "available": None, "available_notes": "",
                        "show_notes": action != "dismiss_notes"}

        tab = DesktopTab(None, self.home, native=self.server, check=True)
        tab.updates = FakeUpdater()
        status = await tab.update(self.home, "status")
        self.assertFalse(status["show_notes"])
        dismissed = await tab.update(self.home, "dismiss_notes")
        self.assertFalse(dismissed["show_notes"])
        self.assertEqual(tab.updates.actions, ["status", "dismiss_notes"])

    async def test_source_has_no_installer(self):
        for action in ("status", "install"):
            result = await self.server.dispatch(self.home, "Update", [action])
            self.assertIn("error", result)

    async def test_sports_requires_authentication_before_request(self):
        async with service_client("sports", [], self.http.headers["user-agent"], {}) as client:
            with self.assertRaisesRegex(LoginRequired, "学校认证"):
                await query("sports", client, None, self.start, self.end)

    async def test_loans_require_authentication_before_request(self):
        async with service_client("books", [], self.http.headers["user-agent"], {}) as client:
            with self.assertRaisesRegex(LoginRequired, "图书馆"):
                await query("books", client, None, self.start, self.end)

    async def test_read_rejects_unrelated_pages_and_services(self):
        for path, service in (("/report", "dining"), ("/?module=courses", "books"),
                              ("/static/native.js", "library"), ("/", "unknown")):
            with self.subTest(path=path, service=service):
                source = await self.source(path)
                result = await self.server.dispatch(source, "Read", [service, self.start, self.end])
                self.assertIn("对应栏目", result["error"])
        self.assertIsNone(self.server.tab.active)
        self.assertFalse(self.server.tab.session.clients)

    async def test_read_checks_custom_and_annual_dates(self):
        dining = await self.source("/?module=dining")
        for start, end in ((self.end, self.start), (f"{self.year}-02-30", self.end),
                           (self.start.replace("-", ""), self.end)):
            with self.subTest(start=start, end=end):
                result = await self.server.dispatch(dining, "Read", ["dining", start, end])
                self.assertIn("日期", result["error"])
        overview = await self.source("/")
        for start, end in ((self.start, f"{self.year}-10-01"),
                           (f"{self.year - 10}-01-01", f"{self.year - 10}-12-31")):
            with self.subTest(start=start, end=end):
                result = await self.server.dispatch(overview, "Read", ["info", start, end])
                self.assertIn("年份", result["error"])
        self.assertIsNone(self.server.tab.active)
        self.assertFalse(self.server.tab.session.clients)

    async def test_reset_requires_app_page_and_changes_report_scope(self):
        tab = self.server.tab
        scope = tab.scope
        script = await self.source("/static/native.js")
        self.assertFalse(await self.server.dispatch(script, "Reset", []))
        self.assertEqual(tab.scope, scope)
        home = await self.source("/")
        self.assertFalse(self.server.development)
        self.assertIn("error", await self.server.dispatch(home, "ReloadQueries", []))
        self.assertFalse(await self.server.dispatch(home, "Cancel", []))
        self.assertTrue(await self.server.dispatch(home, "Finish", []))
        self.assertTrue(await self.server.dispatch(home, "Reset", []))
        self.assertNotEqual(tab.scope, scope)
        self.assertIsNone(tab.context)
        self.assertIsNone(tab.session.account)
        self.assertFalse(tab.session.cookies)
        self.assertFalse(tab.session.clients)

    async def test_service_cookies_accepts_dot_prefixed_same_host_and_isolates_siblings(self):
        cookies = [
            {"name": "dot_same", "value": "1", "domain": ".card.tsinghua.edu.cn",
             "path": "/", "secure": True, "httpOnly": True, "expires": -1},
            {"name": "exact_same", "value": "2", "domain": "CARD.TSINGHUA.EDU.CN",
             "path": "/", "secure": True, "httpOnly": True, "expires": -1},
            {"name": "parent_shared", "value": "3", "domain": ".tsinghua.edu.cn",
             "path": "/", "secure": True, "httpOnly": False, "expires": -1},
            {"name": "parent_unshared", "value": "4", "domain": "tsinghua.edu.cn",
             "path": "/", "secure": True, "httpOnly": False, "expires": -1},
            {"name": "other_sub", "value": "5", "domain": ".seat.lib.tsinghua.edu.cn",
             "path": "/", "secure": True, "httpOnly": False, "expires": -1},
            {"name": "evil_suffix", "value": "6", "domain": ".evilcard.tsinghua.edu.cn",
             "path": "/", "secure": True, "httpOnly": False, "expires": -1},
        ]
        jar = service_cookies(ORIGINS["dining"], cookies)
        self.assertEqual({cookie.name for cookie in jar}, {"dot_same", "exact_same", "parent_shared"})
        captured = {}

        def handler(request):
            captured["cookie"] = request.headers.get("cookie", "")
            return httpx.Response(200, json={"ok": True})

        async with httpx.AsyncClient(base_url=CARD, cookies=jar, trust_env=False,
                                     transport=httpx.MockTransport(handler)) as client:
            await client.get("/business/querySelfTradeList")
        for expected in ("dot_same=1", "exact_same=2", "parent_shared=3"):
            self.assertIn(expected, captured["cookie"])

    async def test_service_client_response_hooks(self):
        cases = [
            (httpx.Response(401), LoginRequired),
            (httpx.Response(403), LoginRequired),
            (httpx.Response(302, headers={"Location": "https://id.tsinghua.edu.cn/do/off/ui/auth/login/form/1"}),
             LoginRequired),
            (httpx.Response(500), ServiceError),
        ]
        for response, expected in cases:
            with self.subTest(status=response.status_code):
                async with service_client("dining", [], "THUDaysTest/1", {}) as client:
                    for transport in client._mounts.values():
                        await transport.aclose()
                    client._mounts.clear()
                    client._transport = httpx.MockTransport(lambda request, res=response: res)
                    with self.assertRaises(expected):
                        await client.get("/business/querySelfTradeList")

    async def test_card_http_200_html_login_page_invalidates_session_client(self):
        session = CampusSession()
        html = '<html><body><form action="/login"><input type="password"></form></body></html>'
        client = service_client("dining", [], "THUDaysTest/1", {})
        for transport in client._mounts.values():
            await transport.aclose()
        client._mounts.clear()
        client._transport = httpx.MockTransport(lambda request: httpx.Response(200, text=html))
        session.clients["dining"] = client
        with self.assertRaises(LoginRequired):
            await session.read("dining", self.start, self.end, None, lambda _: None)
        self.assertNotIn("dining", session.clients)
        self.assertTrue(client.is_closed)

    async def test_native_server_desktop_returns_boolean_and_skips_url_when_stopping(self):
        class WindowStub:
            def __init__(self, url):
                self.url = url
                self.calls = 0

            def get_current_url(self):
                self.calls += 1
                return self.url

        window = WindowStub("https://example.org/")
        self.server.window = window
        for action in ("Reset", "Cancel", "Finish"):
            self.assertIs(self.server.desktop(action, []), False)
        self.assertIn("error", self.server.desktop("Read", ["dining", self.start, self.end]))
        before_stop = window.calls
        self.server.stopping.set()
        self.assertIs(self.server.desktop("Reset", []), False)
        self.assertIn("error", self.server.desktop("Update", ["status"]))
        self.assertEqual(window.calls, before_stop)

    async def test_session_and_tab_close_cleanup_even_when_login_close_raises(self):
        class FailingView:
            presented = True

            async def close(self, *, forget=False):
                raise ServiceError("模拟底层释放失败")

        class TrackingUpdates:
            def __init__(self):
                self.closed = 0

            async def close(self):
                self.closed += 1

        tab = DesktopTab(None, self.home, native=self.server)
        tab.session.login = EmbeddedLogin(self.server)
        tab.session.login.view = FailingView()
        tab.session.login.signed_in = True
        tab.session.cookies = [{"name": "a", "domain": "id.tsinghua.edu.cn"}]
        tab.session.account = "2025000001"
        tab.session.bound = True
        client = service_client("dining", [], "THUDaysTest/1", {})
        tab.session.clients["dining"] = client
        old_scope = tab.scope
        with self.assertRaises(ServiceError):
            await tab.reset(self.home)
        self.assertNotEqual(tab.scope, old_scope)
        self.assertIsNone(tab.session.login.view)
        self.assertFalse(tab.session.login.signed_in)
        self.assertFalse(tab.session.cookies)
        self.assertIsNone(tab.session.account)
        self.assertFalse(tab.session.bound)
        self.assertFalse(tab.session.clients)
        self.assertTrue(client.is_closed)

        tab.session.login.view = FailingView()
        tracker = TrackingUpdates()
        tab.updates = tracker
        with self.assertRaises(ServiceError):
            await tab.close()
        self.assertEqual(tracker.closed, 1)

    async def test_native_server_close_window_is_idempotent_with_main_loop(self):
        class DestroyWindow:
            def __init__(self):
                self.destroyed = 0
                self.events = type("Events", (), {"closed": type("Ev", (), {"is_set": lambda self: False})()})()

            def destroy(self):
                self.destroyed += 1

        calls = 0
        original_close = self.server.tab.close

        async def counted_close():
            nonlocal calls
            calls += 1
            await original_close()

        self.server.tab.close = counted_close
        self.server.window = DestroyWindow()
        self.server.close_window()
        self.server.close_window()
        self.server.stop()
        await self.serving
        self.server.close_window()
        self.assertEqual(calls, 1)

    async def test_native_server_close_window_during_main_loop_cleanup_destroys_window(self):
        class DestroyWindow:
            def __init__(self):
                self.destroyed = 0
                self.events = type("Events", (), {"closed": type("Ev", (), {"is_set": lambda self: False})()})()

            def destroy(self):
                self.destroyed += 1

        entered = asyncio.Event()
        release = asyncio.Event()
        calls = 0
        original_close = self.server.tab.close

        async def slow_close():
            nonlocal calls
            calls += 1
            entered.set()
            await release.wait()
            await original_close()

        self.server.tab.close = slow_close
        window = DestroyWindow()
        self.server.window = window
        self.server.stop()
        await entered.wait()
        self.server.close_window()
        self.assertEqual(window.destroyed, 0)
        release.set()
        await self.serving
        self.assertEqual(calls, 1)
        self.assertEqual(window.destroyed, 1)

    async def test_native_server_on_closing_allows_gtk_destroy_after_cleanup(self):
        events = []

        class GtkDestroyWindow:
            def __init__(self, server):
                self.server = server
                self.destroyed = 0
                self.events = type("Events", (), {"closed": type("Ev", (), {"is_set": lambda self: False})()})()

            def destroy(self):
                # 模拟 GTK pywebview：window.destroy() 会再次触发 events.closing 回调。
                reentry = self.server.on_closing()
                events.append(reentry)
                if reentry:
                    self.destroyed += 1

        window = GtkDestroyWindow(self.server)
        self.server.window = window
        first = self.server.on_closing()
        self.assertIs(first, False)
        self.server.stop()
        await self.serving
        self.assertEqual(events, [True])
        self.assertEqual(window.destroyed, 1)

    async def test_linux_login_view_close_and_cancel_safety(self):
        import embedded_linux
        from embedded_linux import LoginView

        work = Path(__file__).resolve().parent / ".thu-days" / "work"
        work.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=work) as folder:
            storage = Path(folder) / "auth-session"
            storage.mkdir()
            (storage / "cookies").write_text("temp", encoding="utf-8")

            closed_flag = SimpleNamespace(flag=False)
            window = SimpleNamespace(
                native=None,
                events=SimpleNamespace(closed=SimpleNamespace(is_set=lambda: closed_flag.flag)),
            )
            queued = []

            def fake_idle_add(fn):
                queued.append(fn)
                # 模拟回调尚未执行时主窗口已经关闭、GLib 主循环停止的场景。
                closed_flag.flag = True
                return 1

            fake_glib = SimpleNamespace(idle_add=fake_idle_add)
            view = LoginView(window, allowed, persistent=False)
            view.storage_dir = storage
            with mock.patch.object(embedded_linux, "GLib", fake_glib, create=True):
                async with asyncio.timeout(2):
                    await view.close()
                    await view.close()
            self.assertEqual(len(queued), 1)
            self.assertFalse(storage.exists())
            self.assertFalse(view._can_finish_start())

            # 开发版未指定 forget 关闭后，再要求 forget=True 必须按约定抛出 ServiceError。
            dev_storage = Path(folder) / "dev-auth"
            dev_storage.mkdir()
            dev_closed = SimpleNamespace(flag=True)
            dev_window = SimpleNamespace(
                native=None,
                events=SimpleNamespace(closed=SimpleNamespace(is_set=lambda: dev_closed.flag)),
            )
            dev_view = LoginView(dev_window, allowed, persistent=True)
            dev_view.storage_dir = dev_storage
            await dev_view.close(forget=False)
            self.assertTrue(dev_storage.exists())
            with self.assertRaises(ServiceError):
                await dev_view.close(forget=True)

            # 取消期间 filter_store 回调晚到，_can_finish_start() 必须拦截，不得挂载孤立 WebView。
            cancelled_view = LoginView(window, allowed, persistent=False)
            cancelled_view.context = object()
            self.assertFalse(cancelled_view._can_finish_start())
            open_window = SimpleNamespace(
                native=None,
                events=SimpleNamespace(closed=SimpleNamespace(is_set=lambda: False)),
            )
            active_view = LoginView(open_window, allowed, persistent=False)
            active_view.context = object()
            self.assertTrue(active_view._can_finish_start())
            active_view.closing = object()
            self.assertFalse(active_view._can_finish_start())

            # WebKitNetworkProcess 退出短暂占用缓存目录时，remove_storage_tree 重试后完成删除。
            retry_dir = Path(folder) / "webkit-cache"
            retry_dir.mkdir()
            (retry_dir / "entry").write_text("x", encoding="utf-8")
            attempts = []
            real_rmtree = embedded_linux.shutil.rmtree

            def flaky_rmtree(target):
                attempts.append(target)
                if len(attempts) < 3:
                    raise OSError(39, "Directory not empty", str(target))
                return real_rmtree(target)

            with mock.patch.object(embedded_linux.shutil, "rmtree", side_effect=flaky_rmtree):
                embedded_linux.remove_storage_tree(retry_dir, retries=5, delay=0)
            self.assertEqual(len(attempts), 3)
            self.assertFalse(retry_dir.exists())

            stuck_dir = Path(folder) / "stuck-cache"
            stuck_dir.mkdir()
            with mock.patch.object(embedded_linux.shutil, "rmtree", side_effect=OSError(39, "Directory not empty")):
                with self.assertRaises(OSError):
                    embedded_linux.remove_storage_tree(stuck_dir, retries=2, delay=0)

    async def test_clear_rejected_token_only_removes_matching_origin_key(self):
        class PageStub:
            def __init__(self, same_origin):
                self.same_origin = same_origin
                self.removed = []

            async def evaluate(self, script, arg):
                if not self.same_origin:
                    return False
                self.removed.append(tuple(arg))
                return True

        digest = hashlib.sha256(b"expired-jwt").digest()
        page = PageStub(same_origin=True)
        self.assertFalse(await _clear_rejected_token(page, "books", {"PrimoAuthorization": "Bearer fresh"}, digest))
        self.assertEqual(page.removed, [])
        self.assertTrue(await _clear_rejected_token(page, "books", {"PrimoAuthorization": "Bearer expired-jwt"}, digest))
        self.assertEqual(page.removed, [(ORIGINS["books"][0], "primoExploreJwt")])

        moved = PageStub(same_origin=False)
        with self.assertRaises(LoginRequired):
            await _clear_rejected_token(moved, "sports", {"token": "expired-jwt"}, digest)

    async def test_courses_calendar_switches_to_dynamic_webvpn_and_enforces_scope(self):
        dynamic_prefix = "/https/" + "1234abcd" * 9
        raw_lb_url = (f"{OAUTH}/lb-auth/lbredirect?scheme=https&host={REGISTRAR_HOST}"
                      "&port=443&uri=/j_acegi_login.do?url=/&ticket=ticket-xyz")
        probe_lb_url = f"{OAUTH}/lb-auth/lbredirect?scheme=https&host={REGISTRAR_HOST}&port=443&uri=/"
        vpn_cookie_seen = []
        oauth_urls = []

        def handler(request):
            url = str(request.url)
            if url.startswith(OAUTH):
                oauth_urls.append(url)
            if url.endswith("/f/wlxt/index/course/student/"):
                return httpx.Response(200, text='<script>var XSLB = "研究生";</script><a href="?_csrf=tok123">x</a>')
            if "/b/wlxt/common/auth/gnt" in url:
                return httpx.Response(200, json="ticket-xyz")
            if url.startswith(f"https://{REGISTRAR_HOST}/j_acegi_login.do"):
                return httpx.Response(307, headers={"Location": raw_lb_url})
            if url == probe_lb_url:
                return httpx.Response(307, headers={"Location": f"{WEBVPN}{dynamic_prefix}/"})
            if url.startswith(f"{WEBVPN}{dynamic_prefix}/j_acegi_login.do"):
                vpn_cookie_seen.append(request.headers.get("cookie", ""))
                return httpx.Response(302, headers={"Location": f"{WEBVPN}{dynamic_prefix}/"})
            if url.startswith(f"{WEBVPN}{dynamic_prefix}/jxmh_out.do"):
                vpn_cookie_seen.append(request.headers.get("cookie", ""))
                params = request.url.params
                if params.get("sjtzb") == "true" or params.get("p_start_date") != f"{self.year}0101":
                    return httpx.Response(200, text="thuDaysCalendar([])")
                return httpx.Response(200, text=f'thuDaysCalendar([{{"fl":"上课","nq":"{self.year}-01-05","nr":"高级算法","kssj":"09:50"}}])')
            return httpx.Response(404)

        cookies = [{"name": "wengine_vpn_ticketwebvpn_tsinghua_edu_cn", "value": "vpn-ok",
                    "domain": "webvpn.tsinghua.edu.cn", "path": "/", "secure": True, "httpOnly": True, "expires": -1}]
        async with service_client("courses", cookies, "THUDaysTest/1", {}) as client:
            for transport in client._mounts.values():
                await transport.aclose()
            client._mounts.clear()
            client._transport = httpx.MockTransport(handler)
            # 未登记的 WebVPN 路径和非法 lbredirect 主机必须被请求钩子拒绝。
            with self.assertRaises(ServiceError):
                await client.get(f"{WEBVPN}/https/" + "deadbeef" * 8 + "/jxmh_out.do")
            with self.assertRaises(ServiceError):
                await client.get(f"{OAUTH}/lb-auth/lbredirect?scheme=https&host=evil.org&port=443&uri=/")
            report = await course_report(client, self.year)
        self.assertEqual(len(report["rows"]), 1)
        self.assertEqual(report["rows"][0]["name"], "高级算法")
        self.assertEqual(oauth_urls, [probe_lb_url])
        self.assertTrue(any("wengine_vpn_ticketwebvpn_tsinghua_edu_cn=vpn-ok" in c for c in vpn_cookie_seen))

    async def test_courses_webvpn_expiry_invalidates_native_and_browser_sessions(self):
        dynamic_prefix = "/https/" + "1234abcd" * 9
        raw_lb_url = (f"{OAUTH}/lb-auth/lbredirect?scheme=https&host={REGISTRAR_HOST}"
                      "&port=443&uri=/j_acegi_login.do?url=/&ticket=ticket-xyz")
        probe_lb_url = f"{OAUTH}/lb-auth/lbredirect?scheme=https&host={REGISTRAR_HOST}&port=443&uri=/"

        for case_name, vpn_response in (
            ("redirect_login", httpx.Response(302, headers={"Location": "/login"})),
            ("http_401", httpx.Response(401)),
            ("http_403", httpx.Response(403)),
        ):
            def handler(request, res=vpn_response):
                url = str(request.url)
                if url.endswith("/f/wlxt/index/course/student/"):
                    return httpx.Response(200, text='<script>var XSLB = "本科生";</script><a href="?_csrf=tok">x</a>')
                if "/b/wlxt/common/auth/gnt" in url:
                    return httpx.Response(200, json="ticket-xyz")
                if url.startswith(f"https://{REGISTRAR_HOST}/j_acegi_login.do"):
                    return httpx.Response(307, headers={"Location": raw_lb_url})
                if url == probe_lb_url:
                    return httpx.Response(307, headers={"Location": f"{WEBVPN}{dynamic_prefix}/"})
                if url.startswith(f"{WEBVPN}{dynamic_prefix}/j_acegi_login.do"):
                    return res
                return httpx.Response(404)

            with self.subTest(mode="native", case=case_name):
                session = CampusSession(native=self.server)
                session.login.signed_in = True
                client = service_client("courses", [], "THUDaysTest/1", {})
                for transport in client._mounts.values():
                    await transport.aclose()
                client._mounts.clear()
                client._transport = httpx.MockTransport(handler)
                session.clients["courses"] = client
                with self.assertRaises(LoginRequired) as caught:
                    await session.read("courses", self.start, self.end, None, lambda _: None)
                self.assertTrue(caught.exception.webvpn)
                self.assertNotIn("courses", session.clients)
                self.assertFalse(session.login.signed_in)
                self.assertTrue(session.login.webvpn_refresh)
                self.assertTrue(client.is_closed)

            with self.subTest(mode="browser", case=case_name):
                session = CampusSession(native=None)
                session.bound = True
                session.cookies = [
                    {"name": "sso", "value": "1", "domain": "id.tsinghua.edu.cn",
                     "path": "/", "secure": True, "httpOnly": True, "expires": -1},
                    {"name": "wengine_vpn_ticketwebvpn_tsinghua_edu_cn", "value": "stale",
                     "domain": "webvpn.tsinghua.edu.cn", "path": "/", "secure": True, "httpOnly": True, "expires": -1},
                    {"name": "oauth_sid", "value": "stale", "domain": "oauth.tsinghua.edu.cn",
                     "path": "/", "secure": True, "httpOnly": True, "expires": -1},
                ]
                client = service_client("courses", session.cookies, "THUDaysTest/1", {})
                for transport in client._mounts.values():
                    await transport.aclose()
                client._mounts.clear()
                client._transport = httpx.MockTransport(handler)
                session.clients["courses"] = client
                with self.assertRaises(LoginRequired) as caught:
                    await session.read("courses", self.start, self.end, None, lambda _: None)
                self.assertTrue(caught.exception.webvpn)
                self.assertTrue(session.webvpn_refresh)
                self.assertEqual([c["domain"] for c in session.cookies], ["id.tsinghua.edu.cn"])
                self.assertTrue(client.is_closed)

    @unittest.skipUnless(importlib.util.find_spec("playwright") is not None, "需要 playwright")
    async def test_browser_webvpn_refresh_clears_foreground_cookies_and_preserves_sso(self):
        import campus_session as cs

        cleared_domains = []
        login_calls = []

        class ContextStub:
            def __init__(self):
                # 模拟 Playwright 精确字符串比对，包含精确主机与带前导点号的 Domain Cookie。
                self.jar = [
                    {"name": "sso", "value": "1", "domain": "id.tsinghua.edu.cn",
                     "path": "/", "secure": True, "httpOnly": True, "expires": -1},
                    {"name": "host_vpn", "value": "stale", "domain": "webvpn.tsinghua.edu.cn",
                     "path": "/", "secure": True, "httpOnly": True, "expires": -1},
                    {"name": "dot_vpn", "value": "stale", "domain": ".webvpn.tsinghua.edu.cn",
                     "path": "/", "secure": True, "httpOnly": True, "expires": -1},
                    {"name": "host_oauth", "value": "stale", "domain": "oauth.tsinghua.edu.cn",
                     "path": "/", "secure": True, "httpOnly": True, "expires": -1},
                    {"name": "dot_oauth", "value": "stale", "domain": ".oauth.tsinghua.edu.cn",
                     "path": "/", "secure": True, "httpOnly": True, "expires": -1},
                ]

            async def clear_cookies(self, *, domain):
                cleared_domains.append(domain)
                self.jar = [c for c in self.jar if c["domain"] != domain]

            async def cookies(self):
                return [
                    *self.jar,
                    {"name": "wengine_vpn_ticketwebvpn_tsinghua_edu_cn", "value": "fresh",
                     "domain": ".webvpn.tsinghua.edu.cn", "path": "/", "secure": True, "httpOnly": True, "expires": -1},
                ]

        class FakeLogin:
            def __init__(self, ctx):
                self.context = ctx

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

        def fake_interactive_login(context, cookies, url, service, on_prompt, *, bound=False):
            login_calls.append((list(cookies), url, service, bound))
            return FakeLogin(context)

        session = CampusSession(native=None)
        session.bound = True
        session.webvpn_refresh = True
        session.cookies = [
            {"name": "sso", "value": "1", "domain": "id.tsinghua.edu.cn",
             "path": "/", "secure": True, "httpOnly": True, "expires": -1},
        ]
        ctx = ContextStub()
        original_login = cs.interactive_login
        cs.interactive_login = fake_interactive_login
        try:
            await session.authorize_browser("info", ctx, lambda _: None)
        finally:
            cs.interactive_login = original_login
        self.assertEqual(cleared_domains, [
            "webvpn.tsinghua.edu.cn", ".webvpn.tsinghua.edu.cn",
            "oauth.tsinghua.edu.cn", ".oauth.tsinghua.edu.cn",
        ])
        self.assertEqual([c["domain"] for c in ctx.jar], ["id.tsinghua.edu.cn"])
        self.assertEqual(len(login_calls), 1)
        self.assertEqual(login_calls[0][1], INFO)
        self.assertEqual(login_calls[0][2], "info")
        self.assertTrue(login_calls[0][3])
        self.assertEqual([c["domain"] for c in login_calls[0][0]], ["id.tsinghua.edu.cn"])
        self.assertFalse(session.webvpn_refresh)
        self.assertEqual({c["name"] for c in session.cookies}, {"sso", "wengine_vpn_ticketwebvpn_tsinghua_edu_cn"})

    async def test_needs_webvpn_and_lbredirect_resolver_handle_campus_and_off_campus(self):
        dynamic_prefix = "/https/" + "a1b2c3d4" * 8
        probe_url = f"{OAUTH}/lb-auth/lbredirect?scheme=https&host={INFO_HOST}&port=443&uri=/"
        requested = []

        # 校内直连（重定向至统一认证页）返回 False。
        def on_campus(request):
            requested.append(str(request.url))
            return httpx.Response(302, headers={"Location": "https://id.tsinghua.edu.cn/do/off/ui/auth/login/form/1"})

        async with httpx.AsyncClient(trust_env=False, transport=httpx.MockTransport(on_campus)) as client:
            self.assertFalse(await needs_webvpn(INFO, INFO_HOST, client=client))
        self.assertEqual(requested, [INFO])

        # 校外 307 至合法 lbredirect 返回 True；resolve_lbredirect_prefix 探测并返回当前动态前缀。
        requested.clear()

        def off_campus(request):
            url = str(request.url)
            requested.append(url)
            if url == INFO:
                return httpx.Response(307, headers={
                    "Location": f"{OAUTH}/lb-auth/lbredirect?scheme=https&host={INFO_HOST}&port=443&uri=/f/info/gxfw_fg/common/index?k=v"
                })
            if url == probe_url:
                return httpx.Response(307, headers={"Location": f"{WEBVPN}{dynamic_prefix}/"})
            return httpx.Response(404)

        async with httpx.AsyncClient(trust_env=False, transport=httpx.MockTransport(off_campus)) as client:
            self.assertTrue(await needs_webvpn(INFO, INFO_HOST, client=client))
            self.assertEqual(await resolve_lbredirect_prefix(client, INFO_HOST), dynamic_prefix)
        self.assertEqual(requested, [INFO, probe_url])

        # 入口主机不匹配、非法主机名或 lbredirect 返回非法目标时直接报错。
        async with httpx.AsyncClient(trust_env=False, transport=httpx.MockTransport(
            lambda request: httpx.Response(307, headers={"Location": "https://example.org/evil"})
        )) as client:
            with self.assertRaises(ServiceError):
                await needs_webvpn("https://info.tsinghua.edu.cn:8443/f/info", INFO_HOST, client=client)
            with self.assertRaises(ServiceError):
                await resolve_lbredirect_prefix(client, INFO_HOST)
            for bad_host in ("zhjw.cic.tsinghua.edu.cn?x=1", "zhjw.cic.tsinghua.edu.cn/x", "example.org"):
                with self.subTest(bad_host=bad_host), self.assertRaises(ServiceError):
                    await resolve_lbredirect_prefix(client, bad_host)

        # 无效代理或不支持的代理协议统一转换为 ServiceError，避免未捕获异常穿透桌面桥接。
        for env in ({"https_proxy": "http://127.0.0.1:invalid"}, {"https_proxy": "ftp://127.0.0.1:8080"}):
            with self.subTest(env=env), mock.patch.dict(os.environ, env, clear=True):
                with self.assertRaisesRegex(ServiceError, "代理"):
                    await needs_webvpn(INFO, INFO_HOST)
                with self.assertRaisesRegex(ServiceError, "代理"):
                    service_client("dining", [], "THUDaysTest/1", {})

    async def test_embedded_login_webvpn_refresh_clears_view_cookies_and_closes_policy_after_blank(self):
        events = []
        portal_url = WEBVPN + "/"

        class ViewStub:
            presented = False

            def __init__(self, policy):
                self.policy = policy
                self.cookie_calls = 0

            async def clear_cookies(self, hosts):
                events.append(("clear_cookies", tuple(hosts)))

            async def navigate(self, url):
                events.append(("navigate", url, self.policy(portal_url)))

            async def visible(self, host):
                pass

            async def evaluate(self, script):
                return {"state": "ready", "agent": "THUDaysTest/1"}

            async def cookies(self):
                self.cookie_calls += 1
                if self.cookie_calls == 1:
                    return [{"name": "sso", "value": "1", "domain": "id.tsinghua.edu.cn",
                             "path": "/", "secure": True, "httpOnly": True, "expires": -1}]
                return [{"name": "wengine_vpn_ticket", "value": "ok", "domain": "webvpn.tsinghua.edu.cn",
                         "path": "/", "secure": True, "httpOnly": True, "expires": -1}]

        login = EmbeddedLogin(self.server)
        login.view = ViewStub(login.policy)
        login.invalidate_webvpn()
        self.assertFalse(login.signed_in)
        self.assertTrue(login.webvpn_refresh)

        async def fake_needs_webvpn(entry, host):
            return True

        import embedded_auth as ea
        original_needs = ea.needs_webvpn
        ea.needs_webvpn = fake_needs_webvpn
        try:
            await login.authorize("info", bound=True)
        finally:
            ea.needs_webvpn = original_needs
        self.assertTrue(login.signed_in)
        self.assertFalse(login.webvpn_refresh)
        self.assertEqual(login.view.cookie_calls, 2)
        self.assertFalse(login.policy(portal_url))
        self.assertEqual(events[0], ("clear_cookies", ("webvpn.tsinghua.edu.cn", "oauth.tsinghua.edu.cn")))
        self.assertEqual(events[1], ("navigate", portal_url, True))
        self.assertEqual(events[-1], ("navigate", "about:blank", True))

    async def test_courses_calendar_replaces_webvpn_prefix_when_rotating_or_direct(self):
        prefix1 = "/https/" + "1111aaaa" * 8
        prefix2 = "/https/" + "2222bbbb" * 8
        probe_url = f"{OAUTH}/lb-auth/lbredirect?scheme=https&host={REGISTRAR_HOST}&port=443&uri=/"
        stage = {"mode": "vpn1"}

        def handler(request):
            url = str(request.url)
            if url.endswith("/f/wlxt/index/course/student/"):
                return httpx.Response(200, text='<script>var XSLB = "研究生";</script><a href="?_csrf=tok">x</a>')
            if "/b/wlxt/common/auth/gnt" in url:
                return httpx.Response(200, json="ticket-xyz")
            if url.startswith(f"https://{REGISTRAR_HOST}/j_acegi_login.do"):
                if stage["mode"] == "direct":
                    return httpx.Response(200, text="ok")
                return httpx.Response(307, headers={"Location": probe_url})
            if url == probe_url:
                active = prefix1 if stage["mode"] == "vpn1" else prefix2
                return httpx.Response(307, headers={"Location": f"{WEBVPN}{active}/"})
            if url.endswith("/j_acegi_login.do") or "/j_acegi_login.do?" in url:
                return httpx.Response(200, text="ok")
            if "/jxmh_out.do" in url:
                return httpx.Response(200, text="thuDaysCalendar([])")
            return httpx.Response(404)

        async with service_client("courses", [], "THUDaysTest/1", {}) as client:
            for transport in client._mounts.values():
                await transport.aclose()
            client._mounts.clear()
            client._transport = httpx.MockTransport(handler)
            await course_report(client, self.year)
            self.assertEqual(client._webvpn_prefixes, {prefix1})
            stage["mode"] = "vpn2"
            await course_report(client, self.year)
            self.assertEqual(client._webvpn_prefixes, {prefix2})
            stage["mode"] = "direct"
            await course_report(client, self.year)
            self.assertEqual(client._webvpn_prefixes, set())

    async def test_login_state_passes_webvpn_portal_flag(self):
        captured = []

        class HandleStub:
            async def json_value(self):
                return "ready"

        class PageStub:
            async def wait_for_function(self, script, *, arg, polling, timeout):
                captured.append((script, arg))
                return HandleStub()

        result = await login_state(PageStub(), "info", foreground=True, webvpn=True)
        self.assertEqual(result, "ready")
        self.assertTrue(captured[0][1]["useWebvpn"])
        self.assertEqual(captured[0][1]["webvpn"], WEBVPN)
        # 短路保护：READY/WEBVPN_READY 求值必须位于 atDest && document.body 判断之后。
        self.assertIn("if (atDest && document.body && (atWebvpn ?", captured[0][0])
        await login_state(PageStub(), "dining", foreground=True, webvpn=True)
        self.assertFalse(captured[1][1]["useWebvpn"])

    def test_check_watchdog_and_window_navigation_order(self):
        import faulthandler
        import io
        import threading

        original_stderr = sys.stderr
        try:
            for stream in (None, io.StringIO()):
                sys.stderr = stream
                self.assertFalse(_enable_check_watchdog("--check"))
            closed_file = io.StringIO()
            closed_file.close()
            sys.stderr = closed_file
            self.assertFalse(_enable_check_watchdog("--check"))
            work = Path(__file__).resolve().parent / ".thu-days" / "work"
            work.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=work) as folder:
                with open(Path(folder) / "stderr.log", "w+", encoding="utf-8") as handle:
                    sys.stderr = handle
                    try:
                        self.assertTrue(_enable_check_watchdog("--check"))
                    finally:
                        faulthandler.cancel_dump_traceback_later()
        finally:
            sys.stderr = original_stderr

        events = SimpleNamespace(
            loaded=threading.Event(),
            shown=threading.Event(),
            before_load=threading.Event(),
            _pywebviewready=threading.Event(),
        )
        events.shown.set()
        events.before_load.set()
        with self.assertRaises(RuntimeError) as full_err:
            wait_loaded(SimpleNamespace(events=events), "课程页", seconds=0.01)
        self.assertIn("before_load=True", str(full_err.exception))
        with self.assertRaises(RuntimeError) as sample_err:
            wait_loaded(SimpleNamespace(events=events), "样例报告页", seconds=0.01, check_before_load=False)
        self.assertNotIn("before_load", str(sample_err.exception))

        trace = []
        events.loaded.set()
        events._pywebviewready.set()

        class WindowRecorder:
            def __init__(self):
                self.events = events

            def load_url(self, url):
                trace.append(("load_url", url))
                self.events.loaded.clear()
                self.events.before_load.clear()
                self.events._pywebviewready.clear()
                self.events.before_load.set()
                self.events._pywebviewready.set()
                self.events.loaded.set()

            def run_js(self, script):
                assert self.events.before_load.is_set()
                trace.append(("run_js", script, self.events.loaded.is_set(), self.events._pywebviewready.is_set()))
                if ".example" in script:
                    self.events._pywebviewready.set()
                    self.events.loaded.set()

            def evaluate_js(self, script):
                assert self.events.loaded.is_set() and self.events._pywebviewready.is_set()
                trace.append(("evaluate_js", script))
                return True

        check_window(WindowRecorder(), "--check", True, "http://127.0.0.1:8000/")
        load_urls = [entry[1] for entry in trace if entry[0] == "load_url"]
        self.assertEqual(load_urls, [
            "http://127.0.0.1:8000/?module=courses",
            "http://127.0.0.1:8000/?module=dining",
        ])
        click_entry = [entry for entry in trace if entry[0] == "run_js" and ".example" in entry[1]]
        self.assertEqual(click_entry, [("run_js", "document.querySelector('.example').click()", False, False)])
        update_checks = [entry[1] for entry in trace if entry[0] == "evaluate_js" and "#updateVersion" in entry[1]]
        self.assertEqual(len(update_checks), 3)


if __name__ == "__main__":
    unittest.main()
