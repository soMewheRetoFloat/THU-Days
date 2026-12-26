import re
from datetime import datetime

import httpx
from bs4 import BeautifulSoup

from campus_http import LoginRequired, SEATS as ORIGIN, ServiceError, origin

BOOKINGS = ORIGIN + "/user/index/book"
PAGE_SIZE = 5
CHECK_SIZE = 20
USED = "4"
COLUMNS = ("预约号", "预约空间", "开始时间", "结束时间", "当前状态")
EXPIRED = "图书馆座位登录已失效，请重试。"
INCOMPLETE = "图书馆座位预约列表的分页不完整，请重新查询。"
EMPTY = re.compile(r"(?:暂时?|还)?(?:无|没有)(?:任何)?(?:座位)?(?:预约)?(?:数据|记录)[。!！]?")
BOOKING_PATH = re.compile(
    r"/(?:index\.php/)?user/index/book"
    r"(?:(?:/(?:r|p|page)/[0-9]+)|(?:/status/[0-9]*)|(?:/keyword/[\w-]*))*"
    r"(?:\.html)?/?", re.IGNORECASE | re.ASCII,
)
PAGE_PARAM = re.compile(r"/(?:p|page)/([0-9]+)", re.IGNORECASE)
SIZE_PARAM = re.compile(r"/r/([0-9]+)", re.IGNORECASE)
STATUS_PARAM = re.compile(r"/status/([0-9]*)", re.IGNORECASE)


def parse_place(value):
    location, colon, seat = re.sub(r"\s+", " ", value.strip()).replace("：", ":").rpartition(":")
    if not colon:
        location, seat = seat, "未标注座位"
    hall, _, room = location.partition("-")
    return hall.strip() or "未标注场馆", room.strip().replace("-", " · ") or "未标注区域", seat.strip() or "未标注座位"


def _reservations(headers, rows, seen):
    indexes = [headers.index(name) for name in COLUMNS]
    for cells in rows:
        if len(cells) <= max(indexes):
            raise ServiceError("图书馆座位预约记录缺少必要字段。")
        number, place, start, end, status = (cells[i].strip() for i in indexes)
        if not status:
            raise ServiceError("座位预约缺少使用状态，无法核对记录。")
        key = (number, place, start, end)
        if key in seen:
            raise ServiceError("图书馆座位预约分页出现重复记录，请重新查询。")
        seen.add(key)
        yield key, "".join(status.split())


def reservation_rows(headers, rows, start_date, end_date, seen):
    result = []
    for (_, place, start, end), status in _reservations(headers, rows, seen):
        if status != "已使用":
            raise ServiceError("座位系统返回的记录与「已使用」筛选条件不符，请重新查询。")
        try:
            begin, finish = datetime.fromisoformat(start), datetime.fromisoformat(end)
        except ValueError as error:
            raise ServiceError("无法识别图书馆座位预约的开始或结束时间。") from error
        day = begin.date().isoformat()
        if finish < begin:
            raise ServiceError("图书馆座位预约的结束时间早于开始时间。")
        if not start_date <= day <= end_date:
            continue
        hall, room, seat = parse_place(place)
        result.append([day, begin.strftime("%H:%M:%S"), seat, finish.strftime("%H:%M:%S"),
                       hall, room, finish.date().isoformat()])
    return result


def read_reservations(soup):
    tables = [table for table in soup.find_all("table") if "预约空间" in table.get_text(strip=True)]
    login = (soup.select_one('input[type=password], form[action*="login"]') or
             any(a.get_text(strip=True) in ("登录", "统一登录") for a in soup.find_all("a")))
    if not tables and login:
        raise LoginRequired(EXPIRED)
    if len(tables) != 1 or tables[0].get("aria-busy") == "true" or tables[0].select_one('[aria-busy=true]'):
        raise ServiceError("未能确认图书馆座位预约列表，请重新查询。")
    rows = [[" ".join(cell.get_text(" ").split()) for cell in row.find_all(["th", "td"], recursive=False)]
            for row in tables[0].find_all("tr")]
    if not rows or any(rows[0].count(name) != 1 for name in COLUMNS):
        raise ServiceError("图书馆预约列表的列名已变化，无法确认预约记录。")
    headers, records = rows[0], rows[1:]
    empty = len(records) == 1 and len(records[0]) == 1 and EMPTY.fullmatch(records[0][0])
    if (empty or not records) and login:
        raise LoginRequired(EXPIRED)
    if empty:
        return headers, []
    # 空表可能只含表头，未筛选的列表可能没有显式选中的选项。
    pager = soup.select_one(".pagination")
    if (not records and soup.select_one('select[name=status]') and pager and not pager.find("a")
            and (not pager.get_text(strip=True) or pager.select_one(".rows"))):
        return headers, []
    if not records or any(len(record) != len(headers) for record in records):
        raise ServiceError("图书馆座位预约列表没有完整记录或明确的空列表提示。")
    return headers, records


def _booking_url(url):
    return origin(url) == ORIGIN and bool(BOOKING_PATH.fullmatch(url.path))


def _page_sizes(url):
    return SIZE_PARAM.findall(url.path) + url.params.get_list("r")


def _statuses(url):
    return STATUS_PARAM.findall(url.path) + url.params.get_list("status")


def _booking_target(url, href, number, *, redirect=False):
    # 座位系统的页码可出现在路径或查询参数里。只向原站的 HTTPS 预约列表发请求。
    target = url.join(href).copy_with(fragment=None)
    if target.scheme == "http" and target.port is None:
        target = target.copy_with(scheme="https")
    if not _booking_url(target):
        if redirect:
            raise LoginRequired(EXPIRED)
        raise ServiceError("无法确认图书馆座位预约列表的下一页。")
    pages = PAGE_PARAM.findall(target.path)
    pages.extend(value for key, value in target.params.multi_items() if key.lower() in ("p", "page"))
    if (not pages and number != 1) or any(value != str(number) for value in pages):
        raise ServiceError(INCOMPLETE)
    # 首页用 ?r=5 指定每页条数，后续链接会把它写进 /r/5/p/2 这样的路径。
    sizes = _page_sizes(target)
    current = _page_sizes(url)
    size = current[0] if current else str(PAGE_SIZE)
    if any(value != size for value in sizes):
        raise ServiceError(INCOMPLETE)
    if not sizes and current:
        target = target.copy_set_param("r", size)
    if _statuses(url) == [USED]:
        if not _statuses(target):
            target = target.copy_set_param("status", USED)
        elif _statuses(target) != [USED]:
            raise ServiceError(INCOMPLETE)
    return target


def _next_page(soup, url, number, last, required, empty):
    pager = soup.select_one(".pagination, .pages, .pager")
    if pager:
        current = pager.select_one(".active, .current, [aria-current=page]")
        if current and current.get_text(strip=True) != str(number):
            raise ServiceError(INCOMPLETE)
    totals = {int(n) for n in re.findall(r"(?:共|\d+\s*/)\s*(\d+)\s*页", soup.get_text(" ", strip=True))}
    if last is not None:
        totals.add(last)
    if len(totals) > 1:
        raise ServiceError(INCOMPLETE)
    last = next(iter(totals), None)
    if last is not None and number > last and not (empty and number == 1 and last == 0):
        raise ServiceError(INCOMPLETE)

    # 有些双箭头直接跳到末页，优先采用相邻的页码链接。
    numbered, forward = {}, None
    for link in (pager or soup).find_all("a"):
        if any(node.has_attr("disabled") or "disabled" in node.get("class", []) or node.get("aria-disabled") == "true"
               for node in [link, *link.parents]):
            continue
        label = link.get_text(strip=True) or link.get("aria-label", "")
        if label.isdecimal() and (pager or re.search(r"(?:[?&](?:page|p)=|/(?:page|p)/)\d+", link.get("href", ""), re.I)):
            numbered[int(label)] = link
        if "next" in link.get("rel", []) or re.fullmatch(r"下一?页|[>›]", label):
            forward = link
        elif not forward and re.fullmatch(r"[>›»]+", label):
            forward = link
    # 先前页码栏已出现的页必须能到达，即使后续页码栏消失也不能提前结束。
    required = max([required, *numbered])
    successor = numbered.get(number + 1) or forward
    if not successor:
        if (last and number < last) or number < required:
            raise ServiceError(INCOMPLETE)
        return None, last, required
    href = successor.get("href", "").strip()
    if empty or number == last or not href or href.startswith("#"):
        raise ServiceError(INCOMPLETE)
    target = _booking_target(url, href, number + 1)
    return target, last, required


def _needs_confirmation(size, received, count, expected, last, more):
    if count > size or (more and count != size) or (received and count == 0):
        raise ServiceError(INCOMPLETE)
    if expected is not None:
        if count != min(size, expected - received) or more != (received + count < expected):
            raise ServiceError(INCOMPLETE)
    # 满页后没有链接和总数时，不能判断是否已到末页。
    return count == 0 or (not more and expected is None and last is None and count == size)


async def _pages(client, *, used_only):
    size = PAGE_SIZE if used_only else CHECK_SIZE
    url = httpx.URL(BOOKINGS, params={"status": USED, "r": size} if used_only else {"r": size})
    number, last, required = 1, None, 1
    expected = None
    visited, received = set(), 0
    while url is not None:
        if not used_only and any(_statuses(url)):
            raise ServiceError("核对全部预约时学校返回了带状态筛选的链接，无法确认自习记录。")
        if url in visited:
            raise ServiceError("图书馆座位预约列表的分页地址重复，请重新查询。")
        visited.add(url)
        response = await client.get(url, follow_redirects=False)
        if response.is_redirect:
            url = _booking_target(url, response.headers["location"], number, redirect=True)
            continue
        if not _booking_url(response.url) or response.status_code == 401:
            raise LoginRequired(EXPIRED)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
        headers, rows = read_reservations(soup)
        selected = soup.select_one('select[name=status] option[selected]')
        if used_only and (not selected or selected.get("value") != USED or
                          "".join(selected.get_text().split()) != "已使用"):
            raise ServiceError("座位系统没有确认「已使用」筛选条件，请重新查询。")
        if not used_only and selected and selected.get("value") and "全部" not in selected.get_text():
            raise ServiceError("座位系统没有返回全部状态的预约，无法核对记录。")
        count = soup.select_one(".pagination .rows")
        if count:
            match = re.search(r"共\s*(\d+)\s*条", count.get_text(strip=True))
            if not match or (expected is not None and int(match[1]) != expected):
                raise ServiceError("座位预约总数无法核对或已发生变化，请重新查询。")
            expected = int(match[1])
        url, last, required = _next_page(soup, response.url, number, last, required, not rows)
        uncertain = _needs_confirmation(size, received, len(rows), expected, last, url is not None)
        received += len(rows)
        yield headers, rows, uncertain
        number += 1


async def _verify_used(client, used):
    seen, confirmed = set(), set()
    async for headers, rows, uncertain in _pages(client, used_only=False):
        if uncertain and rows:
            raise ServiceError("全部预约的末页已满，学校未提供总数或后续页码，无法核对自习记录。")
        for key, status in _reservations(headers, rows, seen):
            if status == "已使用":
                confirmed.add(key)
    if confirmed != used:
        raise ServiceError(f"座位系统的两份预约列表不一致。筛选后有 {len(used)} 条，"
                           f"全部预约中有 {len(confirmed)} 条已使用，请重新查询。")
    return len(seen)


async def library_report(client: httpx.AsyncClient, start_date, end_date):
    seen, result = set(), []
    pages = 0
    uncertain = False
    async for headers, rows, uncertain in _pages(client, used_only=True):
        pages += 1
        result.extend(reservation_rows(headers, rows, start_date, end_date, seen))
    summary = {"pages": pages, "used": len(seen)}
    # 先核对所有年份的已使用记录，避免把日期筛选后的零条误判为学校返回空表。
    if uncertain:
        summary["checked_total"] = await _verify_used(client, seen)
    return {"start": start_date, "end": end_date, "rows": sorted(result), "summary": summary}


def sample_report():
    halls = ["西馆 · 逸夫馆", "北馆 · 李文正馆", "文科图书馆"]
    dates = "01-08 01-17 03-03 03-25 04-14 05-11 05-19 05-19 06-09 06-09 06-09 06-18 07-02 09-08 09-27 10-12 10-23 11-05 11-13 11-26 12-04 12-16 12-22".split()
    slots = [("09:15:00", "12:20:00"), ("13:30:00", "18:10:00"), ("15:05:00", "21:59:59")]
    places = [(0, "二层 · 阅览区", "W2-022"), (0, "二层 · 阅览区", "W2-038"),
              (0, "三层 · 阅览区", "W3-027"), (1, "三层 · 阅览区", "N3-018"), (2, "二层 · 阅览区", "H2-006")]
    rows = []
    for i, day in enumerate(dates):
        place = 4 if i == 21 else 3 if i in (8, 17) else (0, 0, 1, 2)[i % 4]
        hall, room, seat = places[place]
        start, end = slots[i % 3]
        day = "2026-" + day
        rows.append([day, start, seat, end, halls[hall], room, day])
    return {"start": "2026-01-01", "end": "2026-12-31", "rows": rows}
