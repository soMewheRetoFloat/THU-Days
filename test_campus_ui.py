import asyncio
import json
from tempfile import TemporaryDirectory
from datetime import date
from pathlib import Path
import unittest

import recurring_ical_events
import uvicorn
from playwright.async_api import Error as PlaywrightError, async_playwright, expect

from app import app, dining_report
from campus_http import LoginRequired, check_login_page
from desktop import DesktopTab
from run import school_browser
from school_auth import authorize_service, login_window


class CampusUI(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
        self.task = asyncio.create_task(self.server.serve())
        self.addAsyncCleanup(self.stop)
        while not self.server.started:
            if self.task.done():
                await self.task
                self.fail("本机服务未启动")
            await asyncio.sleep(0.01)
        self.home = f"http://127.0.0.1:{self.server.servers[0].sockets[0].getsockname()[1]}/"
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        self.pw = pw
        scratch = Path(__file__).parent / ".thu-days" / "work"
        scratch.mkdir(exist_ok=True, parents=True)
        self.profile = self.enterContext(TemporaryDirectory(dir=scratch))
        context = await school_browser(pw, self.profile, headless=True)
        self.addAsyncCleanup(context.close)
        self.page = context.pages[0]
        self.page.set_default_timeout(5000)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        tab = DesktopTab(self.page, self.home, playwright=pw)
        self.addAsyncCleanup(tab.close)
        await tab.start()
        self.tab = tab

    async def stop(self):
        self.server.should_exit = True
        await self.task

    async def asyncTearDown(self):
        self.assertEqual(self.errors, [])

    async def visit(self, name):
        nav = self.page.get_by_role("navigation", name="校园年度总结")
        await nav.get_by_role("link", name=name, exact=True).click()
        await expect(nav.locator('[aria-current="page"]')).to_have_text(name)

    async def check_sign_in(self, tab):
        await tab.wait_for_url("https://id.tsinghua.edu.cn/**", wait_until="domcontentloaded", timeout=30000)
        await expect(tab.get_by_text("统一登录", exact=False).filter(visible=True).first).to_be_visible(timeout=15000)
        await expect(tab.get_by_role("checkbox").filter(visible=True)).to_be_checked(timeout=5000)

    async def test_navigation(self):
        page = self.page
        now = date.today().year
        picker = page.locator("#year")
        await expect(picker).to_have_value(str(now))
        await page.set_viewport_size({"width": 375, "height": 850})
        for title in ("总览", "课程", "运动", "借阅", "食堂", "自习"):
            await self.visit(title)
            self.assertTrue(await page.evaluate("document.documentElement.scrollWidth <= innerWidth"), title)
            if title in ("食堂", "自习"):
                await picker.select_option(str(now - 2))
                await expect(page.locator('[name="start_date"]')).to_have_value(f"{now-2}-01-01")
                await expect(page.locator('[name="end_date"]')).to_have_value(f"{now-2}-12-31")
                await page.locator(".example").click()
                await expect(page.locator(".sample-return")).to_be_visible()
                await expect(page.locator("#content" if title == "食堂" else ".layout")).to_be_visible()
        await self.visit("总览")
        await expect(picker).to_have_value(str(now - 2))
        await expect(page.locator("#months")).to_be_hidden()
        await self.visit("食堂")
        await page.locator('[name="start_date"]').fill(f"{now-2}-03-01")
        await expect(picker).to_have_value("custom")
        await self.visit("自习")
        await expect(page.locator('[name="start_date"]')).to_have_value(f"{now-2}-03-01")

    async def test_login_refuses_plain_http(self):
        async with login_window(self.tab.context, [], background=False) as page:
            with self.assertRaisesRegex(PlaywrightError, "ERR_BLOCKED_BY_CLIENT"):
                await page.goto(self.home)

    async def test_calendar(self):
        page = self.page
        await self.visit("课程")
        await expect(page.locator("#calendar")).to_be_visible()
        path = Path(recurring_ical_events.__file__).parent / "test/calendars/machbar_16_feb_2019.ics"
        await page.locator("#year").select_option("2019")
        await expect(page.locator("[data-year]")).to_have_text("2019")
        await page.locator("#file").set_input_files(path)
        await expect(page.locator("#notice")).to_contain_text("已添加")
        self.assertGreater(await page.locator(".record").count(), 0)
        await page.locator("#file").set_input_files(path)
        await expect(page.locator("#notice")).to_contain_text("已经添加过")
        await self.visit("总览")
        await expect(page.locator("#months")).to_be_visible()
        await expect(page.locator("#bars button")).to_have_count(12)
        await page.locator("#bars button:enabled").last.click()
        await page.locator("#monthDays button").last.click()
        await expect(page.locator("#moments")).to_contain_text("课程")
        await page.locator("#year").select_option(str(date.today().year))
        await expect(page.locator("#months")).to_be_hidden()
        await page.locator("#year").select_option("2019")
        await expect(page.locator("#months")).to_be_visible()
        page.once("dialog", lambda dialog: dialog.accept())
        await page.locator("#forget").click()
        await expect(page.locator("#year")).to_have_value(str(date.today().year))
        await expect(page.locator("#months")).to_be_hidden()

    async def test_annual_controls(self):
        page = self.page
        await expect(page.locator("#generate")).to_be_visible()
        await expect(page.locator("#forget")).to_be_visible()
        await expect(page.locator("#annual")).to_be_hidden()
        await expect(page.locator("#trust")).to_contain_text("清华统一认证")
        await expect(page.locator("#chromeChoice")).to_have_count(0)
        self.assertEqual(await page.evaluate("typeof window.thuDaysChrome"), "undefined")
        for title, control in (("运动", "#venues"), ("借阅", "#borrow"), ("课程", "#calendar")):
            await self.visit(title)
            await expect(page.locator(control)).to_be_visible()
            await expect(page.locator(".sources a")).to_be_hidden()
        result = await page.evaluate("thuDaysRead('books','2025-01-01','2025-12-31')")
        self.assertIn("error", result)
        await self.visit("总览")
        result = await page.evaluate("thuDaysRead('info', '2025-01-01','2025-10-01')")
        self.assertIn("error", result)
        self.assertEqual(self.tab.context.pages, [page])

    async def test_static_pages_require_desktop_for_queries(self):
        page = await self.page.context.new_page()
        self.addAsyncCleanup(page.close)
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        await page.goto(self.home)
        await expect(page.locator("#generate")).to_be_hidden()
        await expect(page.locator("#opening")).to_contain_text("桌面版")
        for service in ("dining", "library"):
            await page.goto(self.home + "?module=" + service)
            await expect(page.locator("#query button")).to_be_disabled()
            await expect(page.locator("#status")).to_contain_text("桌面版")
            await expect(page.locator(".example")).to_be_visible()
        for service in ("courses", "sports", "books"):
            await page.goto(self.home + "?module=" + service)
            await expect(page.locator(".sources .action")).to_be_hidden()
            await expect(page.locator("#notice")).to_contain_text("桌面版")
            await expect(page.locator("#chooseFile")).to_be_visible()

    async def test_expired_year_pauses_before_authentication(self):
        page = self.page
        await page.evaluate("year => reportSession.chooseYear(year)", date.today().year - 10)
        await page.reload()
        await page.locator("#generate").click()
        await expect(page.locator("#annualTitle")).to_contain_text("暂停")
        await expect(page.locator("#failures")).to_contain_text("年份")
        await expect(page.locator("#retry")).to_be_visible()
        await expect(page.locator("#skip")).to_be_hidden()
        await expect(page.locator("#steps li[data-state=pending]")).to_have_count(5)
        await expect(page.locator("#year")).to_be_enabled()
        await page.reload()
        await expect(page.locator("#failures")).to_contain_text("年份")
        await page.locator("#year").select_option(str(date.today().year))
        await expect(page.locator("#annual")).to_be_hidden()
        self.assertEqual(self.tab.context.pages, [page])

    async def test_service_requires_personal_verification(self):
        # 无学校会话时，真实的座位系统要求本人登录。后台页只处理授权跳转。
        main = self.page
        async with login_window(None, [], background=True) as background:
            self.assertIsNot(background.context, main.context)
            await main.evaluate("""() => {
                window.verificationEvents = [];
                window.addEventListener('thu-auth', e => window.verificationEvents.push(e.detail));
            }""")
            async with main.context.expect_page(timeout=45000) as opening:
                task = asyncio.create_task(
                    authorize_service(background, "library", main.context, self.tab.auth))
            try:
                prompt = await opening.value
                await self.check_sign_in(prompt)
                with self.assertRaises(LoginRequired):
                    check_login_page(await prompt.content())
                await main.wait_for_function("verificationEvents[0] === true")
                self.assertEqual(main.context.pages, [main, prompt])
                self.assertEqual(background.context.pages, [background])
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertEqual(await main.evaluate("verificationEvents"), [True, False])
            self.assertEqual(main.context.pages, [main])
        self.assertTrue(background.is_closed())

    async def test_existing_reports_cannot_start_another_account_login(self):
        main = self.page
        async with login_window(None, [], background=True) as background:
            with self.assertRaisesRegex(LoginRequired, "切换账号"):
                await authorize_service(background, "library", main.context, self.tab.auth, bound=True)
        self.assertEqual(main.context.pages, [main])

    async def test_report_scope_change_clears_previous_years(self):
        page = self.page
        await page.evaluate("scope => reportSession.bind(scope)", self.tab.scope)
        await self.visit("课程")
        await page.locator("#year").select_option("2019")
        path = Path(recurring_ical_events.__file__).parent / "test/calendars/machbar_16_feb_2019.ics"
        await page.locator("#file").set_input_files(path)
        await expect(page.locator("#notice")).to_contain_text("已添加")
        self.assertFalse(await page.evaluate("scope => reportSession.bind(scope)", self.tab.scope))
        self.assertTrue(await page.evaluate("!!reportSession.read('courses')"))
        self.assertTrue(await page.evaluate("thuDaysReset()"))
        self.assertTrue(await page.evaluate("scope => reportSession.bind(scope)", self.tab.scope))
        self.assertIsNone(await page.evaluate("reportSession.read('courses')"))
        self.assertEqual(await page.evaluate("reportSession.year"), 2019)

    async def test_school_login_and_cancel(self):
        page = self.page
        async with page.context.expect_page() as opening:
            await page.locator("#generate").click()
        school = await opening.value
        self.assertEqual(school.context, page.context)
        await self.check_sign_in(school)
        await expect(page.locator("#progress")).to_contain_text("完成验证")
        await expect(page.locator("#school")).to_have_count(0)
        await expect(page.locator("#annualMeter")).to_be_visible()
        await expect(page.locator("#progressCount")).to_contain_text("0")
        self.assertEqual(page.context.pages, [page, school])
        choice = school.locator('input[name="singleLogin"]:visible')
        await choice.uncheck()
        await asyncio.sleep(0.7)
        await expect(choice).not_to_be_checked()
        await expect(page.locator("#steps li[data-state=active]")).to_contain_text("统一登录")
        await page.locator("#stop").click()
        await expect(page.locator("#retry")).to_be_visible()
        await expect(page.locator("#skip")).to_be_hidden()
        await expect(page.locator("#stop")).to_be_hidden()
        self.assertTrue(school.is_closed())
        async with page.context.expect_page() as opening:
            await page.locator("#retry").click()
        second = await opening.value
        self.assertEqual(second.context, page.context)
        await self.check_sign_in(second)
        await second.close()
        await expect(page.locator("#retry")).to_be_visible()
        await expect(page.locator("#progress")).to_contain_text("保留")
        self.assertEqual(self.tab.context.pages, [page])

    async def test_regeneration_keeps_imported_calendar(self):
        page = self.page
        await self.visit("课程")
        await page.locator("#year").select_option("2019")
        path = Path(recurring_ical_events.__file__).parent / "test/calendars/machbar_16_feb_2019.ics"
        await page.locator("#file").set_input_files(path)
        await expect(page.locator("#notice")).to_contain_text("已添加")
        await self.visit("总览")
        chapters = page.locator("#chapters strong")
        before = await chapters.all_text_contents()
        async with page.context.expect_page() as opening:
            await page.locator("#generate").click()
        await self.check_sign_in(await opening.value)
        await page.locator("#stop").click()
        await expect(page.locator("#retry")).to_be_visible()
        await expect(chapters).to_have_text(before)
        await expect(page.locator("#bars button")).to_have_count(12)
        await page.reload()
        await expect(chapters).to_have_text(before)
        await expect(page.locator("#retry")).to_be_visible()

    async def test_annual_and_custom_storage_after_stop(self):
        # 用仓库随附的流水直接验证报告保存、清除和导航，独立于本人账号查询。
        records = json.loads(Path(__file__).with_name("sample_dining.json").read_bytes())
        dates = sorted(row["txdate"][:10] for row in records)
        year = dates[0][:4]
        annual = dining_report(records, year + "-01-01", year + "-12-31")
        custom = dining_report([row for row in records if row["txdate"][:10] == dates[0]], dates[0], dates[0])
        self.assertGreater(annual["count"], custom["count"])
        self.assertGreater(custom["count"], 0)
        page = self.page
        await page.locator("#year").select_option(year)
        await expect(page.locator("[data-year]")).to_have_text(year)
        for report in [annual, custom]:
            await page.evaluate("report => reportSession.save(report, 'dining')", report)
        await page.reload()
        entry = page.locator("#chapters a").first
        await expect(entry).to_have_attribute("href", "/report")
        await expect(entry.locator("strong")).to_have_text(f"{annual['count']} 笔")
        async with page.context.expect_page() as opened:
            await page.locator("#generate").click()
        await self.check_sign_in(await opened.value)
        await page.locator("#stop").click()
        await expect(page.locator("#retry")).to_be_visible()
        await expect(page.locator("#months")).to_be_hidden()
        await expect(entry).to_have_attribute("href", "/report?range=custom")
        await page.reload()
        self.assertIsNone(await page.evaluate("reportSession.read('dining')"))
        self.assertEqual(await page.evaluate("reportSession.read('dining',true)"), custom)
        await entry.click()
        await expect(page.locator("#period")).to_contain_text("自选时段")

    async def test_individual_queries_share_browser(self):
        page = self.page
        for title, control in (("食堂", "#query .primary"), ("自习", "#query .primary"),
                               ("课程", "#calendar"), ("运动", "#venues"), ("借阅", "#borrow")):
            await self.visit(title)
            print("核对统一登录选项", title, flush=True)
            async with self.tab.context.expect_page() as opening:
                await page.locator(control).click()
            school = await opening.value
            self.assertEqual(school.context, self.tab.context)
            await self.check_sign_in(school)
            await school.close()
            await expect(page.locator("#year")).to_be_enabled()
            await expect(page.locator("#status, #notice")).to_contain_text("关闭")
            self.assertEqual(self.tab.context.pages, [page])

    async def test_profile_reopen(self):
        # 关闭再启动同一个独立资料目录，不触碰用户正在使用的浏览器。
        await self.tab.close()
        await self.page.context.close()
        context = await school_browser(self.pw, self.profile, headless=True)
        self.addAsyncCleanup(context.close)
        page = context.pages[0]
        tab = DesktopTab(page, self.home)
        self.addAsyncCleanup(tab.close)
        await tab.start()
        await expect(page.locator("#generate")).to_be_visible()
        await expect(page.locator("#months")).to_be_hidden()
