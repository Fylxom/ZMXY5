"""妖王帖。全部离线。"""

import unittest
from unittest import mock

from tests.support import day, FakeConn, run_daily as run, Together
from zmxy import core
from zmxy.core import Session


@mock.patch.object(Session, "refresh", lambda s: s.info)  # 任务开头重新进角：读回来和登录时一样
class MonsterCardTests(unittest.TestCase):
    def info(self, used=0, items=None, vip=0):
        return {"vip": {"level": vip}, "bag": {"itemBagMax": 10, "item": items if items is not None else []},
                **day(monsterCardLottery={"freeNum_1": used})}

    def test_runs_free_count_only(self):
        conn = FakeConn()
        r = run("monster_card", conn, self.info())
        self.assertEqual(r.status, "submitted")
        self.assertEqual(conn.sent, [("scene.monsterCardHandler.lottery", {"id": 1})])

    def test_free_draws_go_out_together(self):
        with mock.patch.object(core.load_tasks()["monster_card"].run.__globals__["state"], "by_vip", return_value=3):
            for refused, status, text in ((99, "submitted", "招募 3/3 次"), (2, "submitted", "招募 2/3 次，其余被拒"), (0, "blocked", "招募失败")):
                conn = Together(lambda route, body: "次数不足" if len(conn.sent) > refused else {})
                r = run("monster_card", conn, self.info())
                self.assertEqual((r.status, [len(b) for b in conn.batches]), (status, [3]))
                self.assertIn(text, r.detail)

    def test_free_used_up(self):
        conn = FakeConn()
        self.assertEqual(run("monster_card", conn, self.info(used=1)).status, "skipped")
        self.assertEqual(conn.sent, [])

    def test_missing_bag_blocks(self):
        info = self.info()
        del info["bag"]
        conn = FakeConn()
        self.assertEqual(run("monster_card", conn, info).status, "blocked")
        self.assertEqual(conn.sent, [])

    def test_malformed_nested_counters_block_without_request(self):
        for value in ("bad", {"freeNum_1": "bad"}, {"limit_1": -1}):
            with self.subTest(value=value):
                info = self.info()
                info["everyDaySetting"]["monsterCardLottery"] = value
                conn = FakeConn()
                self.assertEqual(run("monster_card", conn, info).status, "blocked")
                self.assertEqual(conn.sent, [])


if __name__ == "__main__":
    unittest.main()
