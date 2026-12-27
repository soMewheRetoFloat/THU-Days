import asyncio
import concurrent.futures
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time

if sys.platform == "linux":
    import gi

    from linux_env import select_webkit_versions

    _pair = select_webkit_versions()
    if _pair is None:
        raise RuntimeError("当前系统缺少 WebKit2GTK（4.1 或 4.0）与 libsoup 元数据。")
    _webkit_version, _soup_version = _pair
    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    gi.require_version("WebKit2", _webkit_version)
    gi.require_version("Soup", _soup_version)
    from gi.repository import Gdk, Gio, GLib, Gtk, WebKit2

from campus_http import CARD, LEARN, OAUTH, WEBVPN, LoginRequired, ServiceError, origin
from embedded_auth import SITES
from library_seats import BOOKINGS
from linux_env import host_subprocess_env
from school_auth import AUTH, external_auth_url, seat_callback


HTTP_BLOCK_RULES = json.dumps([
    {"trigger": {"url-filter": "^http://"}, "action": {"type": "block"}},
    {
        "trigger": {
            "url-filter": r"^http://seat\.lib\.tsinghua\.edu\.cn/api/id_tsinghua_callback\?",
            "resource-type": ["document"],
            "load-context": ["top-frame"],
        },
        "action": {"type": "ignore-previous-rules"},
    },
]).encode("utf-8")

FALLBACK_COOKIE_URIS = (
    *(site + "/" for site in sorted(SITES | {OAUTH, WEBVPN})),
    CARD + "/business/querySelfTradeList",
    BOOKINGS,
    LEARN + "/f/wlxt/index/course/student/",
    OAUTH + "/lb-auth/lbredirect",
    OAUTH + "/thu-oauth/callback",
    WEBVPN + "/login",
)


def open_external_browser(url):
    def launch():
        executable = shutil.which("xdg-open")
        if not executable:
            return
        try:
            subprocess.Popen(
                [executable, url],
                env=host_subprocess_env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            pass

    threading.Thread(target=launch, daemon=True).start()


def linux_cache_root():
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    base = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".cache"
    root = base / "thu-days-session"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


def remove_storage_tree(path, *, retries=20, delay=0.05):
    # WebKit2GTK 的 WebKitNetworkProcess 退出时可能短暂读写缓存目录，短暂重试以等待其释放。
    target = Path(path)
    for attempt in range(retries):
        if not target.exists():
            return
        try:
            shutil.rmtree(target)
            return
        except OSError:
            if attempt == retries - 1:
                raise
            time.sleep(delay)


def prepare_gtk_overlay(window):
    host = window.native
    child = host.get_child()
    if child is None:
        return
    if isinstance(child, Gtk.Overlay):
        window._thu_overlay = child
        inner = child.get_child()
        window._thu_main_view = inner.get_child() if isinstance(inner, Gtk.Bin) else inner
        return
    host.remove(child)
    overlay = Gtk.Overlay()
    overlay.add(child)
    host.add(overlay)
    window._thu_overlay = overlay
    window._thu_main_view = child.get_child() if isinstance(child, Gtk.Bin) else child


def cookie_record(cookie):
    domain = str(cookie.get_domain() or "")
    host = domain.lstrip(".").lower()
    if host != "tsinghua.edu.cn" and not host.endswith(".tsinghua.edu.cn"):
        return None
    exp = cookie.get_expires()
    if exp is None:
        expires = -1
    elif hasattr(exp, "to_unix"):
        expires = int(exp.to_unix())
    else:
        expires = int(exp.to_time_t())
    return {
        "name": str(cookie.get_name()),
        "value": str(cookie.get_value()),
        "domain": domain,
        "path": str(cookie.get_path() or "/"),
        "secure": bool(cookie.get_secure()),
        "httpOnly": bool(cookie.get_http_only()),
        "expires": expires,
    }


def _dedupe_cookies(items):
    seen = set()
    records = []
    for item in items:
        record = cookie_record(item)
        if record is None:
            continue
        key = (record["name"], record["domain"], record["path"])
        if key in seen:
            continue
        seen.add(key)
        records.append(record)
    return records


class LoginView:
    def __init__(self, window, allowed, *, persistent=False, forgetting=False, open_external=open_external_browser):
        self.window = window
        self.allowed = allowed
        self.open_external = open_external
        self.persistent = persistent
        self.forgetting = forgetting
        self.error = None
        self.view = None
        self.context = None
        self.data_manager = None
        self.overlay = None
        self.storage_dir = None
        self.closing = None
        self.closed = threading.Event()
        self.presented_origin = ""
        self.upgraded = False
        self.upgrade_cancelled = False
        self.external_cancelled = False
        self.finished = False
        self._cancellable = None
        self._signals = []

    @property
    def presented(self):
        return bool(self.presented_origin)

    def _closed(self):
        events = getattr(self.window, "events", None)
        return self.closed.is_set() or (events is not None and events.closed.is_set())

    async def _gtk(self, operation, *, closing=False):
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
                return False
            try:
                if self._closed():
                    if closing:
                        complete(None)
                    else:
                        complete(error=ServiceError("应用窗口已关闭，无法继续认证。"))
                else:
                    operation(complete)
            except Exception as error:
                complete(error=error)
            return False

        if self._closed():
            if closing:
                return None
            raise ServiceError("应用窗口已关闭，无法继续认证。")
        GLib.idle_add(run)
        waiter = asyncio.wrap_future(future)
        try:
            while not waiter.done() and not self._closed():
                await asyncio.wait([waiter], timeout=0.1)
            if waiter.done():
                return waiter.result()
        finally:
            waiter.cancel()
        if not closing:
            raise ServiceError("应用窗口已关闭，无法继续认证。")
        return None

    def _allocate_storage(self):
        if self.persistent:
            folder = Path(__file__).resolve().parent / ".thu-days" / "dev" / "webkitgtk-auth"
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            return folder
        return Path(tempfile.mkdtemp(prefix="auth-", dir=linux_cache_root()))

    def dismiss(self):
        if self.view is not None:
            self.view.hide()
        self.presented_origin = ""
        main_view = getattr(self.window, "_thu_main_view", None)
        if main_view is not None:
            main_view.grab_focus()

    def _connect(self, target, signal, handler):
        self._signals.append((target, target.connect(signal, handler)))

    def _handle_new_window(self, url, *, method="GET", user_gesture=True):
        if self.presented and method == "GET" and user_gesture:
            target = external_auth_url(url, new_window=True)
            if target:
                self.open_external(target)
        return "ignore"

    def _handle_navigation(self, url, *, method="GET", is_link=False, is_redirect=False):
        permitted = self.allowed(url)
        if self.presented:
            if is_link and url.lower().startswith(("mailto:", "tel:")):
                self.external_cancelled = True
                return "ignore"
            if method == "GET":
                external = external_auth_url(url, user_link=is_link and not is_redirect and not permitted)
                if external:
                    self.external_cancelled = True
                    self.open_external(external)
                    return "ignore"
        if not permitted:
            secure = seat_callback(url)
            if secure and method == "GET" and not self.upgraded and self.allowed(secure):
                self.upgraded = True
                self.upgrade_cancelled = True
                return ("upgrade", secure)
            self.dismiss()
            self.error = LoginRequired("学校登录页跳转到了未授权的地址，已停止登录。")
            return "ignore"
        self.external_cancelled = False
        return "use"

    def _handle_response(self, url, *, is_main_frame=True, mime_supported=True):
        if is_main_frame:
            if not self.allowed(url):
                self.dismiss()
                self.error = LoginRequired("学校登录页跳转到了未授权的地址，已停止登录。")
                return "ignore"
            if self.presented and origin(url) != self.presented_origin:
                self.dismiss()
            if not mime_supported:
                self.error = ServiceError("学校登录页没有返回可显示的网页。")
                return "ignore"
        return "use"

    def _handle_load_failed(self, *, network_cancelled=False, policy_interrupted=False, code=0):
        if network_cancelled:
            return True
        if policy_interrupted:
            if self.external_cancelled:
                self.external_cancelled = False
                return True
            if self.upgrade_cancelled:
                self.upgrade_cancelled = False
                return True
        if self.error is None:
            self.error = ServiceError(f"无法连接学校认证页，网络错误 {code}。")
        return True

    def _on_decide_policy(self, view, decision, decision_type):
        if decision_type == WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION:
            action = decision.get_navigation_action()
            request = action.get_request()
            uri = str(request.get_uri() or "")
            method = str(request.get_http_method() or "GET")
            self._handle_new_window(uri, method=method, user_gesture=bool(action.is_user_gesture()))
            decision.ignore()
            return True
        if decision_type == WebKit2.PolicyDecisionType.NAVIGATION_ACTION:
            action = decision.get_navigation_action()
            request = action.get_request()
            uri = str(request.get_uri() or "")
            method = str(request.get_http_method() or "GET")
            is_link = action.get_navigation_type() == WebKit2.NavigationType.LINK_CLICKED
            is_redirect = bool(action.is_redirect())
            verdict = self._handle_navigation(uri, method=method, is_link=is_link, is_redirect=is_redirect)
            if isinstance(verdict, tuple) and verdict[0] == "upgrade":
                secure = verdict[1]
                decision.ignore()

                def reload_https():
                    if self.view is not None and not self._closed() and self.error is None:
                        self.view.load_uri(secure)
                    return False

                GLib.idle_add(reload_https)
                return True
            if verdict == "ignore":
                decision.ignore()
            else:
                decision.use()
            return True
        if decision_type == WebKit2.PolicyDecisionType.RESPONSE:
            response = decision.get_response()
            uri = str(response.get_uri() or "")
            verdict = self._handle_response(
                uri,
                is_main_frame=bool(decision.is_main_frame_main_resource()),
                mime_supported=bool(decision.is_mime_type_supported()),
            )
            if verdict == "ignore":
                decision.ignore()
            else:
                decision.use()
            return True
        return False

    def _on_load_changed(self, view, event):
        uri = str(view.get_uri() or "")
        if event in (WebKit2.LoadEvent.STARTED, WebKit2.LoadEvent.REDIRECTED):
            self.finished = False
            if self.presented and uri and origin(uri) != self.presented_origin:
                self.dismiss()
        elif event == WebKit2.LoadEvent.FINISHED:
            self.finished = True

    def _on_load_failed(self, view, load_event, uri, error):
        network_cancelled = bool(error.matches(WebKit2.network_error_quark(), WebKit2.NetworkError.CANCELLED))
        policy_interrupted = bool(
            error.matches(WebKit2.policy_error_quark(), WebKit2.PolicyError.FRAME_LOAD_INTERRUPTED_BY_POLICY_CHANGE)
        )
        return self._handle_load_failed(
            network_cancelled=network_cancelled,
            policy_interrupted=policy_interrupted,
            code=error.code,
        )

    def _on_process_terminated(self, view, reason):
        self.dismiss()
        self.error = ServiceError("学校认证页已关闭，请重新登录。")

    @staticmethod
    def _on_download_started(context, download):
        download.cancel()

    def _can_finish_start(self):
        return not self._closed() and self.closing is None and self.context is not None

    @staticmethod
    def _eval_error(error):
        code = getattr(error, "code", None)
        if isinstance(code, int):
            return ServiceError(f"无法检查学校认证状态，WebKit2 错误 {code}。")
        return ServiceError("无法检查学校认证状态。")

    async def start(self):
        def create(done):
            if self._closed() or self.closing is not None:
                done()
                return
            self.storage_dir = self._allocate_storage()
            data_dir = self.storage_dir / "data"
            cache_dir = self.storage_dir / "cache"
            filter_dir = self.storage_dir / "filters"
            for folder in (data_dir, cache_dir, filter_dir):
                folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            # 统一登录需要普通浏览存储，退出或切换账号时按配置清理。
            self.data_manager = WebKit2.WebsiteDataManager(
                base_data_directory=str(data_dir),
                base_cache_directory=str(cache_dir),
            )
            self.context = WebKit2.WebContext.new_with_website_data_manager(self.data_manager)
            cookie_manager = self.data_manager.get_cookie_manager()
            cookie_manager.set_accept_policy(WebKit2.CookieAcceptPolicy.ALWAYS)
            if self.persistent:
                cookie_manager.set_persistent_storage(
                    str(data_dir / "cookies.sqlite"),
                    WebKit2.CookiePersistentStorage.SQLITE,
                )
            self._connect(self.context, "download-started", self._on_download_started)

            content_manager = WebKit2.UserContentManager.new()
            filter_store = WebKit2.UserContentFilterStore.new(str(filter_dir))
            self._cancellable = Gio.Cancellable.new()

            def finish_create(store, result, *_):
                if not self._can_finish_start():
                    done()
                    return
                try:
                    content_filter = store.save_finish(result)
                    if not self._can_finish_start():
                        done()
                        return
                    content_manager.add_filter(content_filter)
                    # 携带内容过滤器创建 WebView，在网络层阻断全部非座位回调的明文 HTTP 子资源。
                    self.view = WebKit2.WebView(
                        web_context=self.context,
                        user_content_manager=content_manager,
                    )
                    settings = self.view.get_settings()
                    settings.set_enable_javascript(True)
                    settings.set_enable_html5_local_storage(True)
                    settings.set_enable_html5_database(True)
                    settings.set_javascript_can_open_windows_automatically(False)
                    settings.set_enable_developer_extras(False)
                    settings.set_enable_write_console_messages_to_stdout(False)

                    self._connect(self.view, "decide-policy", self._on_decide_policy)
                    self._connect(self.view, "load-changed", self._on_load_changed)
                    self._connect(self.view, "load-failed", self._on_load_failed)
                    self._connect(self.view, "web-process-terminated", self._on_process_terminated)
                    self._connect(self.view, "context-menu", lambda *_: True)

                    prepare_gtk_overlay(self.window)
                    self.overlay = getattr(self.window, "_thu_overlay", None)
                    if self.overlay is None:
                        raise ServiceError("未能挂载 Linux 认证控件。")
                    self.view.set_no_show_all(True)
                    self.view.set_margin_top(56)
                    self.view.set_hexpand(True)
                    self.view.set_vexpand(True)
                    self.view.set_halign(Gtk.Align.FILL)
                    self.view.set_valign(Gtk.Align.FILL)
                    self.overlay.add_overlay(self.view)
                    self.view.hide()
                    done()
                except Exception as error:
                    done(error=error)

            filter_store.save("block-http", GLib.Bytes.new(HTTP_BLOCK_RULES), self._cancellable, finish_create)

        try:
            await self._gtk(create)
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
            self.upgrade_cancelled = False
            self.external_cancelled = False
            self.finished = False
            self.error = None
            self.view.load_uri(url)
            done()

        await self._gtk(load)

    async def visible(self, host):
        def display(done):
            current = str(self.view.get_uri() or "")
            expected = "https://" + host
            if (expected in AUTH and current and self.finished and not self.view.is_loading()
                    and origin(current) == expected):
                self.presented_origin = expected
                self.view.show()
                self.view.grab_focus()
            else:
                self.dismiss()
            done()

        await self._gtk(display)

    async def evaluate(self, script):
        def run_script(done):
            if self.error:
                raise self.error
            if self.view is None or self.view.is_loading() or not self.finished:
                done(None)
                return
            current = str(self.view.get_uri() or "")
            if not current:
                done(None)
                return
            if not self.allowed(current):
                raise LoginRequired("学校认证地址已变化。")

            def complete(view, result, *_):
                try:
                    value = view.evaluate_javascript_finish(result)
                except Exception as error:
                    if self.view is None or self.view.is_loading() or str(self.view.get_uri() or "") != current:
                        done(None)
                    else:
                        done(error=self._eval_error(error))
                    return
                if self.view is None or self.view.is_loading() or str(self.view.get_uri() or "") != current:
                    done(None)
                elif value is None or value.is_null() or value.is_undefined():
                    done(None)
                else:
                    done(str(value.to_string()))

            self.view.evaluate_javascript(
                "JSON.stringify((" + script + "))",
                -1,
                None,
                None,
                None,
                complete,
            )

        text = await self._gtk(run_script)
        return json.loads(text) if text is not None else None

    async def cookies(self):
        def read(done):
            manager = self.data_manager.get_cookie_manager()
            if hasattr(manager, "get_all_cookies"):
                def collect_all(source, result, *_):
                    try:
                        done(_dedupe_cookies(source.get_all_cookies_finish(result)))
                    except Exception as error:
                        done(error=error)

                manager.get_all_cookies(None, collect_all)
                return

            uris = list(FALLBACK_COOKIE_URIS)
            current = str(self.view.get_uri() or "") if self.view is not None else ""
            if current.startswith("https://") and current not in uris:
                uris.append(current)
            collected = []
            remaining = len(uris)

            def collect_one(source, result, *_):
                nonlocal remaining
                try:
                    collected.extend(source.get_cookies_finish(result))
                except Exception as error:
                    done(error=error)
                    return
                remaining -= 1
                if remaining == 0:
                    done(_dedupe_cookies(collected))

            for uri in uris:
                manager.get_cookies(uri, None, collect_one)

        return await self._gtk(read)

    async def clear_cookies(self, hosts):
        targets = {host.lstrip(".").lower() for host in hosts}

        def clear(done):
            manager = self.data_manager.get_cookie_manager()

            def remove_matched(items):
                matched = [
                    cookie for cookie in items
                    if str(cookie.get_domain() or "").lstrip(".").lower() in targets
                ]
                if not matched:
                    done()
                    return
                remaining = len(matched)

                def deleted(source, result, *_):
                    nonlocal remaining
                    try:
                        source.delete_cookie_finish(result)
                    except Exception as error:
                        done(error=error)
                        return
                    remaining -= 1
                    if remaining == 0:
                        done()

                for cookie in matched:
                    manager.delete_cookie(cookie, None, deleted)

            if hasattr(manager, "get_all_cookies"):
                def on_all(source, result, *_):
                    try:
                        remove_matched(source.get_all_cookies_finish(result))
                    except Exception as error:
                        done(error=error)

                manager.get_all_cookies(None, on_all)
                return

            uris = []
            for host in sorted(targets):
                base = f"https://{host}"
                uris.append(base + "/")
                if base == WEBVPN:
                    uris.append(WEBVPN + "/login")
                elif base == OAUTH:
                    uris.extend((OAUTH + "/lb-auth/lbredirect", OAUTH + "/thu-oauth/callback"))
            collected = []
            remaining = len(uris)
            if not remaining:
                done()
                return

            def on_one(source, result, *_):
                nonlocal remaining
                try:
                    collected.extend(source.get_cookies_finish(result))
                except Exception as error:
                    done(error=error)
                    return
                remaining -= 1
                if remaining == 0:
                    remove_matched(collected)

            for uri in uris:
                manager.get_cookies(uri, None, on_one)

        await self._gtk(clear)

    async def _release(self, forget):
        clear = forget or not self.persistent

        def dispose(done):
            if self._cancellable is not None:
                self._cancellable.cancel()
                self._cancellable = None
            for target, handler_id in self._signals:
                target.disconnect(handler_id)
            self._signals.clear()
            if self.view is not None:
                self.view.stop_loading()
                self.dismiss()
                if self.overlay is not None:
                    self.overlay.remove(self.view)
                self.view.destroy()
                self.view = None
            self.overlay = None
            self.context = None
            manager = self.data_manager
            self.data_manager = None
            if manager is None or not clear:
                done()
                return

            def cleared(source, result, *_):
                try:
                    source.clear_finish(result)
                    done()
                except Exception as error:
                    done(error=error)

            manager.clear(WebKit2.WebsiteDataTypes.ALL, 0, None, cleared)

        try:
            if not self._closed():
                await self._gtk(dispose, closing=True)
        finally:
            self.closed.set()
            storage_dir = self.storage_dir
            self.storage_dir = None
            if clear and storage_dir is not None and storage_dir.exists():
                remove_storage_tree(storage_dir)

    async def close(self, *, forget=False):
        if self.closing is None:
            self.forgetting = forget or self.forgetting
            self.closing = asyncio.create_task(self._release(self.forgetting))
        elif self.persistent and forget and not self.forgetting:
            raise ServiceError("认证控件已关闭，无法清除开发版的学校登录状态。")
        await asyncio.shield(self.closing)
