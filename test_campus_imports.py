import csv
import io
import unittest
from datetime import datetime
from pathlib import Path

import recurring_ical_events
from openpyxl import Workbook

from campus_imports import parse_records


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
