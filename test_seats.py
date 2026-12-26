import unittest

import httpx

from campus_http import ServiceError
from library_seats import BOOKINGS, CHECK_SIZE, PAGE_SIZE, _booking_target, _needs_confirmation


class SeatPaginationTests(unittest.TestCase):
    def test_empty_list_requires_comparison(self):
        self.assertTrue(_needs_confirmation(PAGE_SIZE, 0, 0, None, None, False))
        self.assertTrue(_needs_confirmation(PAGE_SIZE, 0, 0, 0, 0, False))

    def test_last_full_page_requires_evidence(self):
        for size in (PAGE_SIZE, CHECK_SIZE):
            for previous in (0, size):
                with self.subTest(size=size, previous=previous):
                    self.assertTrue(_needs_confirmation(size, previous, size, None, None, False))
                    self.assertFalse(_needs_confirmation(size, previous, size, previous + size, None, False))
                    self.assertFalse(_needs_confirmation(size, previous, size, None, previous // size + 1, False))
                    self.assertFalse(_needs_confirmation(size, previous, size, None, None, True))
                    self.assertFalse(_needs_confirmation(size, previous, size - 1, None, None, False))

    def test_incomplete_pages_are_rejected(self):
        with self.assertRaises(ServiceError):
            _needs_confirmation(PAGE_SIZE, PAGE_SIZE, 0, None, None, False)
        with self.assertRaises(ServiceError):
            _needs_confirmation(PAGE_SIZE, 0, PAGE_SIZE - 1, None, None, True)
        with self.assertRaises(ServiceError):
            _needs_confirmation(PAGE_SIZE, 0, PAGE_SIZE, PAGE_SIZE + 1, None, False)
        with self.assertRaises(ServiceError):
            _needs_confirmation(PAGE_SIZE, 0, PAGE_SIZE, PAGE_SIZE, None, True)

    def test_comparison_preserves_its_own_page_size(self):
        first = httpx.URL(BOOKINGS, params={"r": CHECK_SIZE})
        second = _booking_target(first, f"/user/index/book/r/{CHECK_SIZE}/p/2", 2)
        third = _booking_target(second, "/user/index/book?p=3", 3)
        self.assertEqual(third.params["r"], str(CHECK_SIZE))
        self.assertNotIn("status", third.params)
        with self.assertRaises(ServiceError):
            _booking_target(first, f"/user/index/book/r/{PAGE_SIZE}/p/2", 2)
