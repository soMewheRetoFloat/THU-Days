import json
import re
from collections import Counter

from campus_http import DISCOVERY, LoginRequired, ServiceError, check_login_page
from campus_imports import MAX_ROWS, _date_time, _name


def history(year, rows):
    rows.sort(key=lambda row: (row["day"], row["time"]))
    return {"start": f"{year}-01-01", "end": f"{year}-12-31", "rows": rows}


def record(values, year, kind):
    if kind in ("场馆预约", "活动预约"):
        status = values["status"]
        if status in ("未生效", "生效中", "违约", "已取消"):
            return None
        if status != "已结束":
            raise ServiceError(f"无法确认{kind}状态。")
    stamp = " ".join(values["date"].split())
    if kind in ("场馆预约", "活动预约"):
        stamp = re.sub(r"(?<=\d)\s*[-–—~至]\s*\d{1,2}:\d{2}(:\d{2})?$", "", stamp)
    try:
        day, clock = _date_time(stamp, None)
        name = _name(values["name"])
    except ValueError as error:
        raise ServiceError(f"{kind}记录缺少有效的日期或名称。") from error
    if day.year == year:
        return dict(day=day.isoformat(), name=name, time=clock, minutes=None, km=None, kind=kind)


async def _book_page(client, endpoint, source, data):
    response = await client.post(
        DISCOVERY + "/tsinghuasearch/primo/" + endpoint, data=data,
        headers={"Origin": DISCOVERY, "Referer": DISCOVERY + "/entrance/myLibEntrance/myLibIndex/" + source},
    )
    if response.is_redirect:
        raise LoginRequired("图书馆要求重新登录，请重试。")
    response.raise_for_status()
    try:
        payload = response.json()
    except ValueError as exc:
        check_login_page(response.text)
        raise ServiceError("图书馆没有返回借阅清单。") from exc
    if isinstance(payload, dict) and payload.get("code") in (401, 403):
        raise LoginRequired("图书馆登录已失效，请重试。")
    if not isinstance(payload, dict) or payload.get("code") != 200:
        raise ServiceError("图书馆未接受本次借阅查询。")
    return payload


async def _current_loans(client):
    # 官网的 offset 从 1 开始，每次增加 10。showmore 表示本页之后是否还有记录。
    size, offset = 10, 1
    seen = set()
    while True:
        payload = await _book_page(client, "loans", "myLibBorrowNow", {
            "lang": "zh_CN", "offset": offset, "bulk": size, "type": "active",
        })
        result = payload.get("data")
        if not isinstance(result, dict) or result.get("status") not in ("ok", "success"):
            raise ServiceError("图书馆未确认当前借阅查询成功。")
        data = result.get("data")
        loans = data.get("loans") if isinstance(data, dict) else None
        if not isinstance(loans, dict) or loans.get("showmore") not in (["Y"], ["N"]):
            raise ServiceError("无法确认当前借阅的分页信息。")
        items, more = loans.get("loan"), loans["showmore"] == ["Y"]
        if (not isinstance(items, list) or len(items) > size or (more and len(items) != size)
                or (offset > 1 and not items) or len(seen) + len(items) > MAX_ROWS):
            raise ServiceError("当前借阅分页数量异常，请重新查询。")
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("loandate"), str):
                raise ServiceError("当前借阅缺少借出日期。")
            number = item.get("loanid")
            if not isinstance(number, (int, str)) or not str(number).strip():
                raise ServiceError("当前借阅缺少借阅编号。")
            if str(number) in seen:
                raise ServiceError("当前借阅分页出现重复记录，请重新查询。")
            seen.add(str(number))
            yield item
        if not more:
            return
        offset += size


def _history_key(item):
    if not (isinstance(item, dict) and isinstance(item.get("loandate"), str)
            and isinstance(item.get("booktitle"), str)):
        raise ServiceError("借阅历史缺少借出日期或书名。")
    number = item.get("loanid")
    if type(number) in (int, str) and str(number).strip():
        return "loanid", str(number).strip()
    # 条码区分同名书的不同册，借还时间区分同一册的多次借阅。
    barcode = item.get("barcode")
    if type(barcode) in (int, str) and str(barcode).strip():
        return "barcode", str(barcode).strip(), item["loandate"], str(item.get("returntime") or "")
    return "row", json.dumps(item, sort_keys=True, ensure_ascii=False)


async def _past_loans(client, account):
    seen = set()
    page, size, total, processed = 1, 20, None, 0
    while True:
        payload = await _book_page(
            client, "listUserLoanhistory", "myBorrowEntrance/myBorrowList",
            {"accountid": account, "pageNo": page, "pageSize": size},
        )
        items, count = payload.get("data"), payload.get("total")
        if type(count) is not int or not 0 <= count <= MAX_ROWS or not isinstance(items, list):
            raise ServiceError("无法核对借阅清单总数。")
        if total is None:
            total = count
        if total != count or len(items) != min(size, total - processed):
            raise ServiceError("借阅清单分页数量与总数不符，请重新查询。")
        keys = set()
        for item in items:
            key = _history_key(item)
            if key in seen or (key[0] == "loanid" and key in keys):
                raise ServiceError("借阅历史分页出现重复记录，请重新查询。")
            keys.add(key)
        seen.update(keys)
        for item in items:
            yield item
        processed += len(items)
        if processed == total:
            return
        page += 1


async def book_report(client, year, account):
    if not account or not client.headers.get("PrimoAuthorization"):
        raise LoginRequired("请先在图书馆完成学校认证。")
    rows = []
    current = Counter()
    async for item in _current_loans(client):
        entry = record({"date": item["loandate"], "name": item.get("title")}, year, "借阅中")
        if entry:
            rows.append(entry)
            current[entry["day"], entry["name"]] += 1
    async for item in _past_loans(client, account):
        entry = record({"date": item["loandate"], "name": item["booktitle"]}, year, "借阅历史")
        if entry:
            # 历史页可能还没有归还时间。按册匹配，保留明确已归还的同名借阅。
            key = entry["day"], entry["name"]
            if not item.get("returntime") and current[key]:
                current[key] -= 1
            else:
                rows.append(entry)
    return history(year, rows)
