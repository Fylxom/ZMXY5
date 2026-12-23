"""外面来的值对不对的小判断（zmxy/checks.py）。"""

import unittest

from zmxy.checks import SLOTS, is_slot, whole


class CheckTests(unittest.TestCase):
    def test_whole_numbers(self):
        for good in (0, 5, -3):
            self.assertTrue(whole(good))
        for bad in (True, False, 1.0, "1", None, [1]):
            self.assertFalse(whole(bad), bad)
        self.assertEqual([n for n in range(-1, 9) if whole(n, 0, 6)], [0, 1, 2, 3, 4, 5, 6])
        self.assertEqual([n for n in range(-1, 3) if whole(n, 1)], [1, 2])

    def test_slots_are_one_to_eight(self):
        self.assertEqual([n for n in range(-1, 12) if is_slot(n)], list(SLOTS))
        for bad in (True, "1", None, 1.0):
            self.assertFalse(is_slot(bad), bad)


if __name__ == "__main__":
    unittest.main()
