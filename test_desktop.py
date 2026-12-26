import asyncio
from datetime import date
import json
from pathlib import Path
import socket
import subprocess
import sys
import unittest

import httpx
import uvicorn

from app import CardQueryRejected, app, check_card_page
from campus_api import query
from campus_http import ORIGINS, LoginRequired, ServiceError, service_client
from embedded_auth import ENTRIES, allowed
from library_seats import BOOKINGS, PAGE_SIZE, _booking_target
from native_window import NativeServer
from school_auth import seat_callback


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
                    "http://127.0.0.1/", "file:///", "about:srcdoc"):
            self.assertFalse(allowed(url), url)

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


if __name__ == "__main__":
    unittest.main()
