import json
import re
from datetime import date, datetime, timedelta
from urllib.parse import unquote

from bs4 import BeautifulSoup
from campus_http import (
    LEARN, REGISTRAR_HOST, WEBVPN, LoginRequired, ServiceError,
    check_login_page, lbredirect_host, resolve_lbredirect_prefix,
)
from campus_imports import _name


REGISTRAR = f"https://{REGISTRAR_HOST}"
METHODS = {"本科生": "bks_jxrl_all", "研究生": "yjs_jxrl_all"}
KINDS = {"上课": "课表", "实验": "课表", "考试": "考试", "调课": "调课"}
CALLBACK = "thuDaysCalendar"


async def _open_calendar(client) -> tuple[str, str]:
    # 学堂学生首页提供学生类别和当前会话的表单令牌。
    page = await client.get(f"{LEARN}/f/wlxt/index/course/student/")
    if page.is_redirect or "登录超时" in page.text[:500]:
        raise LoginRequired("网络学堂要求重新登录，请重试。")
    soup = BeautifulSoup(page.text, "html.parser")
    scripts = "\n".join(tag.get_text() for tag in soup.find_all("script", src=False))
    role = re.search(r"""\bvar\s+XSLB\s*=\s*["'](本科生|研究生)["']""", scripts)
    if not role:
        check_login_page(page.text)
        raise ServiceError("网络学堂未提供学生类别，无法选择本科生或研究生课表。")
    csrf = re.search(r"""(?:[?&]|&amp;)_csrf=([^\s"'&<>]+)""", page.text)
    if not csrf:
        raise LoginRequired("无法确认网络学堂登录状态，请重试。")

    response = await client.post(
        f"{LEARN}/b/wlxt/common/auth/gnt",
        params={"_csrf": unquote(csrf.group(1))},
        data={"appId": "ALL_ZHJW"},
    )
    try:
        ticket = response.json()
    except ValueError as error:
        raise LoginRequired("网络学堂未返回有效的教务登录凭证。") from error
    if not isinstance(ticket, str) or not ticket.strip():
        raise LoginRequired("网络学堂未签发教务登录凭证，请重新登录。")
    registrar_base = REGISTRAR
    login = await client.get(f"{REGISTRAR}/j_acegi_login.do", params={"url": "/", "ticket": ticket})
    vpn_redirect = (login.has_redirect_location
                    and lbredirect_host(login.url.join(login.headers["location"]), {REGISTRAR_HOST}) is not None)
    if vpn_redirect:
        prefix = await resolve_lbredirect_prefix(client, REGISTRAR_HOST)
        client._webvpn_prefixes.clear()
        client._webvpn_prefixes.add(prefix)
        registrar_base = f"{WEBVPN}{prefix}"
        await client.get(f"{registrar_base}/j_acegi_login.do", params={"url": "/", "ticket": ticket})
    else:
        client._webvpn_prefixes.clear()
    return METHODS[role.group(1)], registrar_base


def _periods(first: date, last: date):
    # 教务接口包含起止两日，每次最多查询 29 天。
    while first <= last:
        end = min(first + timedelta(days=28), last)
        yield first, end
        first = end + timedelta(days=1)


def _entries(text: str, *, webvpn: bool = False) -> list:
    # 只读取指定 JSONP 回调的 JSON 参数，禁止执行脚本。
    match = re.fullmatch(rf"\s*{CALLBACK}\s*\((.*)\)\s*;?\s*", text, re.DOTALL)
    if not match:
        check_login_page(text, webvpn=webvpn)
        raise ServiceError("教务系统未返回教学日历，请确认登录状态。")
    try:
        entries = json.loads(match.group(1))
    except json.JSONDecodeError as error:
        raise ServiceError("教务系统返回的教学日历格式有误。") from error
    if not isinstance(entries, list):
        raise ServiceError("教务系统未返回教学日历记录列表。")
    return entries


def _event(item: dict, change: bool, start: date, end: date):
    if not isinstance(item, dict):
        raise ServiceError("教学日历中有无法识别的记录。")
    if item.get("fl") == "个人日历":
        return None
    if change:
        # 校历调整是整日提示，按调整日期和调整类型展示。
        try:
            day = date.fromisoformat(item["rq"])
            name = _name(item["tzlx"])
        except (KeyError, TypeError, ValueError) as error:
            raise ServiceError("无法识别教务系统的校历调整。") from error
        # 同一假期的调整可跨查询区间返回，按全年筛选并在汇总时去重。
        if day.year != start.year:
            return None
        return day.isoformat(), "", name, "调课"
    try:
        kind = KINDS[item["fl"]]
        day = date.fromisoformat(item["nq"])
        name = _name(item["nr"])
        clock = datetime.strptime(item["kssj"].strip().replace("：", ":"), "%H:%M")
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise ServiceError("无法识别教学日历中的课程类别、名称或上课时间。") from error
    if not start <= day <= end:
        raise ServiceError("教务系统返回了日期超出查询范围的课程。")
    return day.isoformat(), clock.strftime("%H:%M"), name, kind


async def course_report(client, year: int) -> dict:
    today = date.today()
    if not today.year - 9 <= year <= today.year:
        raise ServiceError("请选择最近十年中的一年。")
    first = date(year, 1, 1)
    last = date(year, 12, 31)
    method, registrar_base = await _open_calendar(client)
    events = set()
    for start, end in _periods(first, last):
        params = {
            "m": method,
            "p_start_date": start.strftime("%Y%m%d"),
            "p_end_date": end.strftime("%Y%m%d"),
            "jsoncallback": CALLBACK,
        }
        # 学堂按日期分别查询常规日程和调课日程。
        for change in (False, True):
            query = {**params, "sjtzb": "true"} if change else params
            response = await client.get(f"{registrar_base}/jxmh_out.do", params=query)
            if response.is_redirect:
                raise LoginRequired("教务系统要求重新认证，请重试。", webvpn=registrar_base != REGISTRAR)
            for item in _entries(response.text, webvpn=registrar_base != REGISTRAR):
                event = _event(item, change, start, end)
                if event is not None:
                    events.add(event)

    rows = [
        {"day": day, "name": name, "time": time, "minutes": None, "km": None, "kind": kind}
        for day, time, name, kind in sorted(events)
    ]
    return {"start": first.isoformat(), "end": last.isoformat(), "rows": rows}
