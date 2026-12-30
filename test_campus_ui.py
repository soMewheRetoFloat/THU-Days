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
from school_auth import ACCOUNT_FORM, INTERACTION, SELECT_LOGIN, authorize_service, login_window


LAYOUT_WIDTHS = (1180, 921, 920, 850, 681, 680, 480, 375)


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

    async def check_layout(self, *groups):
        # 分组比较同级元素，允许不同组之间的正常包含关系。
        issues = await self.page.evaluate("""groups => {
            const issues = [];
            if (document.documentElement.scrollWidth > innerWidth) issues.push("页面横向溢出");
            for (const selector of groups) {
                const nodes = [...document.querySelectorAll(selector)].filter(n => n.getClientRects().length);
                if (!nodes.length) issues.push(selector + " 不可见");
                const boxes = nodes.map(n => n.getBoundingClientRect());
                boxes.forEach((a, i) => {
                    if (a.left < -1 || a.right > innerWidth + 1 || nodes[i].scrollWidth > nodes[i].clientWidth + 1)
                        issues.push(selector + " 溢出 " + i);
                    for (const b of boxes.slice(i + 1))
                        if (a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top)
                            issues.push(selector + " 重叠 " + i);
                });
            }
            return issues;
        }""", groups)
        self.assertEqual(issues, [], self.page.viewport_size)

    async def test_ledger_responsive_layout(self):
        page = self.page
        await page.goto(self.home + "report/example")
        for width in LAYOUT_WIDTHS:
            await page.set_viewport_size({"width": width, "height": 850})
            for kind, columns in (("dining", 3), ("dorm", 4)):
                with self.subTest(width=width, kind=kind):
                    await page.locator(f'[data-ledger="{kind}"]').click()
                    await self.check_layout(".campus-inner > *", ".top .wrap > *", ".report-nav > *",
                                            ".mast > *", ".mast-head > *", "#ledgerSwitch button",
                                            "#metrics span", ".layout > *", ".chartTop > *")
                    head = await page.locator(".mast-head").bounding_box()
                    metrics = await page.locator("#metrics").bounding_box()
                    self.assertEqual(metrics["y"] >= head["y"] + head["height"], width <= 920)
                    cells = await page.locator("#metrics span").evaluate_all(
                        "nodes => nodes.map(n => [n.offsetLeft, n.offsetTop, n.offsetWidth])")
                    self.assertEqual(len(cells), columns)
                    grid = width <= 480 and kind == "dorm"
                    self.assertEqual(len({x for x, y, w in cells}), 2 if grid else columns)
                    self.assertEqual(len({y for x, y, w in cells}), 2 if grid else 1)
                    if width <= 480:
                        self.assertLessEqual(max(w for x, y, w in cells) - min(w for x, y, w in cells), 1)
                        switch = await page.locator("#ledgerSwitch").bounding_box()
                        self.assertAlmostEqual(switch["width"], metrics["width"], delta=1)
                        left, right = await page.locator("#ledgerSwitch button").evaluate_all(
                            "nodes => nodes.map(n => n.offsetWidth)")
                        self.assertAlmostEqual(left, right, delta=1)
                    if grid:
                        self.assertEqual(cells[2][0], cells[0][0])
                        self.assertEqual(cells[3][0], cells[1][0])
                        self.assertEqual(cells[1][0] - cells[0][0] - cells[0][2], 16)
                        self.assertEqual(await page.locator("#metrics").evaluate("n => getComputedStyle(n).rowGap"), "12px")
                    button = page.locator(f'[data-ledger="{kind}"]')
                    count = button.locator(".ledger-count")
                    self.assertEqual(await count.is_visible(), width > 375)
                    self.assertIn(await count.text_content(), await button.get_attribute("aria-label"))

    async def test_overview_chapters_and_cover_layout(self):
        page = self.page
        # 使用原生开发版的 User-Agent，让 native.js 和 annual.js 创建三个操作入口。
        session = await page.context.new_cdp_session(page)
        await session.send("Network.setUserAgentOverride", {"userAgent": "THUDaysDev/1 THUDaysDesktop/1"})
        records = json.loads(Path(__file__).with_name("sample_dining.json").read_bytes())
        year = records[0]["txdate"][:4]
        annual = dining_report(records, year + "-01-01", year + "-12-31")
        await page.evaluate("""data => {
            reportSession.chooseYear(data.start.slice(0, 4));
            reportSession.save(data, "dining");
        }""", annual)
        await page.reload()
        actions = page.locator(".cover-actions > :visible")
        await expect(actions).to_have_count(3)
        self.assertEqual(await actions.evaluate_all("nodes => nodes.map(n => n.id)"),
                         ["generate", "begin", "reloadQueries"])
        card = page.locator("#chapters a").first
        await expect(card.locator("strong")).to_have_attribute("data-count", str(annual["count"]))
        lines = card.locator(".chapter-line")
        await expect(lines).to_have_count(2)
        await expect(lines.first).to_contain_text(f"¥{annual['total'] / 100:.2f}")
        await expect(lines.last).to_contain_text(f"宿舍 {annual['dorm']['count']} 笔")
        await expect(lines.last).to_contain_text(f"¥{annual['dorm']['total'] / 100:.2f}")
        await expect(card.locator(".chapter-arrow")).to_have_text("→")
        for width in LAYOUT_WIDTHS:
            with self.subTest(width=width):
                await page.set_viewport_size({"width": width, "height": 850})
                await self.check_layout(".cover-actions > *", "#chapters a", ".chapter-footer > *",
                                        ".chapter-line", ".chapter-line > span")
                first_row = await page.locator("#chapters a").evaluate_all("""nodes => nodes
                    .filter(n => n.offsetTop === nodes[0].offsetTop).map(n => n.offsetHeight)""")
                self.assertEqual(len(first_row), 5 if width > 920 else 3 if width > 720 else 2)
                self.assertEqual(len(set(first_row)), 1)
                for line in await lines.all():
                    self.assertTrue(await line.evaluate(
                        "n => n.offsetHeight <= parseFloat(getComputedStyle(n).lineHeight) + 1"),
                        await line.text_content())
                boxes = await actions.evaluate_all("nodes => nodes.map(n => n.getBoundingClientRect().toJSON())")
                row_bottom = boxes[0]["bottom"]
                for prev, box in zip(boxes, boxes[1:]):
                    if box["top"] >= row_bottom:
                        self.assertAlmostEqual(box["top"] - row_bottom, 12, delta=1)
                    else:
                        self.assertAlmostEqual(box["left"] - prev["right"], 12, delta=1)
                        self.assertAlmostEqual(box["top"] + box["height"] / 2,
                                               prev["top"] + prev["height"] / 2, delta=1)
                    row_bottom = max(row_bottom, box["bottom"])
                if width in (1180, 375):
                    self.assertEqual(boxes[-1]["top"] > boxes[0]["bottom"], width == 375)

    async def test_dorm_ledger_switching_and_overview(self):
        page = self.page
        await page.set_viewport_size({"width": 375, "height": 850})
        await page.goto(self.home + "report/example")
        await expect(page.locator("#ledgerSwitch")).to_be_visible()
        await expect(page.locator("#ledgerTitle")).to_have_text("食堂消费账单")
        await expect(page.locator("#content")).to_be_visible()
        self.assertTrue(await page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

        await page.locator('[data-ledger="dorm"]').click()
        await expect(page.locator('[data-ledger="dorm"]')).to_have_attribute("aria-pressed", "true")
        await expect(page.locator("#ledgerTitle")).to_have_text("宿舍消费账单")
        await expect(page).to_have_title("宿舍消费账单 · THU-Days")
        dorm = json.loads(await page.locator("#exampleData").text_content())["dorm"]
        average = int(dorm["total"] / dorm["count"] + 0.5)
        await expect(page.locator("#metrics strong")).to_have_text([
            f"¥{dorm['total'] / 100:.2f}", str(dorm["count"]), f"¥{average / 100:.2f}", str(len(dorm["groups"])),
        ])
        await expect(page.locator("#metrics strong").first).to_have_css("color", "rgb(54, 89, 109)")
        await expect(page.locator("#ticketEyebrow")).to_have_text("清华宿舍")
        await expect(page.locator("#receipt")).to_contain_text("洗澡淋浴")
        await expect(page.locator("#receipt")).to_contain_text("国铁科林BOT")
        await expect(page.locator("#receipt")).to_contain_text("洗衣烘干")
        await expect(page.locator("#timeScope")).to_have_text("全部宿舍消费")
        await page.locator("#timeMode").select_option("hour")
        await expect(page.locator("#timeGraph .hourChart")).to_be_visible()
        await page.locator("#timeMode").select_option("month")
        await expect(page.locator("#timeGraph .monthBars")).to_be_visible()
        self.assertTrue(await page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

        # 切回食堂消费恢复食堂标题与明细。
        await page.locator('[data-ledger="dining"]').click()
        await expect(page.locator("#ledgerTitle")).to_have_text("食堂消费账单")
        await expect(page.locator("#timeScope")).to_have_text("所有食堂")
        await expect(page).to_have_title("食堂消费账单 · THU-Days")
        await expect(page.locator("#metrics strong").first).to_have_css("color", "rgb(40, 78, 58)")
        for _ in range(3):
            for kind, label in (("dorm", "全部宿舍消费"), ("dining", "所有食堂")):
                await page.locator("#scope").select_option("0")
                await expect(page.locator("#allHalls")).to_be_visible()
                await page.locator(f'[data-ledger="{kind}"]').click()
                await expect(page.locator("#scope")).to_have_value("grouped")
                await expect(page.locator("#allHalls")).to_be_hidden()
                await expect(page.locator("#timeScope")).to_have_text(label)
                await expect(page.locator("#timeGraph .monthBars")).to_have_count(1)

        # 总览卡片同时展示食堂笔数与宿舍消费摘要，且不破坏原有笔数展示。
        records = json.loads(Path(__file__).with_name("sample_dining.json").read_bytes())
        dates = sorted(row["txdate"][:10] for row in records)
        year = dates[0][:4]
        annual = dining_report(records, year + "-01-01", year + "-12-31")
        await page.goto(self.home)
        await page.locator("#year").select_option(year)
        await expect(page.locator("[data-year]")).to_have_text(year)
        await page.evaluate("report => reportSession.save(report, 'dining')", annual)
        await page.reload()
        card = page.locator("#chapters a").first
        await expect(card.locator("strong")).to_have_text(f"{annual['count']} 笔")
        await expect(card).to_contain_text(f"宿舍 {annual['dorm']['count']} 笔")
        await expect(page.locator("#favorites")).to_contain_text("宿舍消费")

    async def test_legacy_dining_charts(self):
        page = self.page
        records = json.loads(Path(__file__).with_name("sample_dining.json").read_bytes())
        year = records[0]["txdate"][:4]
        legacy_dining = dining_report(records, year + "-01-01", year + "-12-31")
        del legacy_dining["dorm"]
        await page.evaluate("year => reportSession.chooseYear(year)", year)
        await page.evaluate("report => reportSession.save(report, 'dining')", legacy_dining)
        await page.goto(self.home + "report?tab=dorm")
        await expect(page.locator("#ledgerEmpty")).to_be_visible()
        await expect(page.locator("#ledgerEmpty p")).to_have_text("这份报告尚未区分宿舍消费，请重新查询校园卡账单。")
        await expect(page.locator("#ledgerEmpty a")).to_have_attribute("href", "/?module=dining")
        await expect(page.locator('[data-ledger="dorm"]')).to_have_attribute("aria-label", "宿舍消费")
        await expect(page.locator("#metrics")).to_be_hidden()
        await expect(page.locator("#metrics strong")).to_have_count(0)
        await expect(page.locator("#content")).to_be_hidden()
        await page.locator('[data-ledger="dining"]').click()
        await expect(page.locator("#metrics strong")).to_have_count(3)
        await expect(page.locator("#ledgerEmpty")).to_be_hidden()
        await expect(page.locator("#content")).to_be_visible()
        await expect(page.locator("#timeMode")).to_have_value("week")
        await expect(page.locator("#timeGraph .heatmap")).to_be_visible()

        # 只有月度汇总的旧账单也能从总览进入，切换分类后仍显示原有月份。
        for group in legacy_dining["groups"]:
            del group["time_slots"]
        await page.evaluate("report => reportSession.save(report, 'dining')", legacy_dining)
        await page.goto(self.home)
        card = page.locator("#chapters a").first
        await expect(card.locator(".chapter-line")).to_have_count(1)
        await card.click()
        await page.locator('[data-ledger="dorm"]').click()
        await expect(page.locator("#metrics")).to_be_hidden()
        await page.locator('[data-ledger="dining"]').click()
        await expect(page.locator("#timeMode")).to_have_value("month")
        await expect(page.locator("#timeGraph .monthBar")).to_have_count(len(legacy_dining["monthly"]))

    async def test_dorm_only_report(self):
        page = self.page
        year = date.today().year
        dorm_only = dining_report(
            [{"txdate": f"{year}-06-10 22:00:00", "mername": "国铁科林BOT", "txamt": 25, "txname": "持卡人消费"}],
            f"{year}-01-01", f"{year}-12-31",
        )
        self.assertEqual(dorm_only["count"], 0)
        self.assertEqual(dorm_only["dorm"]["count"], 1)
        await page.evaluate("report => reportSession.save(report, 'dining')", dorm_only)
        await page.reload()
        card = page.locator("#chapters a").first
        await expect(card.locator("strong")).to_have_text("食堂 0 笔")
        await expect(card.locator("strong")).to_have_attribute("data-count", "0")
        await expect(card).to_contain_text("宿舍 1 笔")
        await card.click()
        await expect(page.locator('[data-ledger="dorm"]')).to_have_attribute("aria-pressed", "true")
        await expect(page.locator("#ledgerTitle")).to_have_text("宿舍消费账单")
        await expect(page.locator("#receipt")).to_contain_text("国铁科林BOT")
        await page.locator('[data-ledger="dining"]').click()
        await expect(page.locator("#ledgerEmpty")).to_be_visible()
        await expect(page.locator("#metrics strong")).to_have_text(["¥0.00", "0", "0"])
        await expect(page.locator("#content")).to_be_hidden()
        for width in LAYOUT_WIDTHS:
            await page.set_viewport_size({"width": width, "height": 850})
            await self.check_layout(".campus-inner > *", ".top .wrap > *", ".mast > *",
                                    ".mast-head > *", "#metrics span", "#ledgerEmpty")

    async def test_empty_dorm_and_legacy_reports(self):
        page = self.page
        await page.set_viewport_size({"width": 375, "height": 850})
        year = date.today().year
        start, end = f"{year}-01-01", f"{year}-12-31"
        meal = {"txdate": start + " 12:00:00", "mername": "桃李园_冷饮组", "txamt": 200}
        empty = page.locator("#ledgerEmpty")
        dorm = page.locator('[data-ledger="dorm"]')
        for records in ([meal], []):
            data = dining_report(records, start, end)
            await page.evaluate("data => reportSession.save(data, 'dining')", data)
            await page.goto(self.home + "report")
            await dorm.click()
            await expect(dorm).to_have_attribute("aria-label", "宿舍消费 · 0 笔")
            await expect(page.locator("#metrics strong")).to_have_text(["¥0.00", "0", "—", "0"])
            await expect(page.locator("#metrics span").nth(2)).to_contain_text("次均花费")
            await expect(page.locator("#content")).to_be_hidden()
            await expect(empty).to_be_visible()
            await expect(empty.locator("p")).to_have_count(2)
            await expect(empty.locator("p").first).to_have_text("所选日期内符合条件的宿舍消费共 0 笔。")
            await expect(empty.locator("p").last).to_contain_text("洗澡淋浴")
            await self.check_layout("#metrics span", "#ledgerEmpty p")
            await page.locator('[data-ledger="dining"]').click()
            self.assertEqual(await page.locator("#content").is_visible(), bool(records))
        # 旧报告连食堂记录也为空时，无法推断宿舍消费笔数。
        data = dining_report([], start, end)
        del data["dorm"]
        await page.evaluate("data => reportSession.save(data, 'dining')", data)
        await page.goto(self.home + "report")
        await expect(empty).to_contain_text("这份报告尚未区分宿舍消费")
        await expect(page.locator("#metrics")).to_be_hidden()
        await expect(page.locator(".ledger")).not_to_contain_text("共 0 笔")
        await empty.locator("a").click()
        await expect(page.locator("h1")).to_have_text("我的校园卡账本")

    async def test_dorm_bar_names_keep_full_description(self):
        page = self.page
        await page.set_viewport_size({"width": 375, "height": 850})
        year = date.today().year
        records = [{"txdate": f"{year}-03-01 18:00:00", "txamt": 120,
                    "mername": f"紫荆公寓{i}号楼_一层公共洗衣机服务中心"}
                   for i in range(1, 9)]
        report = dining_report(records, f"{year}-01-01", f"{year}-12-31")
        await page.evaluate("data => reportSession.save(data, 'dining')", report)
        await page.goto(self.home + "report")
        await page.locator('[data-chart="bars"]').click()
        await page.locator("#scope").select_option("stalls")
        bars = page.locator(".barbtn")
        await expect(bars).to_have_count(len(records))
        name = report["dorm"]["groups"][0]["stalls"][0]["name"]
        description = await bars.first.get_attribute("title")
        self.assertIn(name, description)
        await expect(bars.first).to_have_attribute("aria-label", description)
        await expect(bars.first.locator("b")).to_have_text(name)
        self.assertTrue(await bars.evaluate_all("""buttons => buttons.every(button => {
            const label = button.querySelector('b');
            return label.scrollHeight > label.clientHeight
                && label.clientHeight <= 2 * parseFloat(getComputedStyle(label).lineHeight) + 1
                && label.getBoundingClientRect().bottom <= button.getBoundingClientRect().bottom;
        })"""))
        await self.check_layout("#graph")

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

    async def test_changelog_focus_modal(self):
        page = self.page
        entries = json.loads(Path(__file__).with_name("static").joinpath("changelog.json").read_text(encoding="utf-8"))
        latest = entries[0]
        trigger = page.locator("[data-open-changelog]")
        modal = page.locator("#changelogModal")
        await expect(trigger).to_be_visible()
        await trigger.click()
        await expect(modal).to_be_visible()
        self.assertTrue(await modal.evaluate("el => el.open && el.contains(document.activeElement)"))
        await expect(page.locator("#changelogEyebrow")).to_contain_text(latest["version"])
        await expect(page.locator("#changelogHeading")).to_have_text(latest["title"])
        await page.keyboard.press("Escape")
        await expect(modal).to_be_hidden()
        self.assertTrue(await trigger.evaluate("el => document.activeElement === el"))
        # 正式报告页 /report 与 /library 也必须渲染 #changelogModal（仅样例页排除）。
        for path in ("report", "library"):
            await page.goto(self.home + path)
            await expect(page.locator("#changelogModal")).to_have_count(1)
        await page.goto(self.home + "report/example")
        await expect(page.locator("#changelogModal")).to_have_count(0)

    async def test_update_download_progress_displays_mb(self):
        total_bytes = 25835275  # 24.6 MB
        half_bytes = 12917637   # 12.3 MB (49%)
        base = {
            "current": "1.0.5", "enabled": True, "error": None,
            "available": "1.0.6", "available_notes": "## v1.0.6\n- 新增下载进度显示",
            "total_bytes": total_bytes, "show_notes": False,
        }
        phase = {"name": "available"}

        async def handle_update(_source, action):
            if action == "install":
                phase["name"] = "downloading_0"
            current = phase["name"]
            if current == "available":
                return base | {"state": "available", "downloaded_bytes": 0, "verifying": False}
            if current == "downloading_0":
                return base | {"state": "downloading", "downloaded_bytes": 0, "verifying": False}
            if current == "downloading_half":
                return base | {"state": "downloading", "downloaded_bytes": half_bytes, "verifying": False}
            if current == "verifying":
                return base | {"state": "downloading", "downloaded_bytes": total_bytes, "verifying": True}
            return base | {"state": "ready", "downloaded_bytes": total_bytes, "verifying": False}

        page = await self.tab.context.new_page()
        self.addAsyncCleanup(page.close)
        await page.expose_binding("thuDaysUpdate", handle_update)
        await page.goto(self.home)

        toggle = page.locator("#updateToggle")
        panel = page.locator("#updatePanel")
        status = page.locator("#updateStatus")
        progress_wrap = page.locator("#updateProgressWrap")
        progress_bar = page.locator("#updateProgress")
        progress_text = page.locator("#updateProgressText")

        await expect(toggle).to_be_visible()
        await toggle.click()
        await expect(panel).to_be_visible()
        await expect(status).to_contain_text("24.6 MB")
        await expect(progress_wrap).to_be_hidden()

        # 从「新版说明」弹窗展示安装包体积，点击「下载并更新」后保留更新面板展开并显示实时 MB 进度。
        await page.locator("#updatePreviewNotes").click()
        await expect(page.locator("#changelogModal")).to_be_visible()
        await expect(page.locator("#changelogMeta")).to_contain_text("安装包 24.6 MB")
        await page.locator("#changelogInstall").click()
        await expect(page.locator("#changelogModal")).to_be_hidden()
        await expect(panel).to_be_visible()
        await expect(progress_wrap).to_be_visible()
        await expect(progress_text).to_have_text("0.0 MB / 24.6 MB（0%）", timeout=5000)

        phase["name"] = "downloading_half"
        await expect(progress_text).to_have_text("12.3 MB / 24.6 MB（49%）", timeout=5000)
        self.assertEqual(await progress_bar.evaluate("el => el.value"), 49)
        self.assertIn("12.3 MB / 24.6 MB", await toggle.get_attribute("title"))

        phase["name"] = "verifying"
        await expect(status).to_contain_text("正在校验安装包", timeout=5000)
        await expect(progress_text).to_have_text("24.6 MB / 24.6 MB（100%）", timeout=5000)

        phase["name"] = "ready"
        await expect(status).to_contain_text("下载完成（24.6 MB）", timeout=5000)
        await expect(progress_wrap).to_be_hidden()

    async def test_qr_login_single_login_sync_and_trust_browser_detection(self):
        page = await self.tab.context.new_page()
        self.addAsyncCleanup(page.close)
        # 构造与 id.tsinghua.edu.cn 一致的多标签 singleLogin 与 #smrzForm DOM。
        await page.set_content("""
            <div id="smrz" style="display:none">
                <form id="smrzForm">
                    <input id="smrzSingle" type="checkbox" name="singleLogin">
                    <div>请使用“国家网络身份认证”APP扫码。</div>
                </form>
            </div>
            <form id="webAuthn" style="display:none">
                <input id="waSingle" type="checkbox" name="singleLogin">
            </form>
            <form id="theform">
                <input name="i_user" type="text">
                <input type="password">
                <input id="pwSingle" type="checkbox" name="singleLogin">
            </form>
        """)
        self.assertTrue(await page.evaluate(f"({SELECT_LOGIN})()"))
        # 切换至扫码标签前，所有标签下的 singleLogin 复选框均已同步勾选。
        self.assertEqual(
            await page.evaluate("[smrzSingle.checked, waSingle.checked, pwSingle.checked]"),
            [True, True, True],
        )
        # 本人手动取消密码标签的复选框后，其余标签同步取消，且 SELECT_LOGIN 不再自动改回。
        await page.locator("#pwSingle").uncheck()
        self.assertEqual(
            await page.evaluate("[smrzSingle.checked, waSingle.checked, pwSingle.checked]"),
            [False, False, False],
        )
        self.assertTrue(await page.evaluate(f"({SELECT_LOGIN})()"))
        self.assertEqual(
            await page.evaluate("[smrzSingle.checked, waSingle.checked, pwSingle.checked]"),
            [False, False, False],
        )
        # 切换到 #smrz 扫码登录标签：同时命中 INTERACTION 与 ACCOUNT_FORM。
        await page.evaluate("theform.style.display = 'none'; smrz.style.display = 'block';")
        self.assertTrue(await page.evaluate(f"({INTERACTION})()"))
        self.assertTrue(await page.evaluate(f"({ACCOUNT_FORM})()"))
        # 二次验证后的「是否信任此浏览器」确认页：命中 INTERACTION 但不误触发 ACCOUNT_FORM。
        await page.set_content("""
            <div>是否信任此浏览器？下次访问校内系统可免二次验证。</div>
            <button type="button">是，记为信任</button>
            <button type="button">暂不信任</button>
        """)
        self.assertTrue(await page.evaluate(f"({INTERACTION})()"))
        self.assertFalse(await page.evaluate(f"({ACCOUNT_FORM})()"))
