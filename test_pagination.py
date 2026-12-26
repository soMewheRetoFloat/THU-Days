import json
from pathlib import Path
import unittest

from app import CardQueryRejected, check_card_page


class CardPaginationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = json.loads(Path(__file__).with_name("sample_dining.json").read_bytes())

    def test_partial_overlap_does_not_accept_new_rows(self):
        middle = len(self.rows) // 2
        seen = set()
        check_card_page(self.rows[:middle], seen)
        first_page = seen.copy()
        with self.assertRaisesRegex(CardQueryRejected, "重复"):
            check_card_page(self.rows[middle - 1:][::-1], seen)
        self.assertEqual(seen, first_page)
        check_card_page(self.rows[middle:], seen)
        self.assertEqual(len(seen), len(self.rows))

    def test_rejects_overlap_with_earlier_pages(self):
        size = len(self.rows) // 3
        seen = set()
        check_card_page(self.rows[:size], seen)
        check_card_page(self.rows[size:2 * size], seen)
        with self.assertRaisesRegex(CardQueryRejected, "重复"):
            check_card_page(self.rows[2 * size:] + self.rows[:1], seen)
