"""用时记录 task_times.txt。全部离线。"""

import tempfile
import unittest
from pathlib import Path

from zmxy import core, protocol as p, timings


class TimingsTests(unittest.TestCase):
    def test_one_line_per_step_next_to_the_settings_file(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        who = core.Account("账号1 · 存档 2", p.ClientConfig(uid=1, username="u", record_index=1))
        timings.write(folder / "settings.json", who, "login", 1.234, 0, 1)
        timings.write(folder / "settings.json", who, "pet_collection", 0.311, 2, 0)
        timings.write(folder / "settings.json", who, "growth_road", 1.0, 3, 1)
        lines = (folder / timings.NAME).read_text(encoding="utf-8").splitlines()
        self.assertEqual([line[21:] for line in lines], [
            "账号1 · 存档 2  登录  [用时]  1.23 秒，来回 0 次",
            "账号1 · 存档 2  灵宠采集  [用时]  0.31 秒，来回 2 次",
            "账号1 · 存档 2  成长之路  [用时]  1.00 秒，来回 3 次，中途重新登录 1 次"])


if __name__ == "__main__":
    unittest.main()
