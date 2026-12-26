from library_seats import sample_report
from fastapi import FastAPI, HTTPException, Request, Form
from fastapi.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.responses import HTMLResponse
from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad
import base64
import json
import re
import requests
from typing import Dict, List
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlencode
from campus_http import CARD as CAMPUS_CARD_ORIGIN
from release_update import VERSION

app = FastAPI(title="THU-Days · 清华园里的一年")

BASE_DIR = Path(__file__).resolve().parent
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
templates.env.globals["app_version"] = VERSION
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
JOURNALS = {"courses": "课程", "sports": "运动", "books": "借阅"}

def decrypt_aes_ecb(encrypted_data: str) -> str:
    """AES ECB模式解密"""
    key = encrypted_data[:16].encode('utf-8')
    encrypted_data = encrypted_data[16:]
    encrypted_data_bytes = base64.b64decode(encrypted_data)

    cipher = AES.new(key, AES.MODE_ECB)
    decrypted_data = unpad(cipher.decrypt(encrypted_data_bytes), AES.block_size)

    return decrypted_data.decode('utf-8')

@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    section = request.query_params.get("module", "overview")
    if section in ("dining", "library"):
        return templates.TemplateResponse(request=request, name="index.html",
                                          context={"library": section == "library", "section": section})
    if section != "overview" and section not in JOURNALS:
        raise HTTPException(404, "没有这个栏目")
    return templates.TemplateResponse(request=request, name="campus.html",
                                      context={"section": section, "label": JOURNALS.get(section, "总览")})


def local_request(request):
    return (
        request.client is not None and request.client.host in LOOPBACK_HOSTS
        and request.url.hostname in LOOPBACK_HOSTS
        and request.headers.get("origin") == f"{request.url.scheme}://{request.url.netloc}"
    )


@app.post("/api/import/{section}/{year}/{kind}")
async def import_file(request: Request, section: str, year: int, kind: str):
    from campus_imports import parse_records

    if not local_request(request):
        raise HTTPException(403, "请在本机窗口中导入")
    if section not in JOURNALS or not 1900 <= year <= 9998 or kind not in ("csv", "xlsx", "tsv", "ics"):
        raise HTTPException(400, "请选择支持的文件类型和年份")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 5 * 1024 * 1024:
            raise HTTPException(413, "文件超过 5 MB，请按学期分开导入")
        data.extend(chunk)
    try:
        rows = await run_in_threadpool(parse_records, section, f"records.{kind}", bytes(data), year)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    if not rows:
        raise HTTPException(422, f"没有找到 {year} 年的记录，请核对年份和文件。")
    return {"rows": rows}

@app.get("/report", response_class=HTMLResponse)
async def report_page(request: Request):
    return templates.TemplateResponse(request=request, name="report.html", context={"example": None})


@app.get("/report/example", response_class=HTMLResponse)
async def example_page(request: Request):
    path = Path(__file__).with_name("sample_dining.json")
    records = json.loads(path.read_text(encoding="utf-8"))
    dates = sorted(str(row["txdate"])[:10] for row in records)
    example = dining_report(records, dates[0], dates[-1])
    return templates.TemplateResponse(request=request, name="report.html", context={"example": example})


@app.get("/library", response_class=HTMLResponse)
@app.get("/library/example", response_class=HTMLResponse)
async def library_page(request: Request):
    example = sample_report() if request.url.path.endswith("/example") else None
    return templates.TemplateResponse(request=request, name="library.html", context={"example": example})


@app.post("/api/analyze")
async def analyze_consumption(
    request: Request,
    idserial: str = Form(default=""),
    servicehall: str = Form(default=""),
    start_date: str = Form(default="2025-01-01"),
    end_date: str = Form(default="2025-12-31")
) -> Dict:
    if not local_request(request):
        raise HTTPException(403, "请在本机窗口中查询")
    if not idserial.strip() or not servicehall:
        return {"success": False, "error": "服务代码查询需要学号和服务代码"}
    return await analyze_with_service_code(idserial, servicehall, start_date, end_date)


class CardQueryRejected(ValueError):
    pass


CARD_PAGE_SIZE = 100


def _card_transaction_key(row):
    for field in ("id", "journo"):
        value = row.get(field)
        if type(value) in (int, str) and str(value).strip():
            return field, str(value).strip()
    # 无编号流水按完整内容比较。校园卡从第二页起附加的行号不属于交易。
    transaction = {key: value for key, value in row.items() if key != "rownum_"}
    return "row", json.dumps(transaction, sort_keys=True, ensure_ascii=False)


def check_card_page(records, seen):
    if not isinstance(records, list) or not all(isinstance(row, dict) for row in records):
        raise CardQueryRejected("校园卡流水格式异常，无法确认查询结果。")
    page = set()
    for row in records:
        key = _card_transaction_key(row)
        if key in seen or (key[0] != "row" and key in page):
            raise CardQueryRejected("校园卡分页出现重复流水，已停止统计，请重试。")
        page.add(key)
    seen.update(page)


async def fetch_all_records(fetch_page, idserial, start_date, end_date):
    all_records = []
    seen = set()
    expected = None
    page_number = 0

    while True:
        query = urlencode({
            "pageNumber": page_number,
            "pageSize": CARD_PAGE_SIZE,
            "starttime": start_date,
            "endtime": end_date,
            "idserial": idserial,
            "tradetype": -1,
        })
        url = f"{CAMPUS_CARD_ORIGIN}/business/querySelfTradeList?{query}"
        payload = await fetch_page(url)
        if isinstance(payload, dict) and payload.get("success") is False:
            message = payload.get("message")
            # 只展示固定格式的错误码，避免显示个人信息。
            detail = f"（{message}）" if isinstance(message, str) and re.fullmatch(r"CORE[0-9]{5}", message) else ""
            raise CardQueryRejected(f"校园卡系统返回查询失败{detail}，未返回账单。")
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), str) or not payload["data"]:
            raise CardQueryRejected("校园卡系统没有返回可读取的流水数据。")
        result = json.loads(decrypt_aes_ecb(payload["data"]))["resultData"]
        records = result["rows"]
        check_card_page(records, seen)
        total = result.get("total")
        if total is not None:
            if isinstance(total, str) and total.isdecimal():
                total = int(total)
            if type(total) is not int or total < 0:
                raise CardQueryRejected("校园卡流水总数无效，请重试。")
        if page_number == 0:
            expected = total
        elif total != expected:
            raise CardQueryRejected("查询期间校园卡流水总数发生变化，请重试。")
        if len(records) > CARD_PAGE_SIZE or (expected is not None
                and len(records) != min(CARD_PAGE_SIZE, expected - len(all_records))):
            raise CardQueryRejected("校园卡返回的流水条数与总数不一致，请重试。")
        all_records.extend(records)
        if len(all_records) == expected or len(records) < CARD_PAGE_SIZE:
            return all_records
        page_number += 1


async def analyze_with_service_code(idserial, servicehall, start_date, end_date):
    def fetch_page(url):
        response = requests.post(url, cookies={"servicehall": servicehall}, timeout=30, allow_redirects=False)
        response.raise_for_status()
        return response.json()

    async def fetch_page_in_thread(url):
        return await run_in_threadpool(fetch_page, url)

    try:
        records = await fetch_all_records(fetch_page_in_thread, idserial, start_date, end_date)
    except CardQueryRejected as error:
        return {"success": False, "error": str(error)}
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return {"success": False, "error": "查询校园卡流水失败，请检查学号和服务代码"}

    return analyze_records(records, start_date, end_date)


DORM_SHOWER_RE = re.compile(r"淋浴|洗浴|浴室|洗澡")
DORM_WATER_RE = re.compile(r"国铁科林|开水器|开水房|打水|水控|水房|饮水")
DORM_BOILER_RE = re.compile(r"开水(?:机|器|房|炉|间|费|卡|站)?$")
DORM_LAUNDRY_RE = re.compile(r"洗衣|烘干|洗烘|脱水|吹风")
DORM_BUILDING_RE = re.compile(r"公寓|宿舍|学生楼|(?:紫荆|南区|西区|北馆|东区)\d+号楼")
DORM_NON_FACILITY_RE = re.compile(r"食堂|餐厅|超市|便利店|小卖部|咖啡|面包|水果|餐饮|大伙|风味|理发|文印|打印|药房|书店")


def _card_purchase(record):
    merchant = (record.get("mername") or "").strip()
    if record.get("txname") not in (None, "", "持卡人消费") or not merchant:
        return None
    if merchant in {"未知档口", "未知商户", "位置商户"}:
        return None
    cents = record.get("txamt")
    if isinstance(cents, bool) or not isinstance(cents, (int, float)) or cents <= 0 or not float(cents).is_integer():
        return None
    hall, _, stall = merchant.partition("_")
    return merchant, hall.strip(), stall.strip(), int(cents)


def _dorm_category(merchant, hall, stall):
    if DORM_SHOWER_RE.search(merchant):
        return "洗澡淋浴"
    if DORM_WATER_RE.search(merchant) or DORM_BOILER_RE.search(stall or merchant):
        return "接水饮水"
    if DORM_LAUNDRY_RE.search(merchant):
        return "洗衣烘干"
    if DORM_BUILDING_RE.search(hall or merchant) and not DORM_NON_FACILITY_RE.search(merchant):
        return "宿舍其他"
    return None


def _dorm_purchase(record):
    parsed = _card_purchase(record)
    if parsed is None:
        return None
    merchant, hall, stall, cents = parsed
    category = _dorm_category(merchant, hall, stall)
    if category is None:
        return None
    item_name = f"{hall} · {stall}" if (hall and stall) else merchant
    return merchant, category, item_name, cents


def _dining_purchase(record):
    parsed = _card_purchase(record)
    if parsed is None:
        return None
    merchant, hall, stall, cents = parsed
    if _dorm_category(merchant, hall, stall) is not None:
        return None
    return merchant, hall or "未标明食堂", stall or "未细分档口", cents


def _parse_txdate(txdate):
    stamp = str(txdate or "").strip()
    if not stamp:
        return None, None
    match = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T](\d{2})(?::\d{2}(?::\d{2})?)?)?$", stamp)
    if match:
        day = date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        hour = match.group(4)
        return day, hour if hour is not None and int(hour) < 24 else None
    compact = stamp.replace("-", "")
    if len(compact) >= 8 and compact[:8].isdigit():
        day = date(int(compact[:4]), int(compact[4:6]), int(compact[6:8]))
        clock = compact[8:].lstrip(" T")
        hour = clock[:2]
        return day, hour if len(hour) == 2 and hour.isdigit() and int(hour) < 24 else None
    raise ValueError("无法识别校园卡流水日期。")


def _month_key(txdate):
    day, _ = _parse_txdate(txdate)
    if day is None:
        raise ValueError("无法识别校园卡流水日期。")
    return day.strftime("%Y-%m")


def analyze_monthly_stall_trends(records):
    """
    分析月度档口消费趋势
    """
    monthly_stall_cents = {}
    monthly_total_cents = {}

    for record in records:
        try:
            parsed = _dining_purchase(record)
            if parsed is None:
                continue
            mername, _, _, cents = parsed
            txdate = record.get("txdate", "")
            if txdate:
                try:
                    month_key = _month_key(txdate)
                except ValueError as exc:
                    raise CardQueryRejected("无法识别校园卡流水日期。") from exc
                if month_key not in monthly_stall_cents:
                    monthly_stall_cents[month_key] = {}
                    monthly_total_cents[month_key] = 0
                monthly_stall_cents[month_key][mername] = monthly_stall_cents[month_key].get(mername, 0) + cents
                monthly_total_cents[month_key] += cents
        except (AttributeError, TypeError) as exc:
            raise CardQueryRejected("校园卡流水记录格式无效。") from exc

    # 格式化月度趋势数据
    monthly_trends = {}
    all_stalls = set()

    # 收集所有档口
    for month_data in monthly_stall_cents.values():
        all_stalls.update(month_data.keys())

    # 计算每个档口的总消费金额，用于筛选TOP3
    stall_totals = {}
    for stall in all_stalls:
        stall_totals[stall] = sum(monthly_stall_cents[month_key].get(stall, 0) for month_key in monthly_stall_cents)

    # 获取TOP3档口
    top3_stalls = sorted(stall_totals.items(), key=lambda x: x[1], reverse=True)[:3]
    top3_stall_names = {stall for stall, _ in top3_stalls}

    # 为每个月准备数据
    for month_key in sorted(monthly_stall_cents.keys()):
        stall_data = monthly_stall_cents[month_key]

        # 只包含TOP3档口的数据，但显示所有月份的实际金额
        top3_month_data = []
        for stall_name in top3_stall_names:
            amount = stall_data.get(stall_name, 0) / 100
            top3_month_data.append({"stall": stall_name, "amount": round(amount, 2)})

        monthly_trends[month_key] = {
            "total": round(monthly_total_cents[month_key] / 100, 2),
            "top3": top3_month_data,
            "all_stalls": {stall: round(cents / 100, 2) for stall, cents in stall_data.items()}
        }

    return monthly_trends

def _aggregate_ledger(records, start_date, end_date, parse_fn):
    vendors = {}
    time_slots = {}
    monthly = {}
    for row in records:
        parsed = parse_fn(row)
        if parsed is None:
            continue
        _, group_name, item_name, cents = parsed
        item = vendors.setdefault(group_name, {}).setdefault(item_name, {"name": item_name, "amount": 0, "count": 0})
        item["amount"] += cents
        item["count"] += 1
        try:
            day, hour = _parse_txdate(row.get("txdate"))
        except ValueError:
            continue
        if day is None:
            continue
        month = day.isoformat()[:7]
        monthly[month] = monthly.get(month, 0) + cents
        key = day.isoformat()
        if hour is not None:
            key += "T" + hour
        slot = time_slots.setdefault(group_name, {}).setdefault(key, [0, 0])
        slot[0] += 1
        slot[1] += cents

    groups = []
    for name, entries in vendors.items():
        stalls = sorted(entries.values(), key=lambda entry: (-entry["amount"], entry["name"]))
        groups.append({"name": name, "stalls": stalls, "time_slots": time_slots.get(name, {}),
                       "amount": sum(x["amount"] for x in stalls),
                       "count": sum(x["count"] for x in stalls)})
    groups.sort(key=lambda group: (-group["amount"], group["name"]))
    return {"start": start_date, "end": end_date, "groups": groups, "monthly": dict(sorted(monthly.items())),
            "total": sum(g["amount"] for g in groups), "count": sum(g["count"] for g in groups)}


def dorm_report(records, start_date, end_date):
    return _aggregate_ledger(records, start_date, end_date, _dorm_purchase)


def dining_report(records, start_date, end_date):
    """Group positive card purchases by dining hall/stall and attach dorm spending."""
    dining = _aggregate_ledger(records, start_date, end_date, _dining_purchase)
    dining["dorm"] = dorm_report(records, start_date, end_date)
    return dining


def analyze_records(records, start_date, end_date) -> Dict:
    """分析消费数据"""
    try:
        if not records:
            return {"success": False, "error": "没有获取到任何消费记录"}

        # 分析总体消费数据（与 dining_report 保持相同餐饮筛选口径，以分汇总避免浮点误差）
        all_cents = {}
        for record in records:
            try:
                parsed = _dining_purchase(record)
                if parsed is None:
                    continue
                merchant, _, _, cents = parsed
                all_cents[merchant] = all_cents.get(merchant, 0) + cents
            except (AttributeError, TypeError) as exc:
                raise CardQueryRejected("校园卡流水记录格式无效。") from exc

        total_cents = sum(all_cents.values())
        total_amount = round(total_cents / 100, 2)
        sorted_cents = dict(sorted(all_cents.items(), key=lambda x: (-x[1], x[0])))
        avg_amount = round(total_amount / len(sorted_cents), 2) if sorted_cents else 0

        # 准备总体消费数据
        result = []
        for merchant, cents in sorted_cents.items():
            amount = round(cents / 100, 2)
            result.append({
                "merchant": merchant,
                "amount": amount,
                "percentage": round((cents / total_cents) * 100, 2) if total_cents > 0 else 0
            })

        # 分析月度档口数据
        monthly_trends = analyze_monthly_stall_trends(records)
        report = dining_report(records, start_date, end_date)

        return {
            "success": True,
            "data": result,
            "total": total_amount,
            "count": len(result),
            "average": avg_amount,
            "start_date": start_date,
            "end_date": end_date,
            "report": report,
            "dorm": report["dorm"],
            "monthly_trends": monthly_trends
        }

    except (ValueError, TypeError, AttributeError, KeyError, ArithmeticError):
        return {"success": False, "error": "无法分析校园卡流水，请检查记录格式。"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000, access_log=False)
