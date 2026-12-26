from json import JSONDecodeError

from campus_history import history, record
from campus_http import SPORTS, LoginRequired, ServiceError, check_login_page
from campus_imports import MAX_ROWS


RESERVATIONS = {
    "场馆预约": SPORTS + "/venue/site/api/reserve/reserveRecord",
    "活动预约": SPORTS + "/venue/site/api/reserve/activityRecord",
}
PAGE_SIZE = 10
LOGIN_ERRORS = {300, 301, 401, 1030002, 1130001, 1130002, 1130008, 1130009,
                11300011, 11300012, 11300013}
STATUS = {"RESV_UNEFFECT": "未生效", "RESV_EFFECT": "生效中", "RESV_END": "已结束"}


def _status(item):
    # 个人预约另有本人的取消、违约标记，预约结束后这些标记仍然有效。
    flags = item.get("resvExtendStatus")
    if type(flags) is not int:
        raise ServiceError("无法确认场馆预约是否取消或违约。")
    if flags & 2:
        return "已取消"
    if flags & 4:
        return "违约"
    if item.get("sceneUseType") == "SPORT_PERSON":
        members = item.get("resvMemberVos")
        if not (isinstance(members, list) and members and isinstance(members[0], dict)
                and type(members[0].get("status")) is int):
            raise ServiceError("无法确认个人预约的使用状态。")
        if members[0]["status"] & 64:
            return "已取消"
        if members[0]["status"] & 128:
            return "违约"
    status = item.get("resvStatus")
    if not isinstance(status, str) or status not in STATUS:
        raise ServiceError("无法确认场馆预约状态。")
    return STATUS[status]


def _reservation(item, year, kind):
    status = _status(item)
    if status != "已结束":
        return None
    sites = item.get("siteVoList")
    period = item.get("resvTime")
    if not (isinstance(sites, list) and sites and isinstance(sites[0], dict)
            and isinstance(sites[0].get("siteName"), str) and isinstance(period, dict)
            and isinstance(period.get("startTime"), str)):
        raise ServiceError(f"{kind}缺少场地名称或预约开始时间。")
    return record({"name": sites[0]["siteName"], "date": period["startTime"],
                   "status": status}, year, kind)


async def _page(client, kind, number):
    # 个人中心只在查询普通预约时设置 containsActivity。两个栏目按预约开始时间归入年份。
    params = {
        "resvStatus": 8, "resvExtendStatus": "", "resvCheckStatus": "",
        "orderStatus": "", "refundStatus": "", "orderItems": "resvBeginTime",
        "orderRule": "desc", "pageSize": PAGE_SIZE, "pageNum": number,
    }
    if kind == "场馆预约":
        params["containsActivity"] = False
    response = await client.post(
        RESERVATIONS[kind],
        headers={"x-api-version": "2.0.0", "Language-Set": "CN",
                 "Origin": SPORTS, "Referer": SPORTS + "/venue/index.html"},
        json=params,
        follow_redirects=False,
    )
    if response.is_redirect:
        raise LoginRequired("体育场馆要求跳转，请重试并重新认证。")
    response.raise_for_status()
    try:
        result = response.json()
    except (JSONDecodeError, UnicodeDecodeError) as error:
        check_login_page(response.text)
        raise ServiceError("体育场馆系统未返回可读取的预约列表。") from error
    if not isinstance(result, dict) or type(result.get("code")) is not int:
        raise ServiceError("无法读取体育场馆系统返回的预约信息。")
    if result["code"] != 0:
        error_code = result.get("errorCode")
        if type(error_code) is int and error_code in LOGIN_ERRORS:
            raise LoginRequired("体育场馆登录已过期，请重新认证。")
        raise ServiceError(f"体育场馆系统未接受本次{kind}查询。")
    count, items = result.get("count"), result.get("data")
    if type(count) is not int or count < 0 or not isinstance(items, list):
        raise ServiceError("无法核对体育场馆返回的预约记录数量。")
    return count, items


async def _reservations(client, kind):
    total, items = await _page(client, kind, 1)
    if total > MAX_ROWS:
        raise ServiceError(f"{kind}记录过多，请按年导入文件。")
    seen = set()
    while True:
        if len(items) != min(PAGE_SIZE, total - len(seen)):
            raise ServiceError(f"{kind}分页记录数量不完整，请重新查询。")
        for item in items:
            if not (isinstance(item, dict) and isinstance(item.get("resvUuid"), str) and item["resvUuid"]):
                raise ServiceError(f"{kind}记录缺少预约编号。")
            if item["resvUuid"] in seen:
                raise ServiceError(f"{kind}分页出现重复记录，请重新查询。")
            seen.add(item["resvUuid"])
            yield item
        if len(seen) == total:
            return
        count, items = await _page(client, kind, len(seen) // PAGE_SIZE + 1)
        if count != total:
            raise ServiceError(f"{kind}数量发生变化，请重新查询。")


async def venue_report(client, year):
    if not client.headers.get("token"):
        raise LoginRequired("请先在体育场馆网站完成学校认证。")
    rows = {}
    for kind in RESERVATIONS:
        async for item in _reservations(client, kind):
            entry = _reservation(item, year, kind)
            if entry:
                # 两个栏目出现同一预约编号时，只计一次并保留活动分类。
                rows[item["resvUuid"]] = entry
    return history(year, list(rows.values()))
