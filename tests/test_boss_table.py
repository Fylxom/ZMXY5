"""tools/boss_table.py 写的 人次明细.csv：别的玩家的昵称不能被表格软件当公式，读回来还是原样。用临时文件夹，不碰真的明细。"""

import csv
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
NAMES = ["=1+1", "+1", "-1", "@SUM(A1)", "\t=1", "\r=1", "\n=1", " =1", "'悟空", "''", "普通昵称", "a=b"]


@unittest.skipUnless(importlib.util.find_spec("numpy") and importlib.util.find_spec("openpyxl"), "没装 numpy / openpyxl")
class DetailCsv(unittest.TestCase):
    def test_names_are_never_formulas_and_read_back_unchanged(self):
        import boss_table
        with tempfile.TemporaryDirectory() as tmp:
            detail = Path(tmp) / "人次明细.csv"
            rows = [{"时间": f"{boss_table.START} 00:{i:02}", "房间": "1", "uid": i + 1, "昵称": n, "战力": boss_table.MIN_POWER, "在打秒数": boss_table.MIN_ON}
                    for i, n in enumerate(NAMES)]
            with mock.patch.object(boss_table, "OUT", Path(tmp)), mock.patch.object(boss_table, "DETAIL", detail):
                boss_table.save(rows)
                with detail.open(encoding="utf-8-sig", newline="") as f:
                    for cell in (r["昵称"] for r in csv.DictReader(f)):
                        self.assertNotRegex(cell, r"^\s*[=+\-@]")
                for _ in range(2):  # merged 读回来又写一遍：再读还是原样，不会越加越多
                    self.assertEqual([r["昵称"] for r in boss_table.merged([], set())[0]], NAMES)


if __name__ == "__main__":
    unittest.main()
