import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parent
EXT_DIR = ROOT / "dist" / "thu-days-extension-chromium"
FIREFOX_DIR = ROOT / "dist" / "thu-days-extension-firefox"
WORK_DIR = ROOT / ".thu-days" / "work"


class ExtensionEndToEndTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        subprocess.run([sys.executable, "-B", str(ROOT / "extension" / "build.py")], cwd=ROOT, check=True)
        if not (EXT_DIR / "manifest.json").is_file():
            raise RuntimeError("扩展构建目录缺少 manifest.json")

    async def test_chromium_extension_loads_renders_imports_and_resets(self):
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=WORK_DIR, prefix="ext-e2e-") as profile_dir:
            sample_ics = Path(profile_dir) / "courses.ics"
            sample_ics.write_text(
                "\r\n".join([
                    "BEGIN:VCALENDAR",
                    "VERSION:2.0",
                    "BEGIN:VEVENT",
                    "UID:e2e-course@thu",
                    "DTSTART:20260302T080000",
                    "DTEND:20260302T093500",
                    "SUMMARY:计算机网络",
                    "RRULE:FREQ=WEEKLY;COUNT=2",
                    "END:VEVENT",
                    "END:VCALENDAR",
                ]),
                encoding="utf-8",
            )
            sample_xlsx = Path(profile_dir) / "books.xlsx"
            wb = Workbook()
            ws = wb.active
            ws.append(["借阅日期", "书名"])
            ws.append(["2026-04-05", 1984])
            wb.save(sample_xlsx)

            async with async_playwright() as playwright:
                context = await playwright.chromium.launch_persistent_context(
                    user_data_dir=profile_dir,
                    headless=True,
                    channel="chromium",
                    args=[
                        f"--disable-extensions-except={EXT_DIR}",
                        f"--load-extension={EXT_DIR}",
                    ],
                )
                try:
                    workers = context.service_workers
                    worker = workers[0] if workers else await context.wait_for_event("serviceworker", timeout=15000)
                    ext_id = worker.url.split("/")[2]
                    base = f"chrome-extension://{ext_id}"

                    page = await context.new_page()
                    errors = []
                    page.on("pageerror", lambda err: errors.append(f"pageerror: {err}"))
                    page.on(
                        "console",
                        lambda msg: errors.append(f"console.{msg.type}: {msg.text}")
                        if msg.type == "error" else None,
                    )

                    # 1. 打开总览页，验证扩展桥接与基础控件就绪且无报错。
                    await page.goto(f"{base}/overview.html", wait_until="networkidle")
                    self.assertTrue(await page.evaluate("window.thuDaysExtension === true"))
                    self.assertTrue(await page.evaluate("typeof window.thuDaysRead === 'function'"))
                    await page.locator("#generate").wait_for(state="visible", timeout=5000)
                    await page.locator("#trust").wait_for(state="visible", timeout=5000)
                    await page.locator("#forget").wait_for(state="visible", timeout=5000)
                    self.assertTrue(await page.locator("#updates").is_hidden())
                    self.assertIn("浏览器扩展", await page.locator("#privacy").inner_text())

                    # 2. 验证更新日志弹窗在扩展页内可正常读取 changelog.json 并关闭。
                    await page.locator("[data-open-changelog]").click()
                    await page.locator("#changelogModal[open]").wait_for(state="visible", timeout=5000)
                    await page.locator("#changelogDone").click()
                    await page.locator("#changelogModal[open]").wait_for(state="hidden", timeout=5000)

                    # 3. 验证食堂样例页（含宿舍消费切换）与自习样例页正常渲染。
                    await page.goto(f"{base}/dining.html", wait_until="networkidle")
                    await page.locator(".example").click()
                    await page.wait_for_url(f"{base}/report-example.html", timeout=5000)
                    await page.locator("#content").wait_for(state="visible", timeout=5000)
                    await page.locator('#ledgerSwitch [data-ledger="dorm"]').click()
                    await page.locator('#ledgerSwitch [data-ledger="dorm"][aria-pressed="true"]').wait_for(timeout=5000)

                    await page.goto(f"{base}/library-query.html", wait_until="networkidle")
                    await page.locator(".example").click()
                    await page.wait_for_url(f"{base}/library-example.html", timeout=5000)
                    await page.locator(".layout").wait_for(state="visible", timeout=5000)

                    # 4. 验证扩展本地 ICS 导入与总览联动。
                    await page.goto(f"{base}/courses.html", wait_until="networkidle")
                    await page.locator("#calendar").wait_for(state="visible", timeout=5000)
                    await page.locator("#file").set_input_files(str(sample_ics))
                    await page.locator("#entries .record").first.wait_for(state="visible", timeout=10000)
                    self.assertIn("计算机网络", await page.locator("#entries").inner_text())

                    # 5. 验证扩展本地 XLSX 导入。
                    await page.goto(f"{base}/books.html", wait_until="networkidle")
                    await page.locator("#borrow").wait_for(state="visible", timeout=5000)
                    await page.locator("#file").set_input_files(str(sample_xlsx))
                    await page.locator("#entries .record").first.wait_for(state="visible", timeout=10000)
                    self.assertIn("1984", await page.locator("#entries").inner_text())

                    # 6. 验证后台参数校验拦截非法查询与切换账号重置正常返回。
                    bad_read = await page.evaluate("window.thuDaysRead('dining', '2026-05-01', '2026-04-01')")
                    self.assertIn("error", bad_read)
                    await page.goto(f"{base}/overview.html", wait_until="networkidle")
                    self.assertIn("计算机网络", await page.locator("#chapters").inner_text() + await page.locator("#opening").inner_text() + await page.evaluate("sessionStorage.getItem('thu-report:2026:courses')"))
                    reset_ok = await page.evaluate("window.thuDaysReset()")
                    self.assertTrue(reset_ok)

                    # 7. 验证真实 Chromium 中已注册 6 条带 initiatorDomains 与 ^ 路径边界的 DNR 会话规则。
                    rules = await worker.evaluate("chrome.declarativeNetRequest.getSessionRules()")
                    self.assertEqual(len(rules), 6)
                    for rule in rules:
                        self.assertEqual(rule["condition"]["initiatorDomains"], [ext_id])
                        self.assertEqual(rule["condition"]["tabIds"], [-1])
                        self.assertTrue(rule["condition"]["urlFilter"].endswith("^"))

                    firefox_manifest = json.loads((FIREFOX_DIR / "manifest.json").read_text(encoding="utf-8"))
                    self.assertEqual(
                        firefox_manifest["browser_specific_settings"]["gecko"]["strict_min_version"],
                        "127.0",
                    )

                    self.assertEqual(errors, [], f"扩展页面出现控制台或运行错误: {errors}")
                finally:
                    await context.close()


if __name__ == "__main__":
    unittest.main()
