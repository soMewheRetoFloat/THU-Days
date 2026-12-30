import argparse
import errno
import os
import socket
import sys

import uvicorn

HOST = "127.0.0.1"
PORT = 8000


async def school_browser(playwright, folder, *, headless=False, desktop=False, packaged=False):
    channel = None if os.environ.get("PLAYWRIGHT_BROWSERS_PATH") else "chrome"
    ignore = ["--password-store=basic", "--use-mock-keychain"]
    if packaged:
        ignore.append("about:blank")
    return await playwright.chromium.launch_persistent_context(
        user_data_dir=folder, no_viewport=True,
        channel="chromium" if headless and (not desktop or not channel) else channel, headless=headless,
        args=["--app=about:blank"] if packaged else [], ignore_default_args=ignore,
        chromium_sandbox=True,
    )


class BrowserServer(uvicorn.Server):
    check = False
    packaged = False

    def stop(self, *_):
        self.should_exit = True

    async def main_loop(self):
        from desktop import DesktopTab
        from playwright.async_api import async_playwright

        url = f"http://{self.config.host}:{self.config.port}/"
        async with async_playwright() as playwright:
            # 每个窗口使用独立的临时目录，正常关闭时由 Playwright 清理。
            context = await school_browser(playwright, "",
                                           headless=self.check and not self.packaged, packaged=self.packaged)
            async with context:
                context.on("close", self.stop)
                page = context.pages[0]
                page.on("close", self.stop)
                tab = DesktopTab(page, url, playwright=playwright, packaged=self.packaged, check=self.check)
                try:
                    await tab.start()
                    if self.check:
                        page.set_default_timeout(8000)
                        await page.get_by_role("heading", name="清华园里的一年").wait_for()
                        await page.locator("#generate").wait_for()
                        await page.locator("#forget").wait_for()
                        if self.packaged:
                            await page.locator("#updateToggle").click()
                            await page.locator("#updateVersion").filter(has_text="当前版本").wait_for()
                            await page.locator("#updateToggle").click()
                        await page.get_by_role("link", name="课程", exact=True).click()
                        await page.locator("#calendar").wait_for()
                        await page.get_by_role("link", name="食堂", exact=True).click()
                        await page.locator(".example").click()
                        await page.locator("#content").wait_for()
                        await page.close()
                        if not self.should_exit:
                            raise RuntimeError("关闭主窗口后服务仍在运行")
                    await super().main_loop()
                finally:
                    await tab.close()


def local_listener():
    try:
        return socket.create_server((HOST, PORT))
    except OSError as exc:
        if exc.errno != errno.EADDRINUSE:
            raise
        return socket.create_server((HOST, 0))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--open", action="store_true", help="打开年度总结窗口")
    parser.add_argument("--dev", action="store_true", help="使用开发版独立配置，重启后复用学校允许保留的登录状态")
    args = parser.parse_args()
    if args.dev and sys.platform not in ("darwin", "win32", "linux"):
        parser.error("开发版登录配置需要 macOS、Windows 或 Linux。")
    if args.open or args.dev:
        with local_listener() as listener:
            config = uvicorn.Config("app:app", host=HOST, port=listener.getsockname()[1], access_log=False)
            if sys.platform in ("darwin", "win32", "linux"):
                from native_window import run_native
                run_native(config, listener, development=args.dev)
            else:
                BrowserServer(config).run(sockets=[listener])
    else:
        uvicorn.run("app:app", host=HOST, port=PORT, reload=True, access_log=False)
