"""灵宠试炼。全部离线。"""

import threading
import unittest
from unittest import mock

from tests.support import all_unlocked, Fake, new_session, run, Together
from zmxy import login, protocol as p
from zmxy.core import Session, UncertainOutcome

setUpModule, tearDownModule = all_unlocked()  # 这里不关心关卡解锁


class PetTrialSim:
    """服务器模拟：第 1 周天 6 关，每关 begin 记住编号，end 记为通关；reset 清空通关并 +1 重置计数。"""

    def __init__(self, done=(), resets=0, complete_on_end=True, replies=False):
        self.done, self.resets, self.current, self.complete = set(done), resets, None, complete_on_end
        self.replies = replies  # 结算、重置的回复里带新的 petDungeonSetting（客户端认的就是它）

    def info(self, resets=None):
        return {"petDungeonSetting": {"layerId": 1, "dungeonHistory": {str(i): {"dailyCnt": 1} for i in self.done}},
                "everyDaySetting": {"petDungeonResetCnt": self.resets}}

    def handler(self, route, body):
        name = route.rsplit(".", 1)[1]
        if name == "beginChallengeDungeon":
            self.current = body["petDungeonId"]
        elif name == "endChallengeDugeon" and self.complete:
            self.done.add(self.current)
        elif name == "resetPetChallengeDungeon":
            self.done, self.resets = set(), self.resets + 1
        return self.info() if self.replies and name in ("endChallengeDugeon", "resetPetChallengeDungeon") else None


def run_trial(sim, options=None):
    conn = Fake(sim.handler)
    with mock.patch.object(login, "enter", lambda link: sim.info()):
        r = run("pet_trial", conn, sim.info(), options or {})
    return r, conn


class PetTrialTests(unittest.TestCase):
    def test_runs_remaining_stages_in_order(self):
        sim = PetTrialSim(done={1, 2})
        r, conn = run_trial(sim)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual([b["petDungeonId"] for b in conn.bodies("beginChallengeDungeon")], [3, 4, 5, 6])
        # 创建副本用的是表里的战斗 mid（900103…），不是 petDungeonId
        self.assertEqual([b["mid"] for b in conn.bodies("createSinglePlayerCopy")], [900103, 900104, 900105, 900106])
        self.assertEqual(conn.bodies("endChallengeDugeon"), [{"win": 1}] * 4)
        self.assertEqual(sim.done, {1, 2, 3, 4, 5, 6})
        self.assertNotIn("resetPetChallengeDungeon", conn.routes())

    def test_all_done_uses_the_free_reset_once(self):
        sim = PetTrialSim(done={1, 2, 3, 4, 5, 6})
        r, conn = run_trial(sim)
        self.assertEqual(conn.bodies("resetPetChallengeDungeon"), [{"petDungeonId": 1}])
        self.assertEqual(len(conn.bodies("beginChallengeDungeon")), 6)
        self.assertEqual(r.status, "submitted")

    def test_progress_in_replies_saves_relogins(self):
        """结算、重置的回复里带着进度：打完 6 关不再重新登录；花免费重置之前，这次登录里没打过、没重置过也不用再读。"""
        for done in (set(), {1, 2, 3, 4, 5, 6}):
            with self.subTest(done=done):
                sim, seen = PetTrialSim(done=done, replies=True), []
                conn = Fake(sim.handler)
                with mock.patch.object(login, "enter", lambda link: seen.append(1) or sim.info()):
                    r = run("pet_trial", conn, sim.info(), {})
                self.assertEqual(r.status, "submitted", r.detail)
                self.assertEqual([b["petDungeonId"] for b in conn.bodies("beginChallengeDungeon")], [1, 2, 3, 4, 5, 6])
                self.assertEqual(seen, [])

    def test_reply_without_this_stage_is_checked_by_relogin(self):
        """回复里的进度没有这一关：重新登录核对；服务器也没记上就停，不打下一关。"""
        sim, seen = PetTrialSim(complete_on_end=False, replies=True), []
        conn = Fake(sim.handler)
        with mock.patch.object(login, "enter", lambda link: seen.append(1) or sim.info()):
            r = run("pet_trial", conn, sim.info(), {})
        self.assertEqual((r.status, len(seen), len(conn.bodies("beginChallengeDungeon"))), ("blocked", 1, 1), r.detail)

    def test_free_reset_used_up_never_resets(self):
        sim = PetTrialSim(done={1, 2, 3, 4, 5, 6}, resets=1)
        r, conn = run_trial(sim)
        self.assertEqual(r.status, "skipped")
        self.assertEqual(conn.sent, [])

    def test_sparse_daily_reset_counter_uses_client_zero_default(self):
        sim = PetTrialSim(done={1, 2, 3, 4, 5, 6})
        original_info = sim.info

        def sparse_info():
            info = original_info()
            if sim.resets == 0:
                info['everyDaySetting'].pop('petDungeonResetCnt')
            return info

        sim.info = sparse_info
        r, conn = run_trial(sim)
        self.assertEqual(r.status, 'submitted', r.detail)
        self.assertEqual(len(conn.bodies('resetPetChallengeDungeon')), 1)
        self.assertEqual(len(conn.bodies('beginChallengeDungeon')), 6)

    def used_session(self):
        """这次登录里已经发过重置：花免费重置之前必须重新读次数。"""
        session = Session(p.ClientConfig(uid=1, username='u'))
        session._sent.add('scene.petHandler.resetPetChallengeDungeon')
        return session

    def test_refresh_consumed_free_reset_never_sends_reset(self):
        sim = PetTrialSim(done={1, 2, 3, 4, 5, 6})
        info = sim.info()
        sim.resets = 1
        conn = Fake(sim.handler)
        with mock.patch.object(login, 'enter', lambda link: sim.info()):
            r = run('pet_trial', conn, info, {}, session=self.used_session())
        self.assertEqual(r.status, 'skipped', r.detail)
        self.assertEqual(conn.sent, [])

    def test_corrupt_reset_counter_never_sends_reset(self):
        for value in (None, '', 'bad', -1, True, 0.5):
            with self.subTest(value=value):
                sim = PetTrialSim(done={1, 2, 3, 4, 5, 6})
                info = sim.info()
                info['everyDaySetting']['petDungeonResetCnt'] = value
                conn = Fake(sim.handler)
                r = run('pet_trial', conn, info, {})
                self.assertEqual(r.status, 'blocked', r.detail)
                self.assertEqual(conn.sent, [])

    def test_reset_refresh_invalid_or_failed_never_sends_reset(self):
        sim = PetTrialSim(done={1, 2, 3, 4, 5, 6})
        snapshots = [{},
                     {**sim.info(), 'everyDaySetting': {'petDungeonResetCnt': None}},
                     PetTrialSim(done={1, 2}).info()]
        for snapshot in snapshots:
            with self.subTest(snapshot=snapshot):
                conn = Fake(sim.handler)
                with mock.patch.object(login, 'enter', return_value=snapshot):
                    r = run('pet_trial', conn, sim.info(), {}, session=self.used_session())
                self.assertEqual(r.status, 'blocked', r.detail)
                self.assertEqual(conn.sent, [])
        conn = Fake(sim.handler)
        with mock.patch.object(login, 'enter', side_effect=p.AllianceError('offline refresh failed')):
            r = run('pet_trial', conn, sim.info(), {}, session=self.used_session())
        self.assertEqual(r.status, 'blocked', r.detail)
        self.assertEqual(conn.sent, [])

    def test_reset_count_unknown_blocks_without_reset(self):
        sim = PetTrialSim(done={1, 2, 3, 4, 5, 6})
        info = sim.info()
        info.pop("everyDaySetting")
        conn = Fake(sim.handler)
        r = run("pet_trial", conn, info, {})
        self.assertEqual(r.status, "blocked")
        self.assertEqual(conn.sent, [])

    def test_stage_not_confirmed_stops_before_next(self):
        sim = PetTrialSim(complete_on_end=False)
        r, conn = run_trial(sim)
        self.assertEqual(r.status, "blocked")
        self.assertEqual(len(conn.bodies("beginChallengeDungeon")), 1)

    def test_missing_progress_sends_nothing(self):
        conn = Fake()
        self.assertEqual(run("pet_trial", conn, {}, {}).status, "blocked")
        self.assertEqual(conn.sent, [])

    CHAIN = ["finishSingleCopy", "endChallengeDugeon", "beginChallengeDungeon", "createSinglePlayerCopy"]

    def together(self, sim, refuse=None, stop=None, session=None):
        """能一起发的连接。refuse(路由最后一段, 请求体) 返回文字 = 这一条被拒。返回 (结果, 连接, 重新登录的次数)。"""
        seen = []

        def handler(route, body):
            why = refuse(route.rsplit(".", 1)[1], body) if refuse else None
            if why:
                return why
            out = sim.handler(route, body)
            if route.endswith("createSinglePlayerCopy"):
                return {"rnd": 7, "drops": [{"monsterId": 1, "index": 0}]}
            return out
        conn = Together(handler)
        with mock.patch.object(login, "enter", lambda link: seen.append(1) or sim.info()):
            r = run("pet_trial", conn, sim.info(), {}, stop=stop, session=session(conn) if session else None)
        return r, conn, len(seen)

    def names(self, conn):
        return [[name for name, _ in batch] for batch in conn.batches]

    def test_next_stage_opens_together_with_settling_this_one(self):
        sim = PetTrialSim(done={1, 2, 3}, replies=True)
        r, conn, logins = self.together(sim)
        self.assertEqual((r.status, sim.done, logins), ("submitted", {1, 2, 3, 4, 5, 6}, 0), r.detail)
        pick = ["syncDropInfo"]
        self.assertEqual(self.names(conn), [pick + self.CHAIN, pick + self.CHAIN, pick + self.CHAIN[:2]])
        self.assertEqual([b["petDungeonId"] for b in conn.bodies("beginChallengeDungeon")], [4, 5, 6])
        self.assertEqual([b["mid"] for b in conn.bodies("createSinglePlayerCopy")], [900104, 900105, 900106])

    def test_unconfirmed_stage_leaves_the_one_already_opened(self):
        """这一关没记成通关：已经一起开了的下一关按失败退出来，不打。"""
        sim = PetTrialSim(complete_on_end=False, replies=True)
        r, conn, logins = self.together(sim)
        self.assertEqual((r.status, logins), ("blocked", 1), r.detail)
        self.assertIn("没有确认通关", r.detail)
        self.assertEqual([b["win"] for b in conn.bodies("finishSingleCopy")], [1, 0])
        self.assertEqual(len(conn.bodies("endChallengeDugeon")), 1)

    def test_refused_end_leaves_the_one_already_opened(self):
        r, conn, _ = self.together(PetTrialSim(replies=True), lambda name, body: "过关失败" if name == "endChallengeDugeon" else None)
        self.assertEqual(r.status, "blocked", r.detail)
        self.assertIn("过关失败", r.detail)
        self.assertEqual([b["win"] for b in conn.bodies("finishSingleCopy")], [1, 0])

    def test_refused_next_begin_stops_there(self):
        """下一关开打被拒：这一关照样算通关，下一关的房间退出来，不在里面打。"""
        r, conn, _ = self.together(PetTrialSim(replies=True),
                                   lambda name, body: "不能挑战" if name == "beginChallengeDungeon" and body["petDungeonId"] == 2 else None)
        self.assertEqual(r.status, "blocked", r.detail)
        self.assertIn("通关 1 关", r.detail)
        self.assertIn("不能挑战", r.detail)
        self.assertEqual([b["win"] for b in conn.bodies("finishSingleCopy")], [1, 0])
        self.assertEqual(len(conn.bodies("endChallengeDugeon")), 1)

    def test_bag_full_counts_the_stage_and_leaves_the_next(self):
        r, conn, _ = self.together(PetTrialSim(replies=True), lambda name, body: "背包空间不足" if name == "syncDropInfo" else None)
        self.assertEqual(r.status, "blocked", r.detail)
        self.assertIn("通关 1 关", r.detail)
        self.assertIn("背包空间不足", r.detail)
        self.assertEqual([b["win"] for b in conn.bodies("finishSingleCopy")], [1, 0])

    def test_stop_finishes_the_stage_already_opened(self):
        stop = threading.Event()

        def click(name, body):
            if name == "finishSingleCopy":
                stop.set()  # 下一关已经跟着一起开了，这时才点停止
        sim = PetTrialSim(replies=True)
        r, conn, _ = self.together(sim, click, stop=stop)
        self.assertEqual((r.status, sim.done), ("blocked", {1, 2}), r.detail)
        self.assertEqual([b["win"] for b in conn.bodies("finishSingleCopy")], [1, 1])

    def test_no_early_opening_while_arena_fights_are_interleaved(self):
        def session(conn):
            s = new_session(conn, {})
            s.hook("arena", lambda: None)
            return s
        r, conn, _ = self.together(PetTrialSim(done={1, 2, 3, 4}, replies=True), session=session)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(self.names(conn), [["syncDropInfo"] + self.CHAIN[:2]] * 2)

    def test_end_timeout_is_uncertain(self):
        sim = PetTrialSim()

        def handler(route, body):
            if route.endswith("endChallengeDugeon"):
                raise TimeoutError("t")
            return sim.handler(route, body)
        with mock.patch.object(login, "enter", lambda link: sim.info()), self.assertRaises(UncertainOutcome):
            run("pet_trial", Fake(handler), sim.info(), {})


if __name__ == "__main__":
    unittest.main()
