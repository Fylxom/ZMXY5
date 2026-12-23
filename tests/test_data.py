"""读数据表（zmxy/data.py）：按名字找表、只读一行、只留要的列、换版本后不用旧缓存。全部离线。"""

import unittest
from unittest import mock

from zmxy import data


class DataTests(unittest.TestCase):
    def test_base_files_exist(self):
        self.assertTrue(data.TABLE_ROOT.is_dir())
        self.assertTrue(data.CLIENT_SWF.is_file())

    def test_lookup_by_name_ignores_number_prefix_and_case(self):
        self.assertEqual(data.path_of("Dungeon"), data.path_of("0082_Dungeon.json"))
        self.assertEqual(data.path_of("dungeon"), data.path_of("Dungeon"))

    def test_table_and_row(self):
        self.assertGreater(len(data.table("Dungeon")), 100)
        self.assertEqual(data.row("Dungeon", 30720)["name"], "琼芝星树")
        self.assertIsNone(data.row("Dungeon", -1))

    def test_northern_abyss_rows_present_in_baseline(self):
        # 旧版需要从 0928 表叠加的记录，现在基础表本身就带有
        self.assertIsNotNone(data.row("Dungeon", 1400113))
        self.assertIsNotNone(data.row("Prop", 101045121))

    def test_missing_table(self):
        with self.assertRaises(data.DataError):
            data.table("NoSuchTable")

    def test_switching_version_drops_cached_tables_and_results_derived_from_them(self):
        import json, tempfile
        from pathlib import Path

        calls = []

        @data.cached
        def names() -> tuple:
            calls.append(1)
            return tuple(r["name"] for r in data.table("Demo").values())

        keep = (data.TABLE_ROOT, data.BASELINE_ROOT)
        self.addCleanup(lambda: (data._derived.remove(names), data.use(*keep)))
        with tempfile.TemporaryDirectory() as tmp:
            for version, name in (("a", "旧"), ("b", "新")):
                (Path(tmp) / version).mkdir()
                (Path(tmp) / version / "0001_Demo.json").write_text(json.dumps({"1": {"name": name}}), encoding="utf-8")
            data.use(Path(tmp) / "a")
            self.assertEqual((names(), names(), len(calls)), (("旧",), ("旧",), 1))
            self.assertIs(data.table("Demo"), data.table("Demo"))  # 第二次不再读盘
            data.use(Path(tmp) / "b")
            self.assertEqual((names(), data.row("Demo", 1)["name"]), (("新",), "新"))

    def test_slim_keeps_only_the_asked_columns_and_not_the_whole_table(self):
        self.enterContext(mock.patch.dict(data._tables, clear=True))  # 同一进程里先跑的测试可能已经读过整表
        names = data.slim("Skill", "name")
        self.assertEqual(set(next(iter(names.values()))), {"name"})
        self.assertNotIn((data.TABLE_ROOT, "Skill"), data._tables)  # 40MB 的整表没有留在内存里
        self.assertIs(data.slim("Skill", "name"), names)  # 第二次不再读盘

    def test_slim_reuses_the_whole_table_when_it_is_already_loaded(self):
        import json, tempfile
        from pathlib import Path

        keep = (data.TABLE_ROOT, data.BASELINE_ROOT)
        self.addCleanup(lambda: data.use(*keep))
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "0001_Demo.json").write_text(json.dumps({"1": {"name": "甲", "cd": 3}}), encoding="utf-8")
            data.use(Path(tmp))
            data.table("Demo")
            (Path(tmp) / "0001_Demo.json").unlink()  # 整表已经常驻：换几组列都直接用它，不再读盘解析
            self.assertEqual((data.slim("Demo", "name"), data.slim("Demo", "cd")), ({"1": {"name": "甲"}}, {"1": {"cd": 3}}))


class SingleRowTests(unittest.TestCase):
    """只用几行时不解析整张表（data._Lines）：取到的内容、报错、换表后失效都和整张解析一样。"""

    ROWS = {"1": {"name": "甲\n  \"2\": {", "cd": 3, "sub": {"2": {"name": "里层的 2"}, "9": {}}}, "2": {"name": "乙"}, "孙": {"cd": 0, "s": []}}

    def setUp(self):
        import tempfile
        from pathlib import Path

        self.addCleanup(data.use, data.TABLE_ROOT, data.BASELINE_ROOT)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)

    def write(self, version, value, **style):
        import json

        (self.base / version).mkdir(exist_ok=True)
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, **(style or {"indent": 2}))
        (self.base / version / "0001_Demo.json").write_text(text, encoding="utf-8")
        return self.base / version

    def loaded(self):
        return (data.TABLE_ROOT, "Demo") in data._tables

    def test_one_row_is_read_without_parsing_the_whole_table(self):
        data.use(self.write("a", self.ROWS))
        for key, want in self.ROWS.items():
            self.assertEqual(data.row("Demo", key), want)
        self.assertIsNone(data.row("Demo", 9))  # 只在里层出现的键不算
        self.assertFalse(self.loaded())
        self.assertIs(data.row("Demo", 1), data.row("Demo", "1"))  # 第二次不再读盘
        self.assertEqual(data.table("Demo"), self.ROWS)

    def test_tables_in_other_layouts_are_parsed_whole(self):
        data.use(self.write("a", self.ROWS, separators=(",", ":")))  # 整张挤在一行
        self.assertEqual((data.row("Demo", 2), data.row("Demo", 9)), ({"name": "乙"}, None))
        self.assertTrue(self.loaded())
        data.use(self.write("b", {"1": {"cd": 1}, "2": {}, "3": 5}))  # 有的行是空的 / 不是对象
        self.assertEqual([data.row("Demo", n) for n in (1, 2, 3, 4)], [{"cd": 1}, {}, 5, None])
        data.use(self.write("c", [{"1": {}}]))
        self.assertIsNone(data.row("Demo", 1))

    def test_packaged_tables_are_read_by_row_too(self):
        """打包版的表不缩进、每条一行：一样只解析用到的那几行。"""
        import json

        text = data.compact_text(self.ROWS)
        self.assertEqual((json.loads(text), text.count("\n")), (self.ROWS, len(self.ROWS) + 1))
        for version, style in (("a", text), ("b", text.replace("\n", "\r\n"))):
            path = self.write(version, "")
            (path / "0001_Demo.json").write_bytes(style.encode("utf-8"))
            data.use(path)
            self.assertEqual([data.row("Demo", n) for n in (*self.ROWS, 9)], [*self.ROWS.values(), None])
            self.assertEqual(dict(data.slim("Demo", "cd")["1"]), {"cd": 3})
            self.assertFalse(self.loaded())
        for n, value in enumerate(({"1": {"cd": 1}, "2": 5}, {"1": {}, "2": {"cd": 2}}, {}, [{"1": {}}], {'引"号': {"cd": 1}})):  # 行不是对象、空行、空表、键要转义
            data.use(self.write(f"c{n}", data.compact_text(value)))
            self.assertEqual(data.table("Demo"), value)
            self.assertEqual({k: data.row("Demo", k) for k in value} if isinstance(value, dict) else data.row("Demo", 1), value if isinstance(value, dict) else None)

    def test_reading_many_rows_switches_to_the_whole_table(self):
        rows = {str(n): {"n": n} for n in range(data.ROW_READS + 5)}
        data.use(self.write("a", rows))
        self.assertEqual([data.row("Demo", n) for n in rows], list(rows.values()))
        self.assertTrue(self.loaded())

    def test_changing_tables_drops_rows_and_slim_columns(self):

        old, new = self.write("a", {"1": {"name": "旧"}}), self.write("b", {"1": {"name": "新"}})
        seen = lambda: (data.row("Demo", 1)["name"], data.slim("Demo", "name")["1"]["name"])  # noqa: E731
        data.use(old)
        self.assertEqual(seen(), ("旧", "旧"))
        with mock.patch.object(data, "TABLE_ROOT", new):  # 不经 use 直接换目录也不会拿到旧表的
            self.assertEqual(seen(), ("新", "新"))
        self.assertEqual(seen(), ("旧", "旧"))
        data.use(new)
        self.assertEqual(seen(), ("新", "新"))

    def test_growth_week_is_worked_out_again_after_changing_tables(self):
        from zmxy import state

        def table(version, latest):
            days = {name: f"2026/12/{28 if name == latest else n + 1}-23:59:59" for n, name in enumerate(state.GROWTH_WEEKS)}
            path = self.write(version, {str(n): {"name": f"{name}养成", "underTime": day} for n, (name, day) in enumerate(days.items())})
            (path / "0001_Demo.json").rename(path / "0001_Activity.json")
            return path

        first, second = table("a", state.GROWTH_WEEKS[0]), table("b", state.GROWTH_WEEKS[2])
        data.use(first)
        state.growth_ends().clear()  # 调用方改了拿到的结果，不影响下一次
        self.assertEqual((state.growth_table_week()[0], state.growth_table_week()[0]), (1, 1))
        data.use(second)
        self.assertEqual(state.growth_table_week()[0], 3)

    def test_structure_is_still_checked_against_the_bundled_tables(self):

        bundled, new = self.write("a", {"1": {"name": "甲", "cd": 1}}), self.write("b", {"1": {"name": "甲"}})
        data.use(new)
        self.assertEqual((data.row("Demo", 1), data.slim("Demo", "name")["1"]), ({"name": "甲"}, {"name": "甲"}))
        with mock.patch.object(data, "BASELINE_ROOT", bundled), mock.patch("zmxy.schema.breaking", return_value=["少了 cd"]):
            for read in (lambda: data.row("Demo", 1), lambda: data.slim("Demo", "name")):  # 不比结构时读过的行不能绕过检查
                with self.assertRaisesRegex(data.DataError, "少了 cd"):
                    read()

    def compared(self, new, bundled, name="Demo"):
        """重新打开程序一次（换上 new、以 bundled 为基准），读一行，返回这次和自带的表比了几张。"""
        from zmxy import schema

        with mock.patch("zmxy.schema.breaking", side_effect=schema.breaking) as breaking:
            data.use(new, bundled)
            data.row(name, 1), data.slim(name, "name"), data.table(name)
        return breaking.call_count

    def test_a_table_that_passed_is_not_compared_again_next_time(self):
        """打包版在游戏更新后每次打开都把新旧两版整张读出来比，多花一秒多：比过没问题的记在新表目录里。"""
        import os


        bundled, new = self.write("a", self.ROWS), self.write("b", data.compact_text(self.ROWS))
        self.assertEqual([self.compared(new, bundled) for _ in range(3)], [1, 0, 0])
        data.use(new, bundled)
        self.assertEqual((data.row("Demo", 2), data.slim("Demo", "cd")["1"], self.loaded()), ({"name": "乙"}, {"cd": 3}, False))  # 能按行读了
        self.assertEqual(self.compared(new, self.write("c", self.ROWS)), 1)  # 换了程序（自带的表换了地方）
        self.assertEqual(self.compared(new, bundled), 1)
        with mock.patch("zmxy.schema.RULE", 99):  # 判断规则改了
            self.assertEqual(self.compared(new, bundled), 1)
        self.assertEqual([self.compared(new, bundled) for _ in range(2)], [1, 0])
        os.utime(new / "0001_Demo.json", ns=(1, 1))  # 表文件动过
        self.assertEqual([self.compared(new, bundled) for _ in range(2)], [1, 0])
        for broken in ("", "[]", '{"baseline": 1}', '{"tables": '):  # 记录写坏了
            (new / data.PASSED).write_text(broken, encoding="utf-8")
            self.assertEqual([self.compared(new, bundled) for _ in range(2)], [1, 0])
        self.assertEqual(sorted(p.name for p in new.iterdir()), [data.PASSED, "0001_Demo.json"])

    def test_a_table_that_failed_is_compared_every_time(self):
        bundled, new = self.write("a", {"1": {"name": "甲", "cd": 1}}), self.write("b", data.compact_text({"1": {"name": "甲"}}))
        for _ in range(2):
            data.use(new, bundled)
            for read in (lambda: data.row("Demo", 1), lambda: data.slim("Demo", "name"), lambda: data.table("Demo")) * 2:
                with self.assertRaisesRegex(data.DataError, "Demo.cd：字段没了"):
                    read()
        self.assertFalse((new / data.PASSED).exists())

    def test_a_result_for_the_old_tables_is_not_recorded_on_the_new_ones(self):
        """后台正在比旧的那一版时界面换了表：结果不能算到新表头上（存下来就一直错了）。"""

        bundled, old = self.write("a", self.ROWS), self.write("b", self.ROWS)
        new = self.write("c", {"1": {"cd": 3}})
        data.use(old, bundled)
        with mock.patch("zmxy.schema.breaking", side_effect=lambda *a: data.use(new, bundled) or []):
            data.table("Demo")
        self.assertEqual((data._checked, (old / data.PASSED).exists(), (new / data.PASSED).exists()), ({}, False, False))

    def test_tables_in_use_are_compared_before_switching_to_the_new_ones(self):
        """新表下好、还没换上时先在后台比好：界面换表时不用再整张读两版。没用过的不管，没通过的照旧现比现报。"""
        import json
        from zmxy import schema

        bundled, new = self.write("a", self.ROWS), self.write("b", data.compact_text(self.ROWS))
        for n, name in enumerate(("Bad", "Text", "Idle", "Gone"), 2):
            (bundled / f"{n:04d}_{name}.json").write_text(json.dumps({"1": {"cd": 1}}), encoding="utf-8")
        for name, text in (("0002_Bad.json", '{"1": {"name": 1}}'), ("0003_Text.json", "<xml/>"), ("0004_Idle.json", '{"1": {"cd": 1}}'), ("0005_New.json", "{}")):
            (new / name).write_text(text, encoding="utf-8")
        with mock.patch.object(data, "_used", set()):
            data.use(bundled)
            data.row("Demo", 1), data.slim("Bad", "cd"), data.table("0003_Text.json"), data.table("Gone")
            data.check_ahead(new, bundled)
        self.assertEqual((data.TABLE_ROOT, data.BASELINE_ROOT, data._checked), (bundled, None, {}))   # 现在用着的一点没动
        self.assertEqual(list(json.loads((new / data.PASSED).read_text("utf-8"))["tables"]), ["demo"])
        self.assertEqual(self.compared(new, bundled), 0)
        data.use(new, bundled)
        self.assertEqual((data.row("Demo", 2), self.loaded()), ({"name": "乙"}, False))               # 换上就能按行读
        for _ in range(2):
            with self.assertRaisesRegex(data.DataError, "Bad.cd：字段没了"):
                data.row("Bad", 1)
        with mock.patch("zmxy.schema.breaking", side_effect=schema.breaking) as breaking:
            self.assertEqual(data.row("Idle", 1), {"cd": 1})
        self.assertEqual(breaking.call_count, 1)
        self.assertEqual(self.compared(self.write("c", self.ROWS), bundled), 1)                       # 只对比过的那一版算数
        self.assertEqual(self.compared(new, self.write("d", self.ROWS)), 1)

    def test_changing_tables_while_comparing_ahead_records_nothing_wrong(self):
        import json

        bundled, new = self.write("a", self.ROWS), self.write("b", self.ROWS)
        other = self.write("c", [1])  # 和自带的结构不一样
        data.use(bundled)
        data.row("Demo", 1)
        for then in (other, new):  # 比到一半界面换上了别的一版 / 正在比的这一版
            with mock.patch.object(data, "_used", {"demo"}), mock.patch("zmxy.schema.breaking", side_effect=lambda *a: data.use(then, bundled) or []):
                data.check_ahead(new, bundled)
            self.assertEqual((data.TABLE_ROOT, data._checked, (other / data.PASSED).exists()), (then, {}, False))
            self.assertEqual(json.loads((new / data.PASSED).read_text("utf-8"))["baseline"], str(bundled))
            (new / data.PASSED).unlink()
        data.use(other, bundled)
        self.assertRaises(data.DataError, data.row, "Demo", 1)
        data.check_ahead(new, bundled)  # 旧的一版没通过，不影响新的一版；反过来也一样
        self.assertEqual((data._checked["demo"] != "", (other / data.PASSED).exists(), self.compared(new, bundled)), (True, False, 0))

    def test_failing_to_write_the_record_does_not_matter(self):
        from pathlib import Path

        bundled, new = self.write("a", self.ROWS), self.write("b", self.ROWS)
        with mock.patch.object(Path, "write_text", side_effect=PermissionError):
            self.assertEqual([self.compared(new, bundled) for _ in range(2)], [1, 1])

    def test_damaged_or_missing_files_still_raise(self):
        import json

        good = json.dumps(self.ROWS, ensure_ascii=False, indent=2)
        data.use(self.write("a", good[:-20]))  # 写到一半
        self.assertRaises(ValueError, data.row, "Demo", 1)
        self.assertRaises(ValueError, data.slim, "Demo", "name")
        data.use(self.write("b", good.replace('"cd": 3', '"cd": ')))  # 要用的那一行坏了
        self.assertRaises(ValueError, data.row, "Demo", 1)
        self.assertRaises(ValueError, data.slim("Demo", "cd").get, "1")
        for read in (lambda: data.row("NoSuch", 1), lambda: data.slim("NoSuch", "name")):
            self.assertRaises(data.DataError, read)

    def test_slim_looks_like_the_full_columns(self):
        data.use(self.write("a", self.ROWS))
        want = {"1": {"cd": 3}, "2": {}, "孙": {"cd": 0}}
        one = data.slim("Demo", "cd")
        self.assertEqual((one.get("1"), one.get("9"), "2" in one, "9" in one, len(one), list(one)), ({"cd": 3}, None, True, False, 3, list(want)))
        self.assertEqual((dict(one.items()), list(one.values()), one), (want, list(want.values()), want))
        self.assertFalse(self.loaded())


if __name__ == "__main__":
    unittest.main()
