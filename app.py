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

app = FastAPI(title="THU-Days · 清华园里的一年")

BASE_DIR = Path(__file__).resolve().parent
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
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


def analyze_monthly_stall_trends(records):
    """
    分析月度档口消费趋势
    """
    monthly_stall_data = {}
    monthly_stall_totals = {}

    for record in records:
        try:
            # 提取时间和商户信息
            txdate = record.get("txdate", "")
            mername = record.get("mername", "")
            txamt = record.get("txamt", 0) / 100  # 转换为元

            # 跳过未知档口和位置商户
            if not mername or mername.strip() in ["未知档口", "未知商户", "", "位置商户"]:
                continue

            if txdate:
                # 解析月份
                try:
                    # 处理时间格式
                    date_str = str(txdate)

                    # 提取年月信息
                    if " " in date_str:
                        date_part = date_str.split(" ")[0]
                    else:
                        date_part = date_str

                    # 标准化月份格式 - 统一使用YYYY-MM格式
                    if len(date_part) == 8:  # YYYYMMDD
                        month_key = f"{date_part[:4]}-{date_part[4:6]}"
                    elif len(date_part) == 10 and date_part.count("-") == 2:  # YYYY-MM-DD
                        month_key = date_part[:7]
                    else:
                        # 尝试其他格式
                        try:
                            dt = datetime.strptime(date_part[:10], "%Y%m%d" if len(date_part) >= 8 else "%Y-%m-%d")
                            month_key = dt.strftime("%Y-%m")
                        except ValueError as exc:
                            raise CardQueryRejected("无法识别校园卡流水日期。") from exc

                    # 累积月度档口数据
                    if month_key not in monthly_stall_data:
                        monthly_stall_data[month_key] = {}
                        monthly_stall_totals[month_key] = 0.0

                    if mername not in monthly_stall_data[month_key]:
                        monthly_stall_data[month_key][mername] = 0.0

                    monthly_stall_data[month_key][mername] += round(txamt, 2)
                    monthly_stall_totals[month_key] = round(monthly_stall_totals[month_key] + txamt, 2)

                except (TypeError, KeyError) as exc:
                    raise CardQueryRejected("校园卡流水的月份或金额无效。") from exc

        except (AttributeError, TypeError) as exc:
            raise CardQueryRejected("校园卡流水记录格式无效。") from exc

    # 格式化月度趋势数据
    monthly_trends = {}
    all_stalls = set()

    # 收集所有档口
    for month_data in monthly_stall_data.values():
        all_stalls.update(month_data.keys())

    # 计算每个档口的总消费金额，用于筛选TOP3
    stall_totals = {}
    for stall in all_stalls:
        total = sum(monthly_stall_data[month_key].get(stall, 0) for month_key in monthly_stall_data.keys())
        stall_totals[stall] = total

    # 获取TOP3档口
    top3_stalls = sorted(stall_totals.items(), key=lambda x: x[1], reverse=True)[:3]
    top3_stall_names = {stall for stall, _ in top3_stalls}

    # 为每个月准备数据
    for month_key in sorted(monthly_stall_data.keys()):
        stall_data = monthly_stall_data[month_key]

        # 只包含TOP3档口的数据，但显示所有月份的实际金额
        top3_month_data = []
        for stall_name in top3_stall_names:
            amount = stall_data.get(stall_name, 0)
            top3_month_data.append({"stall": stall_name, "amount": round(amount, 2)})

        monthly_trends[month_key] = {
            "total": round(monthly_stall_totals[month_key], 2),
            "top3": top3_month_data,
            "all_stalls": {stall: round(amount, 2) for stall, amount in stall_data.items()}
        }

    return monthly_trends

def dining_report(records, start_date, end_date):
    """Group positive card purchases by the restaurant and stall in the merchant name."""
    vendors = {}
    time_slots = {}
    monthly = {}
    for row in records:
        merchant = (row.get("mername") or "").strip()
        if row.get("txname") not in (None, "", "持卡人消费") or not merchant:
            continue
        if merchant in {"未知档口", "未知商户", "位置商户"}:
            continue
        hall, _, stall = merchant.partition("_")
        cents = row.get("txamt")
        if not isinstance(cents, (int, float)) or cents <= 0 or not float(cents).is_integer():
            continue
        if stall.strip() == "淋浴" or merchant == "淋浴":
            continue
        hall = hall.strip() or "未标明食堂"
        stall = stall.strip() or "未细分档口"
        item = vendors.setdefault(hall, {}).setdefault(stall, {"name": stall, "amount": 0, "count": 0})
        item["amount"] += int(cents)
        item["count"] += 1
        stamp = str(row.get("txdate") or "").strip()
        compact = stamp.replace("-", "")
        if len(compact) < 8 or not compact[:8].isdigit():
            continue
        try:
            day = date(int(compact[:4]), int(compact[4:6]), int(compact[6:8]))
        except ValueError:
            continue
        month = day.isoformat()[:7]
        monthly[month] = monthly.get(month, 0) + int(cents)
        clock = compact[8:].lstrip(" T")
        hour = clock[:2]
        key = day.isoformat()
        if len(hour) == 2 and hour.isdigit() and int(hour) < 24:
            key += "T" + hour
        # A date without an hour contributes to day/month totals only.
        slot = time_slots.setdefault(hall, {}).setdefault(key, [0, 0])
        slot[0] += 1
        slot[1] += int(cents)

    groups = []
    for name, entries in vendors.items():
        stalls = sorted(entries.values(), key=lambda entry: (-entry["amount"], entry["name"]))
        groups.append({"name": name, "stalls": stalls, "time_slots": time_slots.get(name, {}),
                       "amount": sum(x["amount"] for x in stalls),
                       "count": sum(x["count"] for x in stalls)})
    groups.sort(key=lambda group: (-group["amount"], group["name"]))
    return {"start": start_date, "end": end_date, "groups": groups, "monthly": dict(sorted(monthly.items())),
            "total": sum(g["amount"] for g in groups), "count": sum(g["count"] for g in groups)}


def analyze_records(records, start_date, end_date) -> Dict:
    """分析消费数据"""
    try:
        if not records:
            return {"success": False, "error": "没有获取到任何消费记录"}

        # 分析总体消费数据
        all_data = {}
        for record in records:
            try:
                merchant = record.get("mername", "")
                amount = record.get("txamt", 0)

                # 跳过未知档口和位置商户
                if not merchant or merchant.strip() in ["未知档口", "未知商户", "", "位置商户"]:
                    continue

                if merchant in all_data:
                    all_data[merchant] += amount
                else:
                    all_data[merchant] = amount
            except (AttributeError, TypeError) as exc:
                raise CardQueryRejected("校园卡流水记录格式无效。") from exc

        # 转换为元并排序
        all_data = {k: round(v / 100, 2) for k, v in all_data.items()}
        sorted_data = dict(sorted(all_data.items(), key=lambda x: x[1], reverse=True))

        # 计算统计信息
        total_amount = sum(all_data.values())
        avg_amount = total_amount / len(all_data) if all_data else 0

        # 准备总体消费数据
        result = []
        for merchant, amount in sorted_data.items():
            result.append({
                "merchant": merchant,
                "amount": amount,
                "percentage": round((amount / total_amount) * 100, 2) if total_amount > 0 else 0
            })

        # 分析月度档口数据
        monthly_trends = analyze_monthly_stall_trends(records)

        return {
            "success": True,
            "data": result,
            "total": total_amount,
            "count": len(result),
            "average": round(avg_amount, 2),
            "start_date": start_date,
            "end_date": end_date,
            "report": dining_report(records, start_date, end_date),
            "monthly_trends": monthly_trends
        }

    except (ValueError, TypeError, AttributeError, KeyError, ArithmeticError):
        return {"success": False, "error": "无法分析校园卡流水，请检查记录格式。"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000, access_log=False)
