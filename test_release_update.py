import asyncio
import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

import httpx
from starlette.responses import FileResponse, RedirectResponse
from starlette.routing import Route, Router

import release_cli
from release_update import (ASSETS, LIMIT, VERSION, Release, UpdateError, UpdateManager, changelog_entries,
                            check_url, download, ensure_unchanged, file_id, format_release_notes, locations, verify,
                            version_numbers)


ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "LICENSE"
WORK = ROOT / ".thu-days" / "work"


def workspace():
    WORK.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=WORK)


def release_for(path):
    return Release(VERSION, path.stat().st_size, hashlib.sha256(path.read_bytes()).hexdigest())


class StreamTransport(httpx.AsyncBaseTransport):
    def __init__(self, stream_factory):
        self.stream_factory = stream_factory

    async def handle_async_request(self, request):
        return httpx.Response(200, stream=self.stream_factory(), request=request)


class AsyncChunks(httpx.AsyncByteStream):
    def __init__(self, gen_factory):
        self.gen_factory = gen_factory

    async def __aiter__(self):
        async for chunk in self.gen_factory():
            yield chunk


class ReleaseTests(unittest.TestCase):
    def test_parse_release(self):
        release = release_for(SOURCE)
        asset = {"name": release.name, "state": "uploaded", "size": release.size,
                 "digest": "sha256:" + release.digest, "browser_download_url": release.url}
        data = {"draft": False, "prerelease": False, "tag_name": "v" + VERSION, "assets": [asset]}
        self.assertEqual(Release.parse(data), release)
        for change in ({"draft": True}, {"prerelease": True}, {"tag_name": VERSION},
                       {"assets": []}, {"assets": [asset, asset]}):
            with self.subTest(change=change), self.assertRaises(UpdateError):
                Release.parse(data | change)
        for change in ({"size": LIMIT + 1}, {"size": 0}, {"digest": None}, {"digest": release.digest},
                       {"digest": "sha256:" + "z" * 64}, {"browser_download_url": release.url + ".other"}):
            with self.subTest(change=change), self.assertRaises(UpdateError):
                Release.parse(data | {"assets": [asset | change]})

    def test_changelog_and_release_notes(self):
        entries = changelog_entries()
        self.assertGreaterEqual(len(entries), 1)
        latest = entries[0]["version"]
        self.assertGreaterEqual(version_numbers(latest), version_numbers(VERSION))
        notes = format_release_notes(latest)
        self.assertIn(f"## v{latest}", notes)
        self.assertIn(entries[0]["title"], notes)
        self.assertIn(".dmg", notes)
        with self.assertRaises(UpdateError):
            format_release_notes("9.9.9")

    def test_parse_release_notes_field(self):
        release = release_for(SOURCE)
        asset = {"name": release.name, "state": "uploaded", "size": release.size,
                 "digest": "sha256:" + release.digest, "browser_download_url": release.url}
        data = {"draft": False, "prerelease": False, "tag_name": "v" + VERSION, "assets": [asset],
                "body": "  ## v1.0.3\n- 新增：宿舍消费  "}
        parsed = Release.parse(data)
        self.assertEqual(parsed.notes, "## v1.0.3\n- 新增：宿舍消费")
        long_data = data | {"body": "x" * 9000}
        self.assertEqual(len(Release.parse(long_data).notes), 8000)

    def test_patch_version(self):
        self.assertEqual(release_cli.patch_version("1.0.0"), "1.0.1")
        self.assertEqual(release_cli.patch_version("2.10.99"), "2.10.100")
        for value in ("v1.0.1", "1.02.1", "1.0.1-rc1", "1.0.99999999"):
            with self.subTest(value=value), self.assertRaises(UpdateError):
                release_cli.patch_version(value)

    def test_write_version(self):
        root = Path(self.enterContext(workspace()))
        work = root / ".thu-days" / "work"
        work.mkdir(parents=True)
        self.addCleanup(setattr, release_cli, "ROOT", release_cli.ROOT)
        self.addCleanup(setattr, release_cli, "FILE", release_cli.FILE)
        release_cli.ROOT = root
        release_cli.FILE = root / "VERSION"
        release_cli.write_version(b"1.2.3\n")
        self.assertEqual(release_cli.FILE.read_bytes(), b"1.2.3\n")
        if os.name == "posix":
            self.assertEqual(release_cli.FILE.stat().st_mode & 0o777, 0o644)
        with self.assertRaises(TypeError):
            release_cli.write_version("1.2.4")
        self.assertEqual(release_cli.FILE.read_bytes(), b"1.2.3\n")
        release_cli.FILE = root / "missing" / "VERSION"
        with self.assertRaises(FileNotFoundError):
            release_cli.write_version(b"1.2.4\n")
        self.assertEqual(list(work.iterdir()), [])

    def test_stable_versions(self):
        self.assertEqual(version_numbers(VERSION), tuple(int(x) for x in VERSION.split(".")))
        self.assertGreater(version_numbers("1.10.0"), version_numbers("1.9.9"))
        for value in ["1", "01.1.1", "1.0.0-beta", "1.0.1/..", "１.０.１", "v1.0.0"]:
            with self.subTest(value=value), self.assertRaises(UpdateError):
                version_numbers(value)

    def test_https_download_hosts(self):
        for host in ["github.com", "release-assets.githubusercontent.com"]:
            check_url(httpx.URL("https://" + host))
        for url in ["http://github.com", "https://github.com.localhost", "https://user@github.com",
                    "https://github.com:4433/", "https://github.com@localhost", "file:///"]:
            with self.subTest(url=url), self.assertRaises(UpdateError):
                check_url(httpx.URL(url))

    def test_verify_file_and_detect_changes(self):
        source = SOURCE
        record = release_for(source)
        verify(source, record)
        check_url(httpx.URL(record.url))
        self.assertIn(record.url.split("/")[-1], ASSETS.values())
        with workspace() as folder:
            copy = Path(folder) / source.name
            shutil.copyfile(source, copy)
            identity = file_id(copy)
            ensure_unchanged(copy, identity)
            with copy.open("r+b") as content:
                content.write(b"\x00")
            with self.assertRaisesRegex(UpdateError, "SHA-256"):
                verify(copy, record)
            copy.write_bytes(b"")
            with self.assertRaises(UpdateError):
                ensure_unchanged(copy, identity)
            with self.assertRaises(UpdateError):
                verify(copy, record)


class DownloadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.path = Path(self.enterContext(workspace())) / "download"
        self.release = release_for(SOURCE)
        self.urls = []
        self.redirect = "https://release-assets.githubusercontent.com/asset"
        app = Router([Route("/{path:path}", self.serve)])
        self.client = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.ASGITransport(app=app)))

    async def serve(self, request):
        self.urls.append(str(request.url))
        if request.url.path == "/asset":
            return FileResponse(SOURCE)
        return RedirectResponse(self.redirect)

    async def test_allowed_redirect(self):
        await download(self.client, self.release, self.path)
        self.assertEqual(self.urls, [self.release.url, self.redirect])
        self.assertEqual(self.path.read_bytes(), SOURCE.read_bytes())

    async def test_blocked_redirect(self):
        self.redirect = "https://github.com.example.org/asset"
        with self.assertRaisesRegex(UpdateError, "不属于 GitHub"):
            await download(self.client, self.release, self.path)
        self.assertEqual(self.urls, [self.release.url])
        self.assertFalse(self.path.exists())

    async def test_redirect_limit(self):
        self.redirect = self.release.url
        with self.assertRaisesRegex(UpdateError, "跳转次数"):
            await download(self.client, self.release, self.path)
        self.assertEqual(self.urls, [self.release.url] * 5)

    async def test_stream_limit(self):
        small = Release(VERSION, self.release.size - 1, self.release.digest)
        with self.assertRaisesRegex(UpdateError, "超过发布的大小"):
            await download(self.client, small, self.path)
        self.assertLessEqual(self.path.stat().st_size, small.size)

    async def test_download_reports_monotonic_progress(self):
        data = SOURCE.read_bytes()
        step = max(1, len(data) // 3)
        chunks = [data[i:i + step] for i in range(0, len(data), step)]

        async def body():
            for chunk in chunks:
                yield chunk

        progress = []
        async with httpx.AsyncClient(transport=StreamTransport(lambda: AsyncChunks(body))) as client:
            await download(client, self.release, self.path, on_progress=progress.append)
        self.assertEqual(progress[0], 0)
        self.assertEqual(progress[-1], self.release.size)
        self.assertEqual(progress, sorted(progress))
        self.assertTrue(any(0 < value < self.release.size for value in progress))


class UpdateManagerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(workspace()))
        self.image = self.root / "original.AppImage"
        self.image.write_bytes(b"original")
        self.addCleanup(setattr, sys, "platform", sys.platform)
        sys.platform = "linux"
        for key in ("APPIMAGE", "XDG_CONFIG_HOME", "http_proxy", "https_proxy", "all_proxy", "no_proxy",
                    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
            if key in os.environ:
                self.addCleanup(os.environ.__setitem__, key, os.environ.pop(key))
            else:
                self.addCleanup(os.environ.pop, key, None)
        os.environ.update(APPIMAGE=str(self.image), XDG_CONFIG_HOME=str(self.root))

    def test_linux_locations(self):
        for value in ("", "config", str(self.root)):
            with self.subTest(config=value):
                os.environ["XDG_CONFIG_HOME"] = value
                base = self.root if value == str(self.root) else Path.home() / ".config"
                self.assertEqual(locations(), (self.image, base / "THU-Days" / "disable-auto-update"))
                self.assertEqual(UpdateManager.create().target, self.image)

    def test_linux_extracted_app(self):
        del os.environ["APPIMAGE"]
        self.assertIsNone(UpdateManager.create())
        with self.assertRaises(UpdateError):
            locations()
        for value in ("", "relative.AppImage"):
            os.environ["APPIMAGE"] = value
            self.assertIsNone(UpdateManager.create())
            with self.assertRaises(UpdateError):
                locations()

    async def check_proxy_error(self, proxy, message):
        os.environ["https_proxy"] = proxy
        manager = UpdateManager.create()
        for action in ("check", "check", "install"):
            if action == "install":
                manager.state = "available"
                manager.error = None
                manager.release = release_for(SOURCE)
            manager.request(action)
            await manager.task
            self.assertEqual(manager.state, "error")
            self.assertIn(message, manager.error)

    @unittest.skipIf(importlib.util.find_spec("socksio"), "已安装 SOCKS 支持")
    async def test_missing_socks_support(self):
        await self.check_proxy_error("socks5://127.0.0.1:1080", "SOCKS")

    async def test_invalid_proxy_url(self):
        await self.check_proxy_error("http://127.0.0.1:invalid", "地址无效")

    async def test_cleanup_error_preserves_proxy_error(self):
        os.environ["https_proxy"] = "http://127.0.0.1:invalid"
        manager = UpdateManager.create()
        manager.folder = self.root / ".thu-update-test"
        manager.folder.touch()
        with self.assertLogs("release_update", level="ERROR"):
            manager.request("check")
            await manager.task
        self.assertEqual(manager.state, "error")
        self.assertIn("地址无效", manager.error)

    def prepared_manager(self):
        manager = UpdateManager.create()
        manager.folder = self.root / ".thu-update-test"
        manager.folder.mkdir()
        shutil.copyfile(SOURCE, manager.folder / ASSETS["linux"])
        manager.release = release_for(SOURCE)
        manager.state = "ready"
        return manager

    async def test_close_twice(self):
        manager = self.prepared_manager()
        await manager.close()
        await manager.close()
        self.assertEqual(self.image.read_bytes(), SOURCE.read_bytes())
        self.assertIsNone(manager.folder)
        self.assertEqual(manager.state, "closed")

    async def test_seen_version_and_dismiss_notes_during_checking(self):
        manager = UpdateManager.create()
        status = manager.request("status")
        self.assertTrue(status["show_notes"])
        # 即使更新检查正在进行，关闭更新日志弹窗也必须立即写入 seen-version。
        manager.state = "checking"
        dismissed = manager.request("dismiss_notes")
        self.assertFalse(dismissed["show_notes"])
        self.assertEqual(manager.seen_file.read_text(encoding="ascii").strip(), VERSION)
        reopened = UpdateManager.create()
        self.assertFalse(reopened.request("status")["show_notes"])
        # 损坏的 seen-version 与缺失/损坏的 changelog.json 不得导致应用启动崩溃。
        manager.seen_file.write_bytes(b"\xff\xfe\x00invalid")
        corrupt_seen = UpdateManager.create()
        self.assertIsNone(corrupt_seen.seen_version)
        self.assertTrue(corrupt_seen.show_notes)
        import release_update
        self.addCleanup(setattr, release_update, "CHANGELOG", release_update.CHANGELOG)
        release_update.CHANGELOG = self.root / "missing-changelog.json"
        with self.assertLogs("release_update", level="WARNING"):
            missing_notes = UpdateManager.create()
        self.assertFalse(missing_notes.show_notes)

    async def test_close_preserves_changed_target(self):
        manager = self.prepared_manager()
        self.image.write_bytes(b"changed")
        with self.assertLogs("release_update", level="ERROR"):
            await manager.close()
        await manager.close()
        self.assertEqual(self.image.read_bytes(), b"changed")
        self.assertIsNone(manager.folder)

    async def test_manager_reports_live_download_progress_and_resets_on_error(self):
        manager = UpdateManager.create()
        data = SOURCE.read_bytes()
        release = release_for(SOURCE)
        manager.release = release
        manager.state = "available"
        before = manager.request("status")
        self.assertEqual(before["downloaded_bytes"], 0)
        self.assertEqual(before["total_bytes"], release.size)
        self.assertFalse(before["verifying"])

        first_half = data[:len(data) // 2]
        second_half = data[len(data) // 2:]
        sent_first = asyncio.Event()
        allow_second = asyncio.Event()

        async def body():
            yield first_half
            sent_first.set()
            await allow_second.wait()
            yield second_half

        async with httpx.AsyncClient(transport=StreamTransport(lambda: AsyncChunks(body))) as client:
            manager.state = "downloading"
            task = asyncio.create_task(manager.prepare(client))
            await asyncio.wait_for(sent_first.wait(), timeout=5)
            mid = manager.request("status")
            self.assertEqual(mid["state"], "downloading")
            self.assertEqual(mid["downloaded_bytes"], len(first_half))
            self.assertEqual(mid["total_bytes"], release.size)
            self.assertFalse(mid["verifying"])
            allow_second.set()
            await task
            manager.state = "ready"
            done = manager.request("status")
            self.assertEqual(done["downloaded_bytes"], release.size)
            self.assertEqual(done["total_bytes"], release.size)
            self.assertFalse(done["verifying"])
        manager.try_cleanup()

        # 下载已接收部分字节后中途失败时，run() 的 finally 必须把 downloaded_bytes 与 verifying 清零。
        observed_before_error = []

        async def broken_body():
            yield first_half
            observed_before_error.append(manager.downloaded)
            raise httpx.ReadError("连接中断")

        original_client = httpx.AsyncClient

        def failing_client(*args, **kwargs):
            return original_client(transport=StreamTransport(lambda: AsyncChunks(broken_body)))

        manager.state = "available"
        manager.error = None
        import release_update
        self.addCleanup(setattr, release_update.httpx, "AsyncClient", original_client)
        release_update.httpx.AsyncClient = failing_client
        manager.request("install")
        await manager.task
        self.assertEqual(observed_before_error, [len(first_half)])
        failed = manager.request("status")
        self.assertEqual(failed["state"], "error")
        self.assertEqual(failed["downloaded_bytes"], 0)
        self.assertFalse(failed["verifying"])
