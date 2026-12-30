import asyncio
import concurrent.futures
import faulthandler
import importlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time

import uvicorn
import webview

from desktop import DesktopTab
from release_update import VERSION, appimage_path


class NativeServer(uvicorn.Server):
    def __init__(self, config, window, home, *, development=False, packaged=False, check=False):
        super().__init__(config)
        self.development = development
        self.packaged = packaged
        self.check = check
        self.window = window
        self.home = home
        self.ready = concurrent.futures.Future()
        self.stopping = threading.Event()
        self._cleanup_lock = threading.Lock()
        self._cleanup_started = False
        self._closed_loop = False
        self._destroy_after_cleanup = False
        self._allow_destroy = False
        self.cleanup = None

    async def main_loop(self):
        self.loop = asyncio.get_running_loop()
        self.tab = DesktopTab(None, self.home, native=self, packaged=self.packaged, check=self.check)
        try:
            await self.tab.start()
            self.ready.set_result(None)
            await super().main_loop()
        finally:
            with self._cleanup_lock:
                task = self.cleanup
                if task is None:
                    self._cleanup_started = True
            try:
                if task is None:
                    await self.tab.close()
                else:
                    await asyncio.wrap_future(task)
            finally:
                with self._cleanup_lock:
                    self._closed_loop = True
                    destroy = self._destroy_after_cleanup
                    self._destroy_after_cleanup = False
                if destroy:
                    self._finish_destroy()

    def _finish_destroy(self):
        self._allow_destroy = True
        if self.window is not None and not self.window.events.closed.is_set():
            self.window.destroy()

    def on_closing(self):
        if self._allow_destroy:
            return True
        self.close_window()
        return False

    def close_window(self):
        # WebKit 清理网站数据的回调依赖主线程，清理完成后再关闭原生窗口。
        self.stopping.set()
        with self._cleanup_lock:
            if self.cleanup is not None:
                task = None
                should_destroy = False
            elif self._closed_loop:
                task = None
                should_destroy = True
            elif self._cleanup_started:
                self._destroy_after_cleanup = True
                task = None
                should_destroy = False
            else:
                self._cleanup_started = True
                self.cleanup = asyncio.run_coroutine_threadsafe(self.tab.close(), self.loop)
                task = self.cleanup
                should_destroy = False
        if task is not None:
            task.add_done_callback(lambda future: self._finish_destroy())
        elif should_destroy:
            self._finish_destroy()
        return False

    def stop(self):
        self.stopping.set()
        self.should_exit = True

    async def auth(self, visible, host=""):
        if self.stopping.is_set():
            return
        value = "true" if visible else "false"
        script = f"""if (location.origin === {json.dumps(self.home.rstrip('/'))}) {{
            window.dispatchEvent(new CustomEvent('thu-auth-host', {{detail:{json.dumps(host)}}}));
            window.dispatchEvent(new CustomEvent('thu-auth', {{detail:{value}}}));
        }}"""
        await asyncio.to_thread(self.window.run_js, script)

    def desktop(self, action, params):
        rejected = False if action in ("Reset", "Cancel", "Finish") else {"error": "请从本应用窗口发起查询。"}
        if self.stopping.is_set():
            return rejected
        # 调用来源只取自系统窗口，页面脚本无权指定来源地址。
        source = self.window.get_current_url()
        if not source or not self.tab.local(source) or self.stopping.is_set():
            return rejected
        return asyncio.run_coroutine_threadsafe(self.dispatch(source, action, params), self.loop).result()

    async def dispatch(self, source, action, params):
        if action == "ReloadQueries" and self.development and not params and self.tab.local(source):
            if self.tab.active or self.tab.resetting:
                return {"error": "请先等待当前查询或账号切换完成。"}
            # 只在开发版更新查询模块，保留已授权的客户端和认证控件。
            for name in ("campus_imports", "campus_history", "campus_calendar", "library_seats",
                         "campus_sports", "card_transport", "campus_api"):
                importlib.reload(sys.modules[name])
            return {"success": True}
        if action == "Read" and len(params) == 3:
            return await self.tab.read(source, *params)
        if action == "Update" and len(params) == 1:
            return await self.tab.update(source, *params)
        if action == "Cancel" and not params:
            return self.tab.cancel(source)
        if action == "Reset" and not params:
            return await self.tab.reset(source)
        if action == "Finish" and not params:
            return await self.tab.finish(source)
        return {"error": "无法识别的操作。"}


def wait_for(window, condition, seconds=15):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if window.evaluate_js(f"Boolean({condition})"):
            return
        time.sleep(0.15)
    raise RuntimeError(f"窗口自检超时 {condition}")


def _enable_check_watchdog(check):
    stream = sys.stderr
    if stream is None or getattr(stream, "closed", False) or not hasattr(stream, "fileno"):
        return False
    try:
        fd = stream.fileno()
    except (io.UnsupportedOperation, OSError, ValueError):
        return False
    if not isinstance(fd, int) or fd < 0:
        return False
    faulthandler.dump_traceback_later(120 if check == "--check-auth" else 60, exit=True, file=stream)
    return True


def wait_loaded(window, stage, seconds=20, *, check_before_load=True):
    if not window.events.loaded.wait(seconds):
        detail = f"shown={window.events.shown.is_set()}"
        if check_before_load:
            detail += f", before_load={window.events.before_load.is_set()}"
        raise RuntimeError(f"本机窗口未加载完成（{stage}，{detail}）")


def check_window(window, mode, packaged, home):
    expected_version = json.dumps(f"当前版本 {VERSION}")
    wait_loaded(window, "首页")
    wait_for(window, "document.querySelector('#generate:not([hidden])') && "
                     "document.querySelector('#trust:not([hidden])')")
    if packaged:
        wait_for(window, "document.querySelector('#updates:not([hidden])') && "
                         f"document.querySelector('#updateVersion').textContent === {expected_version}")
        window.run_js("document.querySelector('#updateToggle').click()")
        wait_for(window, "document.querySelector('#updatePanel:not([hidden]) #updateCheck:enabled')")
        window.run_js("document.querySelector('#updateToggle').click()")
    if mode == "--check-auth":
        verify_hint = json.dumps("完成验证")
        window.run_js("document.getElementById('generate').click()")
        wait_for(window, "document.querySelector('#authBar:not([hidden])') && "
                         "document.getElementById('authHost').textContent === 'id.tsinghua.edu.cn' && "
                         f"document.getElementById('progress').textContent.includes({verify_hint})", 45)
        window.run_js("document.getElementById('cancelLogin').click()")
        wait_for(window, "document.getElementById('authBar').hidden && document.querySelector('#retry:not([hidden])')")
    window.load_url(f"{home}?module=courses")
    wait_loaded(window, "课程页")
    wait_for(window, "document.querySelector('#calendar:not([hidden])')")
    if packaged:
        wait_for(window, f"document.querySelector('#updateVersion')?.textContent === {expected_version}")
    window.load_url(f"{home}?module=dining")
    wait_loaded(window, "食堂页")
    wait_for(window, "document.querySelector('.example')")
    if packaged:
        wait_for(window, f"document.querySelector('#updateVersion')?.textContent === {expected_version}")
    window.events.loaded.clear()
    window.events._pywebviewready.clear()
    window.run_js("document.querySelector('.example').click()")
    wait_loaded(window, "样例报告页", check_before_load=False)
    wait_for(window, "document.querySelector('#content:not([hidden])')")


def run_native(config, listener, *, check=None, verify=None, development=False):
    if sys.platform == "darwin":
        gui = "cocoa"
    elif sys.platform == "win32":
        gui = "edgechromium"
    elif sys.platform == "linux":
        gui = "gtk"
    else:
        raise RuntimeError(f"当前系统 {sys.platform} 不支持桌面窗口。")
    root = Path(__file__).resolve().parent
    icon = None
    storage = None
    main_storage = None
    cleanup_storage = None
    prepare_overlay = None
    if sys.platform == "win32":
        from webview.platforms import winforms
        if winforms.renderer != "edgechromium":
            raise RuntimeError("请安装 Microsoft Edge WebView2 Runtime。")
        # 窗口由 pythonw.exe 创建，单独指定与启动器相同的图标。
        icon = str(root / "static" / "THU-Days.ico")
        if development:
            folder = root / ".thu-days" / "dev" / "WebView2"
            folder.mkdir(parents=True, exist_ok=True)
            storage = str(folder)
    elif sys.platform == "darwin" and not getattr(sys, "frozen", False):
        # 打包后的 macOS 应用由系统读取 Info.plist 中的图标。
        icon = str(root / "packaging" / "THU-Days.icns")
    elif sys.platform == "linux":
        from linux_env import ensure_linux_environment

        ensure_linux_environment()
        from embedded_linux import linux_cache_root, prepare_gtk_overlay, remove_storage_tree

        prepare_overlay = prepare_gtk_overlay
        cleanup_storage = remove_storage_tree
        for candidate in (root / "THU-Days.png", root / "packaging" / "linux" / "THU-Days.png"):
            if candidate.is_file():
                icon = str(candidate)
                break
        # Linux 主窗口使用每次独立创建的临时目录，既保留 WebStorage 又在退出后彻底删除。
        main_storage = Path(tempfile.mkdtemp(prefix="main-", dir=linux_cache_root()))
        storage = str(main_storage)
    home = f"http://{config.host}:{config.port}/"
    title = "THU-Days Dev · 保留学校登录" if development else "清华园里的一年 · THU-Days"
    window = webview.create_window(title, home, width=1180, height=820,
                                   min_size=(760, 560), background_color="#F4F0E9")
    if sys.platform == "linux":
        packaged = not development and getattr(sys, "frozen", False) and appimage_path() is not None
    else:
        packaged = not development and (getattr(sys, "frozen", False) or
                                         (sys.platform == "win32" and "THU_DAYS_LAUNCHER" in os.environ))
    server = NativeServer(config, window, home, development=development, packaged=packaged, check=bool(check))
    window.expose(server.desktop)
    if prepare_overlay is not None:
        window.events.before_show += lambda: prepare_overlay(window)
    if gui in ("cocoa", "gtk"):
        window.events.closing += server.on_closing
    window.events.closed += server.stop
    watchdog = False
    try:
        if check:
            watchdog = _enable_check_watchdog(check)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as workers:
            serving = workers.submit(server.run, sockets=[listener])
            try:
                done, _ = concurrent.futures.wait([server.ready, serving],
                                                  return_when=concurrent.futures.FIRST_COMPLETED)
                if serving in done:
                    serving.result()
                    raise RuntimeError("查询服务未能启动")
                server.ready.result()
                if check:
                    checking = workers.submit(check_window, window, check, packaged, home)
                    checking.add_done_callback(lambda future: server.close_window())
                if verify:
                    verification = workers.submit(verify, window, server)
                agent = "THUDaysDev/1 THUDaysDesktop/1" if development else "THUDaysDesktop/1"
                if packaged:
                    agent = "THUDaysRelease/1 " + agent
                webview.start(gui=gui, icon=icon, private_mode=storage is None, storage_path=storage,
                              user_agent=agent,
                              localization={"global.quitConfirmation": "确定退出吗？"})
                if check:
                    checking.result()
                if verify:
                    verification.result()
            finally:
                server.stop()
                serving.result()
    finally:
        try:
            if main_storage is not None and cleanup_storage is not None:
                cleanup_storage(main_storage)
        finally:
            if watchdog:
                faulthandler.cancel_dump_traceback_later()
