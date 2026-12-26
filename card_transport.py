import re
from urllib.parse import parse_qs, urlsplit

from app import dining_report, fetch_all_records
from campus_http import CARD, LoginRequired, ServiceError, check_login_page


def _json(response):
    try:
        return response.json()
    except ValueError as error:
        check_login_page(response.text)
        raise ServiceError("校园卡系统未返回可读取的数据。") from error


async def current_account(client):
    response = await client.post(CARD + "/login/getUserInfoFromToken", json={},
                                 headers={"Origin": CARD, "Referer": CARD + "/userinfo"})
    if response.is_redirect:
        raise LoginRequired("校园卡要求重新认证，请重试。")
    payload = _json(response)
    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise LoginRequired("校园卡系统未确认登录状态，请重试。")
    info = payload.get("resultData")
    if not isinstance(info, dict):
        raise ServiceError("校园卡系统没有返回账户信息。")
    account = info.get("loginuser")
    if str(info.get("logintype")) != "1" or not isinstance(account, str) or not re.fullmatch(r"[A-Za-z0-9-]{5,}", account):
        raise ServiceError("校园卡系统未确认本人的学工号。")
    return account


async def card_report(client, start, end):
    account = await current_account(client)

    async def fetch_page(url):
        query = parse_qs(urlsplit(url).query, strict_parsing=True)
        number = int(query["pageNumber"][0])
        body = {
            "currPage": number + 1, "pageNumber": number, "pageSize": int(query["pageSize"][0]),
            "starttime": start, "endtime": end, "idserial": account,
            "tradetype": query["tradetype"][0], "total": 0, "totalPage": 1,
        }
        response = await client.post(
            CARD + "/business/querySelfTradeList", json=body,
            headers={"Origin": CARD, "Referer": CARD + "/userselftrade"},
        )
        if response.is_redirect:
            raise LoginRequired("校园卡登录已过期，请重试。")
        return _json(response)

    records = await fetch_all_records(fetch_page, account, start, end)
    return dining_report(records, start, end)
