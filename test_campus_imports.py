import csv
import io
import time
import unittest
from datetime import datetime
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_LZMA, ZipFile

import recurring_ical_events
from openpyxl import Workbook

from campus_imports import MAX_EXCEL_BYTES, parse_records


CALENDARS = Path(recurring_ical_events.__file__).parent / "test" / "calendars"


class CampusImportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 随依赖分发的公开活动日历，含蒙台梭利课程及两次停课日期。
        path = CALENDARS / "machbar_16_feb_2019.ics"
        cls.classes = [
            event for event in parse_records("courses", path.name, path.read_bytes(), 2019)
            if event["name"] == "Montessori Schulklasse"
        ]
        cls.table = [["上课日期", "时间", "课程名称", "时长（分钟）"]]
        for event in cls.classes:
            when = datetime.fromisoformat(event["day"] + "T" + event["time"])
            cls.table.append([when.date(), when.time(), event["name"], event["minutes"]])

    def test_weekly_exclusions_and_time_zones(self):
        days = {event["day"]: event for event in self.classes}
        self.assertNotIn("2019-03-07", days)
        self.assertNotIn("2019-03-08", days)
        self.assertEqual(days["2019-03-14"]["time"], "15:30")
        self.assertEqual(days["2019-04-04"]["time"], "14:30")
        self.assertEqual(days["2019-04-04"]["minutes"], 360)

    def test_additional_dates_and_year(self):
        path = CALENDARS / "rdate_hackerpublicradio.ics"
        rows = parse_records("courses", path.name, path.read_bytes(), 2013)
        self.assertEqual([row["day"] for row in rows], [
            "2013-08-04", "2013-09-01", "2013-10-06", "2013-11-03", "2013-12-01",
        ])
        self.assertTrue(all(row["time"] == "03:00" and row["minutes"] == 120 for row in rows))

    def test_csv_and_paste(self):
        for delimiter, filename in [(",", "classes.csv"), ("\t", "paste.tsv")]:
            with self.subTest(filename=filename):
                text = io.StringIO()
                csv.writer(text, delimiter=delimiter).writerows(self.table)
                data = text.getvalue().encode("utf-8-sig")
                self.assertEqual(parse_records("courses", filename, data, 2019), self.classes)
                self.assertEqual(parse_records("courses", filename, data, 2020), [])
                with self.assertRaisesRegex(ValueError, "第 1 行.*书名"):
                    parse_records("books", filename, data, 2019)
                with self.assertRaisesRegex(ValueError, "第 1 行.*运动项目"):
                    parse_records("sports", filename, data, 2019)

    def test_excel_with_date_and_time_cells(self):
        data = io.BytesIO()
        book = Workbook()
        for row in self.table:
            book.active.append(row)
        book.create_sheet()
        book.save(data)
        book.close()
        self.assertEqual(parse_records("courses", "classes.xlsx", data.getvalue(), 2019), self.classes)

    def test_excel_accepts_numeric_names_and_rejects_booleans(self):
        data = io.BytesIO()
        book = Workbook()
        book.active.append(["日期", "书名"])
        book.active.append(["2025-05-01", 1984])
        book.active.append(["2025-05-02", 2001.0])
        book.save(data)
        book.close()
        rows = parse_records("books", "books.xlsx", data.getvalue(), 2025)
        self.assertEqual([row["name"] for row in rows], ["1984", "2001"])

        bad = io.BytesIO()
        book = Workbook()
        book.active.append(["日期", "书名"])
        book.active.append(["2025-05-01", True])
        book.save(bad)
        book.close()
        with self.assertRaisesRegex(ValueError, "名称"):
            parse_records("books", "bad.xlsx", bad.getvalue(), 2025)

    def test_excel_rejects_unsupported_compression_and_decompression_bomb(self):
        lzma_buf = io.BytesIO()
        with ZipFile(lzma_buf, "w", compression=ZIP_LZMA) as archive:
            archive.writestr("[Content_Types].xml", b"0" * 1024)
        with self.assertRaisesRegex(ValueError, "压缩格式"):
            parse_records("courses", "lzma.xlsx", lzma_buf.getvalue(), 2025)

        bomb_buf = io.BytesIO()
        with ZipFile(bomb_buf, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("big.xml", b"0" * (MAX_EXCEL_BYTES + 1024))
        with self.assertRaisesRegex(ValueError, "工作簿过大"):
            parse_records("courses", "big.xlsx", bomb_buf.getvalue(), 2025)

        raw = bytearray(bomb_buf.getvalue())
        # 将本地文件头和中央目录的未压缩大小篡改为 100 字节，验证流式预检在加载工作簿前即拦截。
        target = (MAX_EXCEL_BYTES + 1024).to_bytes(4, "little")
        forged = (100).to_bytes(4, "little")
        while target in raw:
            pos = raw.index(target)
            raw[pos:pos + 4] = forged
        with self.assertRaisesRegex(ValueError, "工作簿"):
            parse_records("courses", "bomb.xlsx", bytes(raw), 2025)

        corrupt = io.BytesIO()
        with ZipFile(corrupt, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("sheet.xml", b"hello world " * 50)
        corrupt_bytes = bytearray(corrupt.getvalue())
        offset = corrupt_bytes.index(b"sheet.xml") + len(b"sheet.xml")
        corrupt_bytes[offset:offset + 8] = b"\xff" * 8
        with self.assertRaisesRegex(ValueError, "工作簿"):
            parse_records("courses", "corrupt.xlsx", bytes(corrupt_bytes), 2025)

    def test_ics_rejects_dos_rrules_and_bounds_expansion(self):
        cases = [
            "DTSTART:00010101T080000Z\r\nRRULE:FREQ=DAILY;UNTIL=20241231T000000Z",
            "DTSTART:20250101T080000Z\r\nRRULE:FREQ=DAILY;BYMONTH=2;BYMONTHDAY=30",
            "DTSTART:20250101T080000Z\r\nRRULE:FREQ=DAILY;INTERVAL=7;BYDAY=TH",
            "DTSTART:20250101T200000Z\r\nRRULE:FREQ=DAILY;INTERVAL=7;BYDAY=TH",
            "DTSTART:20250101T080000Z\r\nRRULE:FREQ=MONTHLY;BYDAY=6MO",
            "DTSTART:20250101T080000Z\r\nRRULE:FREQ=DAILY;BYSETPOS=10",
            "DTSTART:20250101T080000Z\r\nRRULE:FREQ=DAILY;COUNT=25000",
        ]
        for body in cases:
            ics = (
                "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n"
                f"BEGIN:VEVENT\r\nUID:1\r\n{body}\r\nSUMMARY:Test\r\nEND:VEVENT\r\n"
                "END:VCALENDAR\r\n"
            ).encode("utf-8")
            started = time.monotonic()
            with self.subTest(body=body), self.assertRaises(ValueError):
                parse_records("courses", "dos.ics", ics, 2025)
            self.assertLess(time.monotonic() - started, 0.5)

        utc_cross_day = (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n"
            "BEGIN:VEVENT\r\nUID:3\r\nDTSTART:20250101T200000Z\r\nDTEND:20250101T210000Z\r\n"
            "RRULE:FREQ=DAILY;INTERVAL=7;BYDAY=WE;COUNT=5\r\nSUMMARY:跨时区研讨\r\nEND:VEVENT\r\n"
            "END:VCALENDAR\r\n"
        ).encode("utf-8")
        cross_rows = parse_records("courses", "cross.ics", utc_cross_day, 2025)
        self.assertEqual(len(cross_rows), 5)
        self.assertEqual(cross_rows[0]["day"], "2025-01-02")

        normal = (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n"
            "BEGIN:VEVENT\r\nUID:2\r\nDTSTART:20250217T080000Z\r\nDTEND:20250217T093500Z\r\n"
            "RRULE:FREQ=WEEKLY;BYDAY=MO\r\nSUMMARY:算法设计\r\nEND:VEVENT\r\n"
            "END:VCALENDAR\r\n"
        ).encode("utf-8")
        rows = parse_records("courses", "normal.ics", normal, 2025)
        self.assertGreater(len(rows), 40)
        self.assertEqual(rows[0]["name"], "算法设计")
