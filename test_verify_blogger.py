"""Checks for Blogger's public-feed timestamp precision."""

import unittest

from verify_blogger import publication_change


class PublicationTimeTests(unittest.TestCase):
    old = "2026-04-05T12:51:00.005+02:00"
    truncated = "2026-04-05T12:51:00.000+02:00"

    def test_exact_or_truncated_after_edit(self):
        self.assertEqual(publication_change(self.old, self.old, False), 0)
        self.assertEqual(publication_change(self.old, self.truncated, True), 5000)

    def test_other_time_changes_are_errors(self):
        for new, edited in (
            (self.truncated, False),
            ("2026-04-05T12:51:01.000+02:00", True),
            ("2026-04-05T12:51:00.004+02:00", True),
        ):
            with self.subTest(new=new), self.assertRaises(ValueError):
                publication_change(self.old, new, edited)
