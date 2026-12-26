import asyncio
from datetime import date
import sys
import traceback
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx

from app import CardQueryRejected
from campus_http import ORIGINS, LoginRequired, ServiceError
from campus_session import CampusSession
from release_update import UpdateManager


class DesktopTab:
    def __init__(self, page, home, playwright=None, native=None, *, packaged=False, check=False):
        self.page = page
        self.context = page.context if page else None
        self.native = native
        self.home = home
        self.scope = uuid4().hex
        self.active = None
        self.resetting = None
        self.session = CampusSession(native)
        self.updates = UpdateManager.create() if packaged else None
        self.check = check

    async def start(self):
        if self.updates and not self.check:
            self.updates.start()
        if self.native:
            return
        if self.updates:
            await self.page.expose_binding("thuDaysUpdate", self.update)
        await self.page.expose_binding("thuDaysRead", self.read)
        await self.page.expose_binding("thuDaysFinish", self.finish)
        await self.page.expose_binding("thuDaysReset", self.reset)
        await self.page.expose_binding("thuDaysCancel", self.cancel)
        self.page.on("framenavigated", self.on_navigation)
        await self.page.goto(self.home)

    async def update(self, source, action):
        if self.updates is None or not self.local(source) or not isinstance(action, str):
            return {"error": "请在桌面应用中检查更新。"}
        if action not in ("status", "dismiss_notes") and (self.check or self.active or self.resetting):
            return {"error": "当前无法操作更新。"}
        result = self.updates.request(action)
        if self.check and isinstance(result, dict) and "show_notes" in result:
            result["show_notes"] = False
        return result

    def source_url(self, source):
        if self.native:
            return source
        frame = source["frame"]
        return frame.url if frame == self.page.main_frame else ""

    def local(self, source):
        url = self.source_url(source)
        return url.startswith(self.home) and urlsplit(url).path in {"/", "/report", "/library"}

    def on_navigation(self, frame):
        if frame == self.page.main_frame and self.active:
            self.active.cancel()

    async def auth(self, visible):
        if self.native:
            await self.native.auth(visible)
        elif not self.page.is_closed():
            await self.page.evaluate(
                "detail => window.dispatchEvent(new CustomEvent('thu-auth', {detail}))", visible)

    async def finish(self, source):
        if not self.local(source) or self.active:
            return False
        if not self.native:
            await self.page.bring_to_front()
        return True

    def cancel(self, source):
        if self.local(source) and self.active:
            self.active.cancel()
            return True
        return False

    async def reset(self, source):
        if not self.local(source) or self.active or self.resetting:
            return False
        self.resetting = asyncio.create_task(self._forget())
        try:
            return await asyncio.shield(self.resetting)
        finally:
            self.resetting = None

    async def _forget(self):
        first_error = None
        try:
            try:
                await self.session.close(forget=True)
            except Exception as error:
                first_error = error
            if self.context:
                try:
                    await self.context.clear_cookies()
                    cdp = await self.context.new_cdp_session(self.page)
                    try:
                        for origin in {url for group in ORIGINS.values() for url in group} | {
                            "https://id.tsinghua.edu.cn", "https://idp.tsinghua.edu.cn",
                            "https://info.tsinghua.edu.cn", "https://oauth.tsinghua.edu.cn",
                            "https://webvpn.tsinghua.edu.cn",
                        }:
                            await cdp.send("Storage.clearDataForOrigin", {"origin": origin, "storageTypes": "all"})
                        await cdp.send("Network.clearBrowserCache")
                    finally:
                        await cdp.detach()
                except Exception as error:
                    if first_error is None:
                        first_error = error
        finally:
            self.scope = uuid4().hex
        if first_error is not None:
            raise first_error
        return True

    async def read(self, source, service, start, end):
        address = urlsplit(self.source_url(source))
        section = parse_qs(address.query).get("module", ["overview"])[0]
        if (not self.local(source) or address.path != "/" or not isinstance(service, str)
                or service not in (*ORIGINS, "info") or section not in ("overview", service)
                or not isinstance(start, str) or not isinstance(end, str)):
            return {"error": "请从年度总览或对应栏目发起查询。"}
        if self.active or self.resetting:
            return {"error": "已有查询正在进行。"}
        try:
            first, last = date.fromisoformat(start), date.fromisoformat(end)
        except ValueError:
            return {"error": "请检查查询日期。"}
        if first > last or first.isoformat() != start or last.isoformat() != end:
            return {"error": "请检查查询日期。"}
        if section == "overview" or service not in ("dining", "library"):
            year = first.year
            if not (date.today().year - 9 <= year <= date.today().year
                    and first == date(year, 1, 1) and last == date(year, 12, 31)):
                return {"error": "请选择近十年中的完整年份。"}
        self.active = asyncio.create_task(self.session.read(service, start, end, self.context, self.auth))
        try:
            report = await self.active
            return {"success": True, "report": report, "report_scope": self.scope}
        except asyncio.CancelledError:
            return {"cancelled": True, "error": "查询已停止。"}
        except httpx.TimeoutException as error:
            print(f"[dev] read({service}) timeout: {error!r}", file=sys.stderr, flush=True)
            return {"error": f"学校接口响应超时，请重试该栏目。（{type(error).__name__}: {error}）"}
        except httpx.HTTPError as error:
            print(f"[dev] read({service}) http error: {error!r}", file=sys.stderr, flush=True)
            return {"error": f"学校服务连接失败，请检查校园网后重试。（{type(error).__name__}: {error}）"}
        except (CardQueryRejected, LoginRequired, ServiceError) as error:
            print(f"[dev] read({service}) {type(error).__name__}: {error}", file=sys.stderr, flush=True)
            return {"error": str(error)}
        except (KeyError, TypeError, ValueError) as error:
            traceback.print_exc(file=sys.stderr)
            return {"error": f"学校返回的记录格式异常，无法确认查询结果。（{type(error).__name__}: {error}）"}
        finally:
            self.active = None

    async def close(self):
        first_error = None
        if self.resetting:
            try:
                await asyncio.shield(self.resetting)
            except Exception as error:
                first_error = error
        if self.active:
            self.active.cancel()
            await asyncio.gather(self.active, return_exceptions=True)
        try:
            await self.session.close()
        except Exception as error:
            if first_error is None:
                first_error = error
        if self.updates:
            try:
                await self.updates.close()
            except Exception as error:
                if first_error is None:
                    first_error = error
        if first_error is not None:
            raise first_error
