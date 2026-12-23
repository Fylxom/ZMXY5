"""设置文件（zmxy/store.py）：读写、加密、账号级任务、定时和按登录名记的表、写错的设置怎么挡。全部离线，用临时文件夹。"""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from tests.support import fake_dpapi, with_rows
from zmxy import data, globalcfg, servertime, store, timeplan


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "s" / "settings.json"
        patcher = mock.patch.object(store, "dpapi", fake_dpapi)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_seal_unseal_roundtrip_and_empty(self):
        sealed = store.seal("p@ss")
        self.assertTrue(sealed.startswith(store.PREFIX))
        self.assertNotIn("p@ss", sealed)
        self.assertEqual(store.unseal(sealed), "p@ss")
        self.assertEqual(store.seal(""), "")
        self.assertEqual(store.unseal("plain"), "")  # 不是密文就当没有

    def test_unseal_failure_returns_empty(self):
        with mock.patch.object(store, "dpapi", side_effect=OSError("x")):
            self.assertEqual(store.unseal(store.PREFIX + "AAAA"), "")
        self.assertEqual(store.unseal(store.PREFIX + "!!notbase64!!"), "")

    def test_secrets_stored_separately_and_never_plain_on_disk(self):
        s = store.Store(self.path)
        acc = {"username": "u"}
        s.set_secret(acc, "password", "PW1")
        s.set_secret(acc, "second_password", "PW2")
        s.set_secret(acc, "cookie", "sid=C")
        s.accounts.append(acc)
        s.save()
        raw = self.path.read_text(encoding="utf-8")
        for plain in ("PW1", "PW2", "sid=C"):
            self.assertNotIn(plain, raw)
        again = store.Store(self.path).accounts[0]
        self.assertEqual(store.Store(self.path).get_secret(again, "password"), "PW1")
        self.assertEqual(store.Store(self.path).get_secret(again, "second_password"), "PW2")
        self.assertEqual(store.Store(self.path).get_secret(again, "cookie"), "sid=C")

    def test_undecryptable_secret_keeps_original_ciphertext_on_disk(self):
        s = store.Store(self.path)
        acc = {"username": "u"}
        s.set_secret(acc, "password", "PW1")
        s.accounts.append(acc)
        s.save()
        original = json.loads(self.path.read_text(encoding="utf-8"))["accounts"][0]["password"]
        with mock.patch.object(store, "dpapi", side_effect=OSError("other user")):
            s2 = store.Store(self.path)
            self.assertEqual(s2.get_secret(s2.accounts[0], "password"), "")
            s2.to_account(s2.accounts[0])  # 读取不应改写密文
            s2.save()
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["accounts"][0]["password"], original)

    def test_slot_ui_1_to_8_maps_to_protocol_0_to_7(self):
        s = store.Store(self.path)
        for ui, proto in ((1, 0), (3, 2), (8, 7), ("5", 4)):
            self.assertEqual(s.to_account({"username": "u"}, None, ui).config.record_index, proto)
        self.assertEqual(s.to_account({"username": "u"}).config.record_index, 0)  # 默认存档 1

    def test_saves_do_not_share_settings(self):
        s = store.Store(self.path)
        acc = {"username": "u", "name": "n"}
        s.save_cfg(acc, 1).update(tasks=["growth_road"], options={"dungeon_main": {"x": 1}}, no_pickup=["exp"])
        s.save_cfg(acc, 2).update(tasks=["pet_elf"])
        one, two = s.to_account(acc, None, 1), s.to_account(acc, None, 2)
        self.assertEqual((one.tasks, one.no_pickup, one.options, one.name), (("growth_road",), frozenset({"exp"}), {"dungeon_main": {"x": 1}}, "n · 存档 1"))
        self.assertEqual((two.tasks, two.no_pickup, two.options), (("pet_elf",), frozenset(), {}))
        self.assertEqual(s.active_slots(acc), [1, 2])
        self.assertEqual([(a.config.record_index, a.tasks) for a in s.run_accounts(acc)], [(0, ("growth_road",)), (1, ("pet_elf",))])
        self.assertEqual(s.run_accounts(acc, slots=[2])[0].tasks, ("pet_elf",))
        self.assertEqual(s.to_account(acc, None, 3).tasks, ())  # 没设置过的存档是空的，且不会被创建
        self.assertNotIn("3", acc["saves"])

    def test_one_shot_toggles_reset_in_their_own_storage_scope(self):
        s = store.Store(self.path)
        acc = {"username": "u"}
        s.accounts.append(acc)
        s.save_cfg(acc, 2).setdefault("options", {})["task"] = {
            "levels": [1], "skip_gold": True, "other": True,
        }
        s.wide_cfg("u", "world_boss").setdefault("options", {})["world_boss"] = {
            "levels": [2], "skip_gold": True, "mode": "mid",
        }

        self.assertTrue(s.reset_one_shot_toggles(acc, 2, "task", ("skip_gold",)))
        self.assertTrue(s.reset_one_shot_toggles(acc, 2, "world_boss", ("skip_gold",), account_wide=True))
        self.assertFalse(s.reset_one_shot_toggles(acc, 2, "world_boss", ("skip_gold",), account_wide=True))
        s.save()

        loaded = store.Store(self.path)
        saved = loaded.accounts[0]
        self.assertFalse(loaded.save_view(saved, 2)["options"]["task"]["skip_gold"])
        self.assertEqual(loaded.save_view(saved, 2)["options"]["task"], {
            "levels": [1], "skip_gold": False, "other": True,
        })
        self.assertEqual(loaded.wide_options("u", ["world_boss"])["world_boss"], {
            "levels": [2], "skip_gold": False, "mode": "mid",
        })

    def test_account_profile_is_shared_by_saves_and_persisted(self):
        s = store.Store(self.path)
        acc = {"username": "u", "name": "n"}
        s.accounts.append(acc)
        one, two = s.to_account(acc, None, 1), s.to_account(acc, None, 2)

        self.assertIs(one.account_profile, two.account_profile)
        one.account_profile["game_high_jump_score"] = 117
        s.save()

        loaded = store.Store(self.path)
        self.assertEqual(loaded.account_profile("u"), {"game_high_jump_score": 117})

        s.reset_save(acc, 1)
        self.assertEqual(s.account_profile("u"), {"game_high_jump_score": 117})
        s.reset_account(acc)
        self.assertEqual(s.account_profile("u"), {})

    def test_switch_off_clears_only_those_tasks_in_every_save(self):
        s = store.Store(self.path)
        a, b = {"username": "u", "name": "n"}, {"username": "v", "name": "m"}
        s.accounts.extend([a, b])
        s.save_cfg(a, 1).update(tasks=["cloud_ladder", "pet_elf"])
        s.save_cfg(a, 2).update(tasks=["pet_elf"])
        s.save_cfg(b, 3).update(tasks=["mid_autumn_bobing", "cloud_ladder"])
        s.switch_off(["cloud_ladder", "mid_autumn_bobing"])
        self.assertEqual([s.save_view(a, 1)["tasks"], s.save_view(a, 2)["tasks"], s.save_view(b, 3)["tasks"]], [["pet_elf"], ["pet_elf"], []])
        s.save_cfg(a, 2)["tasks"].append("cloud_ladder")
        s.switch_off(["cloud_ladder"], (b, 3))  # 只关一个存档（云梯走到终点）：别的账号/存档不动
        s.switch_off(["cloud_ladder"], (a, 9))  # 没设置过的存档：不出错、不创建
        self.assertEqual((s.save_view(a, 2)["tasks"], "9" in a["saves"]), (["pet_elf", "cloud_ladder"], False))
        s.switch_off(["cloud_ladder"], (a, 2))
        self.assertEqual(s.save_view(a, 2)["tasks"], ["pet_elf"])
        s.save_cfg(a, 1)["tasks"].append("cloud_ladder")  # 不锁定：之后手动打开照样保存、执行
        self.assertEqual(s.to_account(a, None, 1).tasks, ("pet_elf", "cloud_ladder"))

    def test_game_tls_matches_old_client(self):
        c = store.Store(self.path).to_account({"username": "u"}).config
        self.assertFalse(c.tls_verify)
        self.assertEqual(c.tls_server_name, "g2-zm5.4399zmxy.com")

    def test_to_account_defaults_and_cookie_callback(self):
        s = store.Store(self.path)
        cb = mock.Mock()
        a = s.to_account({"username": "u", "saves": {"1": {"tasks": ["alliance"]}}}, cb)
        self.assertEqual(a.name, "u · 存档 1")
        self.assertEqual(a.tasks, ("alliance",))
        self.assertIs(a.on_cookie, cb)

    def test_corrupt_or_wrong_shape_file_falls_back_to_empty(self):
        self.path.parent.mkdir(parents=True)
        for text in ("{not json", json.dumps({"accounts": "x"}), "[]"):
            self.path.write_text(text, encoding="utf-8")
            self.assertEqual(store.Store(self.path).accounts, [])

    def test_save_is_atomic_and_leaves_no_tmp(self):
        s = store.Store(self.path)
        s.accounts.append({"username": "u"})
        s.save()
        self.assertFalse(self.path.with_suffix(".tmp").exists())
        self.assertEqual(store.Store(self.path).accounts, [{"username": "u"}])

    def test_save_waits_for_another_program_reading_the_file(self):
        """保存时别的程序正读着设置文件（杀毒、备份、每分钟唤起的定时进程），Windows 不让换文件：等它读完再换，不能报错丢掉这次改动。"""
        s = store.Store(self.path)
        s.save()
        s.accounts.append({"username": "u"})
        reader = open(self.path, "rb")  # 真的占着：Windows 上直接换会报 PermissionError
        naps = []

        def nap(seconds):
            naps.append(seconds)
            reader.close()
        with mock.patch.object(store.time, "sleep", nap):
            s.save()
        reader.close()
        self.assertEqual(len(naps), 1 if os.name == "nt" else 0)
        self.assertEqual(store.Store(self.path).accounts, [{"username": "u"}])
        with mock.patch.object(store.os, "replace", side_effect=PermissionError(5, "一直占着")), mock.patch.object(store.time, "sleep"), \
                self.assertRaises(PermissionError):
            s.save()  # 一直换不上：报错，不能当成存好了

    def test_load_and_save_keep_data_as_is(self):
        """读写原样：不在读写时顺手清理旧设置（调试阶段不留迁移代码）。"""
        data = {"accounts": [{"username": "u", "saves": {"1": {"options": {"pvp_match": {"times": 3}, "pet_brawl": {"times": 1}}}}}],
                "theme": "dark"}
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps(data), encoding="utf-8")
        s = store.Store(self.path)
        self.assertEqual(s.data, data)
        s.save()
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), data)

    def test_locked_settings_file_is_not_read_as_empty(self):
        """设置文件被别的程序占着读不了：多读几次，还不行就报错，不能拿空设置接着用（下次保存会盖掉全部账号）；没有文件 = 第一次用。"""
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps({"accounts": [{"username": "u"}]}), encoding="utf-8")
        real = Path.read_bytes
        tries = []

        def locked(path):
            if path == self.path:
                tries.append(1)
                raise PermissionError(32, "另一个程序正在使用此文件")
            return real(path)

        with mock.patch.object(Path, "read_bytes", locked), mock.patch.object(store.time, "sleep"):
            with self.assertRaises(store.StoreUnreadable):
                store.Store(self.path)
        self.assertEqual(len(tries), store.Store.READ_TRIES)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"accounts": [{"username": "u"}]})
        flaky = iter([PermissionError(32, "占用"), None])

        def once(path):
            if path == self.path and (err := next(flaky, None)):
                raise err
            return real(path)

        with mock.patch.object(Path, "read_bytes", once), mock.patch.object(store.time, "sleep"):
            self.assertEqual(store.Store(self.path).accounts, [{"username": "u"}])  # 短暂占用：再读一次就好
        self.assertEqual(store.Store(self.path.with_name("none.json")).accounts, [])

    def test_unreadable_settings_file_is_kept_aside(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            path.write_bytes(b'{"accounts": [{"username": "u"')  # 写了一半
            saved = store.Store(path)
            self.assertEqual(saved.accounts, [])
            self.assertEqual(path.with_suffix(".bad").read_bytes(), b'{"accounts": [{"username": "u"')
            saved.save()  # 之后的保存不影响那份备份
            self.assertTrue(path.with_suffix(".bad").exists())

    def test_missing_settings_file_leaves_nothing_behind(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            store.Store(path)
            self.assertEqual(list(Path(tmp).iterdir()), [])


class WideTaskTests(unittest.TestCase):
    """账号级任务：按登录账号保存（同账号各存档共用，用户明确要求），存档独立选择，与界面选中的存档无关。"""

    WIDE = {"alliance": True, "vip_gift": False}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.s = store.Store(Path(self.tmp.name) / "settings.json")
        self.s.accounts[:] = [{"name": "a1", "username": "u", "saves": {"1": {"tasks": ["alliance", "pet_elf"]}}},
                              {"name": "a2", "username": "u", "saves": {"2": {"tasks": ["pet_elf"]}}},
                              {"name": "b", "username": "v"}]

    def run_accounts(self, entries, only=None):
        return self.s.wide_accounts(entries, self.WIDE, lambda a: None, only)

    def test_chosen_save_is_independent_of_selected_entry(self):
        self.s.wide_cfg("u", "alliance", True)["record"] = 5       # 选了 5，界面里根本没有存档 5 的条目
        for entries in ([self.s.accounts[0]], [self.s.accounts[1]]):
            out = self.run_accounts(entries)
            self.assertEqual([(a.config.record_index, a.tasks) for a in out], [(4, ("alliance",))])

    def test_one_run_item_per_login_and_save_and_default_on_only(self):
        out = self.run_accounts(self.s.accounts)                    # vip_gift 默认不执行，a1/a2 同账号只出一份
        self.assertEqual([(a.name, a.tasks) for a in out], [("a1 · 账号级 · 存档 1", ("alliance",)), ("b · 账号级 · 存档 1", ("alliance",))])
        self.s.wide_cfg("u", "vip_gift")["on"] = True
        self.s.wide_cfg("u", "vip_gift")["record"] = 2
        out = self.run_accounts([self.s.accounts[0]])
        self.assertEqual([(a.config.record_index, a.tasks) for a in out], [(0, ("alliance",)), (1, ("vip_gift",))])

    def test_multi_save_picks_the_save_by_weekday(self):
        cfg = self.s.wide_cfg("u", "alliance", True)
        cfg.update(record=5, week=[1, 2, 3, 4, 5, 6, 7])
        self.assertEqual([self.s.wide_record(cfg, d) for d in (0, 6)], [5, 5])       # 开关没开：仍用单个存档
        cfg["multi"] = True
        self.assertEqual([self.s.wide_record(cfg, d) for d in range(7)], [1, 2, 3, 4, 5, 6, 7])  # 周一…周日
        with mock.patch.object(store.Store, "wide_record", staticmethod(lambda c, weekday=None: 3)):
            out = self.run_accounts([self.s.accounts[0]])
        self.assertEqual([(a.name, a.config.record_index) for a in out], [("a1 · 账号级 · 存档 3", 2)])
        cfg["week"] = [1, 2, 99]                                                      # 设置坏了：退回单个存档
        self.assertEqual(self.s.wide_record(cfg, 2), 5)

    def test_reset_account_clears_every_save_and_wide_settings_but_keeps_login(self):
        st = store.Store.__new__(store.Store)
        acc = {"username": "u1", "name": "大号", "saves": {"1": {"tasks": ["a"], "profile": {"lv": 9}}, "3": {"options": {"x": 1}, "resume": ["a"]}}}
        st.data = {"accounts": [acc], "wide": {"u1": {"vip_gift": {"on": True, "record": 3}}, "u2": {"vip_gift": {"on": True, "record": 2}}}}
        st.reset_account(acc)
        self.assertEqual(acc, {"username": "u1", "name": "大号", "saves": {"1": {}, "3": {}}})
        self.assertEqual(st.data["wide"], {"u2": {"vip_gift": {"on": True, "record": 2}}})

    def test_account_wide_tasks_ignore_save_tidy(self):
        """账号级执行项（含单项执行和断点继续）不继承所选存档的同物归库设置。"""
        acc = self.s.accounts[0]
        acc["saves"]["1"]["tidy"] = {"on": True, "every": 0}
        acc["saves"]["2"] = {"tidy": {"on": True, "every": 2}}
        self.s.wide_cfg("u", "vip_gift")["on"] = True
        self.s.wide_cfg("u", "vip_gift")["record"] = 2
        out = self.run_accounts([acc])
        self.assertEqual([(a.tasks, a.tidy) for a in out], [(("alliance",), None), (("vip_gift",), None)])
        self.s.wide_cfg("u", "vip_gift")["record"] = 1
        out = self.run_accounts([acc])
        self.assertEqual([(a.tasks, a.tidy) for a in out], [(("alliance", "vip_gift"), None)])
        self.assertEqual([a.tidy for a in self.run_accounts([acc], only="vip_gift")], [None])
        acc["saves"]["1"]["resume"] = ["alliance"]
        self.assertEqual([a.tidy for a in self.s.resume_accounts(self.WIDE, lambda a: None)], [None])
        acc["saves"]["1"]["resume"] = ["alliance", "vip_gift"]
        self.assertEqual([a.tidy for a in self.s.resume_accounts(self.WIDE, lambda a: None)], [None])
        acc["saves"]["1"]["resume"] = ["pet_elf"]
        resumed = self.s.resume_accounts(self.WIDE, lambda a: None)
        self.assertEqual([(a.tasks, a.tidy) for a in resumed], [(("pet_elf",), 0)])
        self.assertEqual(self.s.to_account(acc, None, 1).tidy, 0)  # 普通存档任务继续使用该存档的设置

    def test_only_ignores_switch(self):
        self.s.wide_cfg("u", "alliance", True)["on"] = False
        out = self.run_accounts([self.s.accounts[0]], only="alliance")
        self.assertEqual([a.tasks for a in out], [("alliance",)])


class TimerTests(unittest.TestCase):
    """按开放时段的定时项（globalcfg 存设置、timeplan 管到点）：每个时段只做一次，到点时选中的存档一起排队，账号级任务只选账号。
    通天河按国庆那几周的表来：每天都开放（平时只有周末）。"""

    def setUp(self):
        first = data.row("Common", 1)["openTimeTongtian"]
        every_day = with_rows(OpenTime={first + day: {"isOpen": 1, "time": "12:00:00-15:00:00;19:00:00-22:00:00"} for day in range(7)})
        every_day.start()
        self.addCleanup(every_day.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.s = store.Store(Path(self.tmp.name) / "settings.json")
        self.s.accounts[:] = [{"name": "a", "username": "u", "saves": {}}]
        self.s.data["global"] = {
            "pvp_match": {"on": True, "session": "evening", "delay": 5, "accounts": {"u": {"slots": [1, 3]}}},
            "pet_brawl": {"on": False, "session": "both", "delay": 0, "accounts": {"u": {"slots": [1]}}},
            "tongtian_hire": {"on": True, "session": "evening", "delay": 10, "accounts": {"u": {"on": True}}}}

    def cfg(self, tid):
        return self.s.data["global"][tid]

    def at(self, hour, minute, day=8):
        """到点的 [(存档, 任务)]（账号级的存档是 None），和界面排队的展开方式一样。"""
        return [(slot, item) for item in globalcfg.due(self.s, datetime(2026, 10, day, hour, minute))
                for _acc, slots in globalcfg.targets(self.s, item) for slot in slots]

    def test_parse_clock(self):
        self.assertEqual([store.parse_clock(t) for t in ("20:30", "8:05", " 00:00 ", "20：30")], [1230, 485, 0, 1230])
        self.assertEqual([store.parse_clock(t) for t in ("", None, "20:3", "2030", "24:00", "12:60", "a:bc")], [None] * 7)

    def test_windows_from_tables(self):
        self.assertEqual(timeplan.windows("pvp_match", 0), [timeplan.Window(720, 840), timeplan.Window(1140, 1260)])
        self.assertEqual(timeplan.parse_windows("12:00:00-14:00"), [])  # 读不懂就整个不认

    def test_malformed_settings_never_fire(self):
        self.s.data["global"].update({"removed_task": {"on": True, "session": "noon"}, "uid_lookup": {"on": True, "session": "noon"}})
        self.cfg("pvp_match")["on"] = "true"
        self.cfg("tongtian_hire")["accounts"] = {"u": {"on": "yes"}}
        self.assertEqual(self.at(19, 30), [])
        self.assertNotIn("uid_lookup", timeplan.TIMER_IDS)
        self.cfg("pvp_match").update(on=True, accounts={"u": {"slots": [0, 9, True, "2"]}})  # 没有一个是 1–8 的存档
        self.assertEqual(self.at(19, 30, day=9), [])

    def test_fires_once_per_window_after_delay(self):
        self.assertEqual(self.at(19, 4), [])
        self.assertEqual(self.at(19, 5), [(1, "pvp_match"), (3, "pvp_match")])  # 晚上场开场后 5 分钟，选中的存档一起
        self.assertEqual(self.at(19, 9), [])
        self.assertEqual(self.at(19, 10), [(None, "tongtian_hire")])  # 账号级：存档由页面上它自己的设置决定
        self.assertEqual(self.at(20, 0), [])  # 这个时段做过了
        self.assertEqual(self.at(19, 30, day=9), [(1, "pvp_match"), (3, "pvp_match"), (None, "tongtian_hire")])  # 第二天，晚开机也补做

    def test_catch_up_until_window_end(self):
        self.assertEqual(self.at(20, 54), [(1, "pvp_match"), (3, "pvp_match"), (None, "tongtian_hire")])  # 21 点结束前 5 分钟还算
        self.assertEqual(self.at(20, 56, day=9), [(None, "tongtian_hire")])  # 斗神大会来不及了；通天河到 22 点
        self.assertEqual(self.at(21, 56, day=10), [])  # 22 点结束前 5 分钟以后都不开始

    def test_both_sessions(self):
        self.cfg("pet_brawl")["on"] = True
        self.assertIn((1, "pet_brawl"), self.at(12, 0))
        self.assertNotIn((1, "pet_brawl"), self.at(13, 0))
        self.assertIn((1, "pet_brawl"), self.at(20, 0))  # 中午没打完的晚上接着打
        self.assertEqual(self.cfg("pet_brawl")["done"], {"day": "2026-10-08", "windows": [0, 1]})

    def test_tongtian_follows_table_open_days(self):
        with mock.patch.object(timeplan, "_open_time", return_value=[]):  # 平时的表：工作日不开
            self.assertNotIn((None, "tongtian_hire"), self.at(19, 30))
        self.assertIn((None, "tongtian_hire"), self.at(19, 30))  # 国庆那版的表：每天开

    def test_escort_starts_until_last_minute(self):
        self.s.data["global"] = {"tongtian_escort": {"on": True, "session": "noon", "delay": 0, "accounts": {"u": {"on": True}}}}
        self.assertEqual([t for _s, t in self.at(14, 53)], ["tongtian_escort"])  # 还剩 7 分钟：能发一条是一条
        self.assertEqual([t for _s, t in self.at(14, 59, day=9)], [])  # 最后 1 分钟不再开始

    def test_open_until_is_end_of_current_window(self):
        cn = servertime.CN
        at = lambda h, m: datetime(2026, 10, 1, h, m, tzinfo=cn).timestamp()
        self.assertEqual(timeplan.open_until("tongtian_escort", at(14, 53)), at(15, 0))
        self.assertIsNone(timeplan.open_until("tongtian_escort", at(15, 0)))
        self.assertIsNone(timeplan.open_until("tongtian_escort", None))

    def test_world_boss_weekend_split_at_15(self):
        """周末一整段 9–21 点：中午 9–15、晚上 15–21；“都做”= 中午做了晚上不做，中午没做才晚上做。"""
        W = timeplan.WORLD
        sat = lambda h, m: datetime(2026, 11, 7, h, m)  # 周六
        with mock.patch.object(timeplan, "windows", return_value=[timeplan.Window(540, 1260)]):
            self.assertEqual(timeplan.sessions(W, 5), ([timeplan.Window(540, 900), timeplan.Window(900, 1260)], True))
            cfg = lambda session: {"on": True, "session": session, "delay": 5, "weekdays": [5]}
            noon, evening, both = cfg("noon"), cfg("evening"), cfg("both")
            self.assertFalse(timeplan.due(W, evening, sat(9, 30)))
            self.assertFalse(timeplan.due(W, evening, sat(15, 4)))
            self.assertTrue(timeplan.due(W, evening, sat(15, 5)))
            self.assertTrue(timeplan.due(W, noon, sat(9, 5)))
            self.assertFalse(timeplan.due(W, noon, sat(15, 5)))
            self.assertTrue(timeplan.due(W, both, sat(9, 5)))
            self.assertFalse(timeplan.due(W, both, sat(15, 5)))  # 中午场做过了
            late = cfg("both")
            self.assertTrue(timeplan.due(W, late, sat(16, 0)))  # 中午关机没做：晚上做
            self.assertFalse(timeplan.due(W, late, sat(17, 0)))
            lost = cfg("both")  # 2026-12-05：中午场排上队，一直没联网放弃了 → 晚上场照做
            self.assertTrue(timeplan.due(W, lost, sat(12, 3)))
            timeplan.gave_up(W, lost, sat(12, 3))
            self.assertTrue(timeplan.due(W, lost, sat(15, 5)))
        self.assertEqual(timeplan.sessions("pvp_match", 0), (timeplan.windows("pvp_match", 0), False))  # 别的任务不劈

    def test_world_boss_needs_weekdays(self):
        self.s.data["global"] = {"world_boss": {"on": True, "session": "noon", "delay": 0, "weekdays": [], "accounts": {"u": {"on": True}}}}
        self.assertFalse(globalcfg.enabled(self.s))
        self.assertEqual(self.at(12, 30, day=12), [])
        self.cfg("world_boss")["weekdays"] = [0, 5]
        self.assertEqual(self.at(12, 30, day=12), [(None, "world_boss")])  # 周一 12–15
        self.assertEqual(self.at(12, 30, day=13), [])  # 周二没选
        self.assertEqual(self.at(9, 30, day=17), [(None, "world_boss")])  # 周六 9–21 点

    def test_apply_any_time_in_period_once_per_week(self):
        self.s.data["global"] = {"arena_apply": {"on": True, "accounts": {"u": {"slots": [1]}}}}
        self.assertEqual(self.at(15, 59, day=9), [])  # 周五 16 点前
        self.assertEqual(self.at(20, 0, day=10), [(1, "arena_apply")])  # 周五关机：周六开机照样报
        self.assertEqual(self.at(10, 0, day=11), [])  # 这一届报过了
        self.assertEqual(self.at(22, 0, day=11), [])  # 周日 22 点报名结束
        self.assertEqual(self.at(16, 0, day=16), [(1, "arena_apply")])  # 下一届

    def test_retry_after_network_failure_per_save(self):
        """网络失败按“登录名#存档”各约各的：存档 1 失败只重试存档 1。"""
        self.cfg("tongtian_hire")["on"] = False
        cfg = self.cfg("pvp_match")
        retries = lambda h, m: globalcfg.retries_due(self.s, datetime(2026, 10, 8, h, m))
        self.assertEqual(self.at(19, 5), [(1, "pvp_match"), (3, "pvp_match")])
        key = globalcfg.retry_key("u", 1)
        self.assertEqual(globalcfg.split_key(key), ("u", 1))
        self.assertEqual(timeplan.schedule_retry("pvp_match", cfg, key, datetime(2026, 10, 8, 19, 6)), "19:11")
        self.assertEqual(retries(19, 10), [])
        self.assertEqual(retries(19, 11), [("pvp_match", key)])
        self.assertEqual(retries(19, 12), [])
        self.assertEqual(self.at(19, 12), [])  # 时段本身已经做过
        self.assertEqual(timeplan.schedule_retry("pvp_match", cfg, key, datetime(2026, 10, 8, 19, 12)), "19:27")
        self.assertEqual(timeplan.schedule_retry("pvp_match", cfg, key, datetime(2026, 10, 8, 19, 28)), "19:58")
        self.assertIsNone(timeplan.schedule_retry("pvp_match", cfg, key, datetime(2026, 10, 8, 20, 0)))  # 三次用完
        self.assertIsNone(cfg["retry"][key]["at"])  # 用完留着记录（不会到点）
        self.assertIsNone(timeplan.schedule_retry("pvp_match", cfg, key, datetime(2026, 10, 8, 20, 1)))  # 同一时段再失败也不再约
        self.assertIsNone(timeplan.schedule_retry("pvp_match", cfg, key, datetime(2026, 10, 8, 20, 56)))  # 时段里来不及了
        self.assertEqual(globalcfg.split_key(globalcfg.retry_key("u#x", None)), ("u#x", None))  # 账号级没有存档

    def test_network_failure_text(self):
        self.assertTrue(timeplan.network_failure("登录/进入角色失败：连接游戏服务器失败（网络）：timed out"))
        self.assertTrue(timeplan.network_failure("登录/进入角色失败：连接 4399 平台失败（网络/证书）：x"))
        self.assertFalse(timeplan.network_failure("登录/进入角色失败：账号或密码有误：密码错误"))


class RealDpapiTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "仅 Windows 有 DPAPI")
    def test_roundtrip(self):
        sealed = store.seal("真实密码")
        self.assertNotIn("真实密码", sealed)
        self.assertEqual(store.unseal(sealed), "真实密码")

    def test_reset_save_clears_only_that_slots_settings_and_read_profile(self):
        acc = {"saves": {"1": {"tasks": ["a"], "options": {"a": {"times": 3}}, "no_pickup": ["x"], "resume": ["a"], "profile": {"lv": 9}},
                         "2": {"tasks": ["b"]}}}
        store.Store.reset_save(acc, 1)
        store.Store.reset_save(acc, 5)  # 没有的存档：不创建
        self.assertEqual(acc["saves"], {"1": {}, "2": {"tasks": ["b"]}})  # 读取到的角色信息（羽毛、时光之舟等）也清掉


def mentions(node, name):
    """整个设置里提到这个登录名的地方（字典的键、字符串里），一处一行，找不到 = []。"""
    found = []

    def walk(x, where):
        if isinstance(x, dict):
            for k, v in x.items():
                if isinstance(k, str) and name in k:
                    found.append(f"{where}/键 {k}")
                walk(v, f"{where}/{k}")
        elif isinstance(x, list):
            for i, v in enumerate(x):
                walk(v, f"{where}[{i}]")
        elif isinstance(x, str) and name in x:
            found.append(f"{where} = {x}")
    walk(node, "")
    return found


def every_table(s):
    """LOGIN_TABLES 里每张表都放上 olduser 的记录（还有别的账号 bob 的，改名 / 删号不能动它们）。"""
    s.accounts[:] = [
        {"username": "olduser", "name": "甲", "cookie": "x", "saves": {"1": {
            "options": {"teacher_trial_master": {"student": "bob|2"}}}}},
        {"username": "bob", "name": "乙", "saves": {"1": {
            "options": {"teacher_trial_master": {"student": "olduser|3"}}}}}]
    s.data.update({
        "wide": {"olduser": {"teacher_teach": {"on": True, "options": {"teacher_teach": {"student": "bob|1"}}}},
                 "bob": {"teacher_teach": {"on": True, "options": {"teacher_teach": {"student": "olduser|5"}}}}},
        "account_profiles": {"olduser": {"a": 1}, "bob": {"b": 1}},
        "global": {
            "daily_run": {"on": True, "accounts": {"olduser": {"slots": [1]}, "bob": {"slots": [2]}},
                          "retry": {"olduser#1": {"n": 1}, "olduser#": {"n": 1}, "bob#2": {"n": 1}}},
            "pvp_match": {"done": {"day": "d", "full": ["olduser#3", "bob#1"]}},
            "union_boss": {"seen": {"olduser#1": "t", "bob#1": "t"}, "done": {"olduser#1": "t", "bob#1": "t"}, "fire": ["olduser#1", "bob#1"]},
            "rows": [["olduser", 4], ["bob", 2]]},
        "timer_pending": [{"user": "olduser", "slot": 1, "tid": "x"}, {"user": "bob", "slot": 2, "tid": "y"}],
        "timer_held": [{"user": "olduser", "slot": 1, "tid": "x"}, {"user": "bob", "slot": 2, "tid": "y"}],
        "dog_pool": {"members": [{"user": "olduser", "slot": 2, "hub": True}, {"user": "bob", "slot": 1, "hub": False}]},
        "ui": {"account": "olduser", "slots": {"olduser": 3, "bob": 1}},
        "phone_export": {"accounts": ["olduser", "bob"]},
    })
    return s


class LoginTablesTests(unittest.TestCase):
    """按登录名记的表只列一处（store.LOGIN_TABLES）：改名、删账号都按它走，整个设置里不留旧名字。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = every_table(store.Store(Path(self.tmp.name) / "settings.json"))
        patcher = mock.patch.object(store, "dpapi", fake_dpapi)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_fixture_covers_every_table(self):
        """新加的表也要放进上面的数据里，下面两条才测得到。"""
        for what, path, _where, _form in store.LOGIN_TABLES:
            self.assertTrue(list(store._spots(self.store.data, path)), what)

    def test_rename_leaves_no_old_name_anywhere(self):
        self.store.rename_login("olduser", "newuser")
        self.assertEqual(mentions(self.store.data, "olduser"), [])
        self.assertEqual(len(mentions(self.store.data, "newuser")), 19)  # 原来 olduser 的每一处都换成了 newuser，一处不少
        self.assertEqual(self.store.data["ui"]["slots"], {"newuser": 3, "bob": 1})
        self.assertEqual(self.store.data["global"]["daily_run"]["retry"], {"newuser#1": {"n": 1}, "newuser#": {"n": 1}, "bob#2": {"n": 1}})
        self.assertEqual(self.store.data["wide"]["bob"]["teacher_teach"]["options"]["teacher_teach"]["student"], "newuser|5")

    def test_delete_leaves_no_trace_and_keeps_others(self):
        bob_before = mentions(self.store.data, "bob")
        self.store.delete_account(self.store.accounts[0])
        self.assertEqual(mentions(self.store.data, "olduser"), [])
        self.assertEqual(len(mentions(self.store.data, "bob")), len(bob_before) - 2)  # 只少了删掉的号自己选 bob 当徒弟的 2 处，bob 自己的一条没少
        self.assertEqual(self.store.data["dog_pool"]["members"], [{"user": "bob", "slot": 1, "hub": False}])
        self.assertNotIn("account", self.store.data["ui"])
        self.assertEqual(self.store.accounts[0]["saves"]["1"]["options"]["teacher_trial_master"], {})  # 选它当徒弟的清掉

    def test_keep_only_drops_everyone_else(self):
        """手机包用：只留选中的账号，别处按登录名记的都只剩它的——账号列表里早就没有的（ghost）也去掉。"""
        data = self.store.data
        data["wide"]["ghost"] = data["account_profiles"]["ghost"] = {"a": 1}
        mine = mentions({**data, "accounts": data["accounts"][:1]}, "olduser")
        data["accounts"] = data["accounts"][:1]
        store.keep_only(data, {"olduser"})
        self.assertEqual((mentions(data, "bob"), mentions(data, "ghost")), ([], []))
        self.assertEqual(len(mentions(data, "olduser")), len(mine) - 1)  # 只少了 bob 的设置里选它当徒弟的那处

    def test_readding_same_login_starts_clean(self):
        self.store.delete_account(self.store.accounts[0])
        acc = self.store.new_account(["fulushou"])
        self.assertIsNone(self.store.write_account(acc, {"username": "olduser"}))
        self.assertNotIn("olduser", self.store.data["wide"])
        self.assertNotIn("olduser", self.store.data["global"]["daily_run"]["accounts"])

    def test_delete_keeps_records_while_another_entry_has_same_login(self):
        twin = {"username": "olduser", "name": "甲2"}
        self.store.accounts.append(twin)
        self.store.delete_account(twin)
        self.assertIn("olduser", self.store.data["wide"])
        self.assertEqual(len(self.store.accounts), 2)
        self.assertIsNot(self.store.accounts[0], twin)

    def test_ui_slots_dict_changed_in_place(self):
        """界面的 acc_slots 就是 ui.slots 这个字典本身：改名、删号后它跟着变。"""
        slots = self.store.data["ui"]["slots"]
        self.store.rename_login("olduser", "newuser")
        self.assertIs(self.store.data["ui"]["slots"], slots)
        self.assertEqual(slots, {"newuser": 3, "bob": 1})

    def test_write_account_checks_everything_first(self):
        acc = self.store.new_account(["fulushou"])
        self.assertEqual(acc, {"saves": {"1": {"tasks": ["fulushou"]}}})
        before = json.dumps(self.store.data, sort_keys=True)
        for sets, word in (({"username": " "}, "请填写"), ({"username": "bob"}, "已经添加过"), ({"username": "c", "name": "乙"}, "重复"),
                           ({"username": "c", "second_password": "1234567"}, "最多 6 位")):
            self.assertIn(word, self.store.write_account(acc, sets))
        self.assertEqual(json.dumps(self.store.data, sort_keys=True), before)  # 错了什么都不改、不加进列表
        self.assertIsNone(self.store.write_account(acc, {"username": " c ", "password": "pw"}))
        self.assertIs(self.store.accounts[-1], acc)
        self.assertEqual((acc["username"], acc["name"], self.store.get_secret(acc, "password")), ("c", "c", "pw"))
        self.assertIsNone(self.store.write_account(self.store.accounts[0], {"username": "newuser"}))  # 编辑：改登录名 = rename_login
        self.assertEqual(mentions(self.store.data, "olduser"), [])
        self.assertNotIn("cookie", self.store.accounts[0])

    def test_login_key_forms_round_trip(self):
        for form in ("#", "|", "pair", "dict"):
            self.assertEqual(store.split_login(store.login_key("a#b", 3, form), form), ("a#b", 3))
        self.assertEqual(store.login_key("u", None), "u#")
        self.assertEqual(store.split_login("u#"), ("u", None))
        self.assertEqual(store.split_login("no-sep"), ("", None))
        self.assertEqual(store.split_login(["u", 9], "pair"), ("u", None))
        self.assertEqual(globalcfg.split_key(globalcfg.retry_key("u", 2)), ("u", 2))


class ValidateTests(unittest.TestCase):
    """选项规则（taskdef.Choices.validate / TaskSpec.validate）：选择框和命令行共用，这里不开界面。"""

    def setUp(self):
        from zmxy import core
        self.core = core
        self.ch = core.Choices(lambda: [(1, "一"), (2, "二"), (3, "三")], "关", times=True, times_max=9, limit=2,
                               toggles=(("fast", "快速"),),
                               picks=(core.Pick("pct", "目标", lambda _c: [], number=(1, 50)),
                                      core.Pick("n", "层数", lambda _c: [], number=(0, 5), integer=True),
                                      core.Pick("who", "谁", lambda c: [(v, str(v)) for v in c.get("profile", {}).get("who", [])])),
                               pick_total=0)

    def test_messages_match_dialog(self):
        v = self.ch.validate
        self.assertIsNone(v({"levels": [1, 2], "times": 9, "pct": 2.5, "n": 3, "fast": True}, {}))
        self.assertEqual(v({"times": 10}, {}), "每关次数请填 0–9 的整数（0 = 不执行）")
        self.assertEqual(v({"times": "abc"}, {}), "每关次数请填 0–9 的整数（0 = 不执行）")
        self.assertEqual(v({"pct": 60}, {}), "目标请填 1–50 的数字，或留空")
        self.assertEqual(v({"n": 2.5}, {}), "层数请填 0–5 的整数，或留空")
        self.assertEqual(v({"n": "x"}, {}), "层数请填 0–5 的整数，或留空")
        self.assertIn("没有这个关", v({"levels": [7]}, {}))
        self.assertEqual(v({"levels": [1, 2, 3]}, {}), "最多选 2 个")
        self.assertIn("true / false", v({"fast": "yes"}, {}))
        self.assertIsNone(v({"who": 5}, {}))  # 列表还没读到：说不清，不拦
        self.assertIsNone(v({"who": 5}, {"profile": {"who": [5]}}))
        self.assertIn("谁没有这一项：6", v({"who": 6}, {"profile": {"who": [5]}}))
        self.assertIsNone(v({"pct": None, "n": "", "times": ""}, {}))  # 留空

    def test_only_checks_written_keys(self):
        self.assertIsNone(self.ch.validate({"times": 99, "levels": [1]}, {}, only={"levels"}))
        self.assertIsNotNone(self.ch.validate({"times": 99, "levels": [1]}, {}, only={"times"}))

    def test_pick_total_and_spec_rules(self):
        core = self.core
        boats = core.Choices(None, picks=tuple(core.Pick(k, k, lambda _c: [(i, str(i)) for i in range(6)], default=d, blank=False)
                                               for k, d in (("a", 3), ("b", 1), ("c", 1))), pick_total=5)
        self.assertIsNone(boats.validate({"a": 2}, {}))  # 没写的按默认值算：2+1+1
        self.assertEqual(boats.validate({"a": 4}, {}), "三条船合计最多 5 次")
        spec = core.TaskSpec("t", "测试", lambda ctx: None, modes=(("13", "13"), ("15", "15")), times_max=4)
        self.assertIn("只能是 13 / 15", spec.validate({"mode": "20"}))
        self.assertEqual(spec.validate({"times": 5}), "次数请填 0–4 的整数（0 = 不执行）")
        self.assertIsNone(spec.validate({"mode": "15", "times": 4}))


class GlobalApplyTests(unittest.TestCase):
    """定时页一行的设置（globalcfg.apply）：定时页和命令行 timer set 共用。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = store.Store(Path(self.tmp.name) / "settings.json")
        self.now = datetime(2026, 11, 24, 10, 0)

    def test_checks_all_then_writes_with_side_effects(self):
        cfg = globalcfg.section(self.store, globalcfg.WEEKLY)
        cfg.update(retry={"u#1": {}}, check={"day": "x"}, done="2026-11-24", skip="2026-11-24")  # 今天是跳过的，不是真做过
        before = dict(cfg)
        for changes, word in (({"on": True, "at": "25:00"}, "at 要写成"), ({"on": True, "x": 1}, "没有 x"), ({"session": "noon"}, "session"),
                              ({"weekdays": [7]}, "weekdays"), ({"on": "yes"}, "true / false")):
            with self.assertRaises(ValueError) as err:
                globalcfg.apply(self.store, globalcfg.WEEKLY, changes, self.now)
            self.assertIn(word, str(err.exception))
        self.assertEqual(cfg, before)
        got = globalcfg.apply(self.store, globalcfg.WEEKLY, {"on": True, "weekdays": [3, 1, 3], "at": "7:05"}, self.now)
        self.assertEqual(got, {"on": True, "weekdays": [1, 3], "at": "07:05"})
        self.assertNotIn("retry", cfg)
        self.assertNotIn("check", cfg)
        self.assertEqual(cfg["at"], "07:05")
        self.assertNotIn("done", cfg)  # 改了时间：今天只是跳过的清掉，新时间今天没到就今天做（retime）

    def test_same_time_is_not_retimed(self):
        cfg = globalcfg.section(self.store, globalcfg.DAILY)
        cfg.update(at="06:00", check={"day": "x"})
        globalcfg.apply(self.store, globalcfg.DAILY, {"at": "06:00"}, self.now)
        self.assertIn("check", cfg)
        with self.assertRaises(ValueError):
            globalcfg.apply(self.store, "pvp_match", {"at": "06:00"}, self.now)


if __name__ == "__main__":
    unittest.main()

