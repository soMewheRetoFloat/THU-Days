import csv
import io
import math
import re
import unicodedata
import zlib
from contextlib import closing
from datetime import date, datetime, time, timezone
from pathlib import Path
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
from zoneinfo import ZoneInfo

import recurring_ical_events
from icalendar import Calendar
from openpyxl import load_workbook


MAX_ROWS = 20_000
MAX_COLUMNS = 128
MAX_EXCEL_BYTES = 32 * 1024 * 1024
CAMPUS_ZONE = ZoneInfo("Asia/Shanghai")
MONTH_DAYS = {1: 31, 2: 29, 3: 31, 4: 30, 5: 31, 6: 30, 7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31}
WEEKDAY_CODES = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
ALLOWED_RULE_KEYS = {"FREQ", "INTERVAL", "COUNT", "UNTIL", "BYDAY", "BYMONTH", "BYMONTHDAY",
                     "BYHOUR", "BYMINUTE", "BYSECOND", "WKST"}
RULE_SPAN_YEARS = {"DAILY": 10, "WEEKLY": 30, "MONTHLY": 100, "YEARLY": 100}
BYDAY_PATTERN = re.compile(r"^(?:([+-]?[1-5]))?(MO|TU|WE|TH|FR|SA|SU)$")
NAMES = {
    "courses": ("课程名称", "课程名", "课程", "科目", "course", "summary"),
    "sports": ("运动项目", "运动类型", "运动名称", "运动", "项目", "活动类型", "sport", "activity"),
    "books": ("书名", "题名", "图书名称", "图书名", "书刊名", "题名与责任者", "title", "book"),
}
DATES = {
    "courses": ("上课日期", "课程日期", "开课日期"),
    "sports": ("运动日期", "活动日期"),
    "books": ("借阅日期", "借出日期", "借书日期"),
}
TIMES = {
    "courses": ("上课时间", "课程时间"),
    "sports": ("运动时间", "活动时间"),
    "books": ("借阅时间", "借出时间", "借书时间"),
}


def _columns(module, row):
    labels = [unicodedata.normalize("NFKC", str(cell)).lower().replace(" ", "") for cell in row]

    def find(*aliases):
        for alias in aliases:
            if alias in labels:
                if labels.count(alias) > 1:
                    raise ValueError(f"“{alias}”列重复，请只保留一列")
                return labels.index(alias)
        return None

    day = find(*DATES[module], "日期", "开始日期", "date", "day")
    clock = find(*TIMES[module], "开始时间", "时间", "time", "datetime")
    if day is None:
        day, clock = clock, None
    name = find(*NAMES[module], "名称", "name")
    if day is None or name is None:
        raise ValueError(f"表头需要“日期”和“{NAMES[module][0]}”两列")
    return {
        "stamp": day, "clock": clock, "name": name,
        "minutes": find("时长(分钟)", "时长(分)", "运动时长(分钟)", "时长", "分钟", "minutes"),
        "km": find("距离(公里)", "距离(km)", "运动距离(公里)", "距离", "公里", "km"),
    }


def _text_rows(data, delimiter):
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("请将表格另存为 UTF-8 格式，或使用 XLSX 文件") from exc
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    try:
        for row in reader:
            yield reader.line_num, row
    except csv.Error as exc:
        raise ValueError(f"第 {reader.line_num} 行格式错误，请检查引号和分隔符") from exc


def _excel_rows(data):
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            parts = archive.infolist()
            if len(parts) > 1000 or sum(part.file_size for part in parts) > MAX_EXCEL_BYTES:
                raise ValueError("工作簿过大，请只导出需要的工作表")
            if any(part.flag_bits & 1 for part in parts):
                raise ValueError("请导出未加密的工作簿")
            if any(part.compress_type not in (ZIP_STORED, ZIP_DEFLATED) for part in parts):
                raise ValueError("工作簿使用了不支持的压缩格式，请重新另存为标准 XLSX 文件")
            total = 0
            for part in parts:
                with archive.open(part) as stream:
                    while chunk := stream.read(65536):
                        total += len(chunk)
                        if total > MAX_EXCEL_BYTES:
                            raise ValueError("工作簿过大，请只导出需要的工作表")
    except (BadZipFile, zlib.error, EOFError) as exc:
        raise ValueError("请使用有效的 XLSX 工作簿") from exc
    try:
        with closing(load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)) as book:
            sheet = book.worksheets[0]
            # 只读取实际出现的单元格，忽略工作簿中预设的空白区域。
            sheet.reset_dimensions()
            yield from enumerate(sheet.iter_rows(values_only=True), 1)
    except Exception as exc:
        raise ValueError("无法读取第一个工作表，请将其另存为 XLSX 或 CSV") from exc


def _local(stamp):
    if isinstance(stamp, datetime) and stamp.tzinfo is not None:
        return stamp.astimezone(CAMPUS_ZONE)
    return stamp


def _date_time(stamp, clock):
    try:
        if not isinstance(stamp, date):
            text = str(stamp).strip().replace("/", "-").replace("年", "-").replace("月", "-").replace("日", "")
            if "T" in text or len(text) == 8 and text.isdigit():
                stamp = datetime.fromisoformat(text)
            else:
                fmt = "%Y-%m-%d"
                if ":" in text:
                    fmt += " %H:%M:%S" if text.count(":") == 2 else " %H:%M"
                stamp = datetime.strptime(text, fmt)
        stamp = _local(stamp)
        day = stamp.date() if isinstance(stamp, datetime) else stamp
        if clock is None:
            clock = stamp.time() if isinstance(stamp, datetime) else time.min
            if clock == time.min:
                return day, ""
        elif isinstance(clock, datetime):
            clock = clock.time()
        elif not isinstance(clock, time):
            text = str(clock).strip()
            clock = datetime.strptime(text, "%H:%M:%S" if text.count(":") == 2 else "%H:%M")
        return day, clock.strftime("%H:%M")
    except (ValueError, OverflowError) as exc:
        raise ValueError("请检查日期和时间，日期用年-月-日，时间用时:分") from exc


def _number(value, *, minutes=False):
    if value is None:
        return None
    message = "时长应为非负整数，单位为分钟" if minutes else "距离应为非负数字，单位为公里"
    try:
        number = float(str(value))
    except ValueError as exc:
        raise ValueError(message) from exc
    if not math.isfinite(number) or number < 0 or (minutes and not number.is_integer()):
        raise ValueError(message)
    return int(number) if minutes else number


def _name(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 512:
        raise ValueError("名称不能为空，且不能超过 512 个字符")
    return value.strip()


def _table(module, rows, year):
    columns = None
    records = []
    for index, row in rows:
        if index > MAX_ROWS + 1:
            raise ValueError(f"表格不能超过 {MAX_ROWS} 行数据")
        if len(row) > MAX_COLUMNS:
            raise ValueError(f"第 {index} 行超过 {MAX_COLUMNS} 列，请只保留需要的列")
        row = [None if v is None or not str(v).strip() else v for v in row]
        if not any(v is not None for v in row):
            continue
        try:
            if columns is None:
                columns = _columns(module, row)
                width = len(row)
                continue
            if len(row) > width and any(v is not None for v in row[width:]):
                raise ValueError("数据列数超过表头列数，请检查分隔符")
            fields = {k: row[i] if i is not None and i < len(row) else None for k, i in columns.items()}
            day, clock = _date_time(fields["stamp"], fields["clock"])
            raw_name = fields["name"]
            if type(raw_name) is int:
                raw_name = str(raw_name)
            elif type(raw_name) is float and math.isfinite(raw_name):
                raw_name = str(int(raw_name)) if raw_name.is_integer() else str(raw_name)
            name = _name(raw_name)
            minutes = _number(fields["minutes"], minutes=True)
            km = _number(fields["km"])
        except ValueError as exc:
            raise ValueError(f"第 {index} 行，{exc}") from exc
        if day.year == year:
            records.append(dict(day=day.isoformat(), name=name, minutes=minutes, km=km, time=clock))
    if columns is None:
        raise ValueError("表格为空，请检查首行表头")
    return records


def _calendar(data, year):
    calendar = Calendar.from_ical(data.decode("utf-8-sig"))
    if calendar.name != "VCALENDAR" or calendar.errors:
        raise ValueError("请使用有效的 ICS 课程日历")
    events = calendar.walk("VEVENT")
    if len(events) > MAX_ROWS:
        raise ValueError(f"课程日历不能超过 {MAX_ROWS} 条记录")
    for index, event in enumerate(events, 1):
        if event.errors:
            raise ValueError(f"日历第 {index} 项格式有误，请重新导出")
        cancelled = event.get("STATUS") == "CANCELLED"
        if cancelled and "DTSTART" not in event:
            # 单次停课通知允许仅标注原定上课时间。
            if "RECURRENCE-ID" in event:
                event["DTSTART"] = event["RECURRENCE-ID"]
            else:
                calendar.subcomponents.remove(event)
                continue
        if "DTSTART" not in event or not cancelled and not str(event.get("SUMMARY", "")).strip():
            raise ValueError(f"日历第 {index} 项缺少课程名称或开始日期")
        if "TZID" in event["DTSTART"].params and getattr(event.start, "tzinfo", None) is None:
            raise ValueError(f"日历第 {index} 项的时区无法识别")
        start_local = _local(event.start)
        start_year = start_local.year
        # dateutil.rrule 按 DTSTART 原时区展开，星期校验须使用 event.start 自身时区。
        start_weekday = WEEKDAY_CODES[event.start.weekday()]
        for rule in event.rrules:
            freq = rule.get("FREQ", [None])[0]
            interval = rule.get("INTERVAL", [1])[0]
            counts = rule.get("COUNT")
            if (freq not in RULE_SPAN_YEARS
                    or not set(rule).issubset(ALLOWED_RULE_KEYS)
                    or isinstance(interval, bool) or not isinstance(interval, int) or interval < 1
                    or (counts is not None and (len(counts) != 1 or isinstance(counts[0], bool)
                                                or not isinstance(counts[0], int)
                                                or not 1 <= counts[0] <= MAX_ROWS))
                    or any(len(rule.get(k, [])) > 1 for k in ("BYHOUR", "BYMINUTE", "BYSECOND"))):
                raise ValueError(f"日历第 {index} 项的重复规则不适用于课表，请按天或按周导出")
            if abs(start_year - year) > RULE_SPAN_YEARS[freq]:
                raise ValueError(f"日历第 {index} 项的重复起始年份距离所选年份过远，请按学期导出")
            months = rule.get("BYMONTH")
            monthdays = rule.get("BYMONTHDAY")
            if months is not None and any(isinstance(m, bool) or not isinstance(m, int) or not 1 <= m <= 12 for m in months):
                raise ValueError(f"日历第 {index} 项的重复月份无效")
            if monthdays is not None and any(isinstance(d, bool) or not isinstance(d, int) or d == 0 or abs(d) > 31 for d in monthdays):
                raise ValueError(f"日历第 {index} 项的重复日期无效")
            if months is not None and monthdays is not None:
                if not any(1 <= abs(d) <= MONTH_DAYS[m] for m in months for d in monthdays):
                    raise ValueError(f"日历第 {index} 项的重复规则没有有效日期")
            if freq == "DAILY" and (months is not None or monthdays is not None):
                raise ValueError(f"日历第 {index} 项的按天重复规则包含月或日筛选，不适用于课表")
            if freq == "WEEKLY" and monthdays is not None:
                raise ValueError(f"日历第 {index} 项的按周重复规则包含按日筛选，不适用于课表")
            bydays = rule.get("BYDAY")
            if bydays is not None:
                parsed_weekdays = set()
                for token in bydays:
                    match = BYDAY_PATTERN.fullmatch(str(token).upper())
                    if not match or (freq == "DAILY" and match.group(1) is not None):
                        raise ValueError(f"日历第 {index} 项的重复星期规则不适用于课表")
                    parsed_weekdays.add(match.group(2))
                if freq == "DAILY" and interval % 7 == 0 and start_weekday not in parsed_weekdays:
                    raise ValueError(f"日历第 {index} 项的按天重复规则没有匹配的星期")
            if counts is None:
                # 限制无终止或过远终止的重复规则在目标年份后尽快停止展开。
                if isinstance(event.start, datetime):
                    cap = datetime(year + 1, 1, 3, tzinfo=timezone.utc) if event.start.tzinfo is not None else datetime(year + 1, 1, 3)
                else:
                    cap = date(year + 1, 1, 3)
                until_values = rule.get("UNTIL")
                if not until_values:
                    rule["UNTIL"] = [cap]
                else:
                    current_until = until_values[0]
                    until_date = _local(current_until).date() if isinstance(current_until, datetime) else current_until
                    if until_date > date(year + 1, 1, 3):
                        rule["UNTIL"] = [cap]

    begin = datetime(year, 1, 1, tzinfo=CAMPUS_ZONE)
    end = datetime(year + 1, 1, 1, tzinfo=CAMPUS_ZONE)
    records = []
    # 按课程逐个展开，避免一次生成所有重复事件。
    count = 0
    for series in recurring_ical_events.of(calendar).series:
        for occurrence in series.between(begin, end):
            count += 1
            if count > MAX_ROWS:
                raise ValueError(f"本年课程展开后超过 {MAX_ROWS} 条，请按学期导入")
            event = occurrence.as_component(False)
            start = _local(event.start)
            if event.get("STATUS") == "CANCELLED" or start.year != year:
                continue
            timed = isinstance(start, datetime)
            day = start.date() if timed else start
            minutes = None
            if timed and event.end != event.start:
                minutes = int((_local(event.end) - start).total_seconds() // 60)
                if minutes < 0:
                    raise ValueError(f"{day} 的课程结束时间早于开始时间")
            records.append(dict(day=day.isoformat(), name=_name(event.get("SUMMARY")),
                                minutes=minutes, km=None, time=start.strftime("%H:%M") if timed else ""))
    return records


def parse_records(module: str, filename: str, data: bytes, year: int) -> list[dict]:
    if module not in NAMES or not 1900 <= year <= 9998:
        raise ValueError("请选择有效的栏目和年份")
    if len(data) > 5 * 1024 * 1024:
        raise ValueError("文件超过 5 MB，请按学期分开导入")
    suffix = Path(filename).suffix.lower()
    if suffix == ".ics" and module == "courses":
        try:
            records = _calendar(data, year)
        except ValueError as exc:
            raise ValueError(f"无法读取课表，{exc}") from exc
        except Exception as exc:
            raise ValueError("无法读取课表，请检查 ICS 的日期、时区和重复规则") from exc
    elif suffix == ".xlsx":
        records = _table(module, _excel_rows(data), year)
    elif suffix in (".csv", ".tsv", ".txt"):
        records = _table(module, _text_rows(data, "," if suffix == ".csv" else "\t"), year)
    else:
        raise ValueError("请使用 CSV、TSV 或 XLSX 文件，课程也支持 ICS 日历")
    return sorted(records, key=lambda row: (row["day"], row["time"]))
