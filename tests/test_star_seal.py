"""诸星封印：按券挑战、断点和未知结果。全部离线。"""

import copy
import threading
import unittest
from unittest import mock

from tests.support import FakeConn, run, ts
from zmxy import data, dungeon, protocol as p, state
from zmxy.core import Session, UncertainOutcome
from zmxy.tasks import star_seal as seal

CREATE, FINISH, PICKUP = dungeon.R_CREATE, dungeon.R_FINISH, dungeon.R_PICKUP


def info_with_passes(count=4):
    # 满足最高390星门槛；只计客户端getStar>0的主线与精英记录。
    records = {k: {"id": int(k), "star": 3, "dailyCount": 0}
               for k, row in data.table("Dungeon").items() if (state.num(row.get("getStar")) or 0) > 0}
    return {"p1": {"level": 168}, "dungeon": records,
            "bag": {"item": [{"id": seal.PASS_ID, "count": count}]}}


class MixConn(FakeConn):
    """能一起发的连接：batches 记下每次一起发了哪些。"""

    def request_mixed(self, items):
        self.batches = [*getattr(self, "batches", []), [route.rsplit(".", 1)[1] for route, _ in items]]
        return [self.request(route, body) for route, body in items]


class StarSealTests(unittest.TestCase):
    def go(self, mid=10011, count=4, times=1, info=None, override=None, options=None, stop=None, conn=FakeConn, session=None):
        current = copy.deepcopy(info if info is not None else info_with_passes(count))
        self.current, self.entries = current, 0

        def enter(body):
            return {"info": copy.deepcopy(current), "time": ts(2026, 11, 3)}

        def create(body):
            self.entries += 1
            cfg = seal.config(body["mid"])
            current["bag"]["item"][0]["count"] -= cfg[1]
            return {"rnd": 7, "drops": [{"type": 4, "subType": 101712002, "index": 0}]}

        responses = {p.ROUTE_ENTER: enter, CREATE: create, FINISH: {}, PICKUP: {}}
        responses.update(override or {})
        self.conn = conn(responses)
        return run(seal.ID, self.conn, copy.deepcopy(current), {"levels": [mid], "times": times, **(options or {})},
                   now=ts(2026, 11, 3), stop=stop, session=session)

    def test_four_ticket_stages_clear_for_materials_without_gourds(self):
        for mid, cost in ((10011, 1), (10012, 1), (10013, 2), (10014, 2)):
            with self.subTest(mid=mid):
                result = self.go(mid, count=cost, options={"no_clear": True, "filters": {str(mid): {"release": True}}})
                self.assertEqual(result.status, "submitted", result.detail)
                self.assertEqual(self.conn.routes(), [CREATE, PICKUP, FINISH])  # 登录时的券够：不再重新登录
                self.assertEqual(self.conn.bodies(FINISH)[0]["win"], 1)
                self.assertEqual(self.current["bag"]["item"][0]["count"], 0)
                self.assertEqual(result.progress[str(mid)], 1)

    def test_stops_before_balance_is_too_low(self):
        result = self.go(10013, count=3, times=3)
        self.assertEqual(result.status, "blocked", result.detail)
        self.assertIn("打了 1/3 次", result.detail)
        self.assertIn("挑战券不足", result.detail)
        self.assertEqual(self.conn.routes().count(CREATE), 1)
        self.assertEqual(self.conn.routes().count(p.ROUTE_ENTER), 1)  # 券不够时才重新登录确认一次
        self.assertEqual(self.current["bag"]["item"][0]["count"], 1)

    def test_missing_malformed_and_zero_passes_block_before_creation(self):
        for bag in (None, {}, {"item": [{"id": seal.PASS_ID, "count": "bad"}]}, {"item": []}):
            current = info_with_passes()
            current["bag"] = bag
            with self.subTest(bag=bag):
                self.assertEqual(self.go(info=current).status, "blocked")
                self.assertNotIn(CREATE, self.conn.routes())

    def test_passes_gained_after_login_are_found_by_logging_in_again(self):
        result = self.go(count=0, override={p.ROUTE_ENTER: {"info": info_with_passes(1), "time": ts(2026, 11, 3)}})
        self.assertEqual((result.status, self.conn.routes()[:2]), ("submitted", [p.ROUTE_ENTER, CREATE]), result.detail)

    def test_next_room_opens_together_with_settlement(self):
        """券够就把下一场的开房跟着结算一起发；最多开到次数或券用完，全程不重新登录。"""
        result = self.go(10013, count=9, times=3, conn=MixConn)
        self.assertEqual(result.status, "submitted", result.detail)
        pair = ["syncDropInfo", "finishSingleCopy", "createSinglePlayerCopy"]
        self.assertEqual(self.conn.batches, [pair, pair, pair[:2]])
        self.assertEqual((len(self.conn.sent), self.current["bag"]["item"][0]["count"]), (9, 3))
        self.assertIn("打了 3/3 次，用掉挑战券 6 张", result.detail)
        result = self.go(10013, count=5, times=9, conn=MixConn)  # 5 张只够 2 场
        self.assertEqual((result.status, self.conn.routes().count(CREATE)), ("blocked", 2), result.detail)
        self.assertIn("打了 2/9 次，用掉挑战券 4 张", result.detail)

    def test_bag_full_still_finishes_the_room_already_paid_for(self):
        result = self.go(times=4, conn=MixConn, override={PICKUP: {"code": 500, "error": "背包空间不足"}})
        self.assertEqual(result.status, "blocked", result.detail)
        self.assertEqual([self.conn.routes().count(r) for r in (CREATE, FINISH)], [2, 2])
        self.assertIn("打了 2/4 次，用掉挑战券 2 张", result.detail)

    def test_rejected_next_room_costs_nothing(self):
        rooms = iter([{"rnd": 7, "drops": []}, {"code": 500, "error": "拒绝"}])
        result = self.go(times=3, conn=MixConn, override={CREATE: lambda b: next(rooms)})
        self.assertEqual(result.status, "blocked", result.detail)
        self.assertIn("打了 1/3 次，用掉挑战券 1 张", result.detail)

    def test_reserved_passes_are_returned_when_the_next_room_was_not_opened(self):
        """先占用了下一场的券、却没开成就停下：账上只留真正付过的。"""
        for override, paid in (({CREATE: {"code": 500, "error": "x"}}, 0), ({CREATE: {"drops": []}}, 1)):
            with self.subTest(paid=paid):
                session = Session(p.ClientConfig(uid=1, username="u"))
                self.go(count=12, times=3, conn=MixConn, override=override, session=session)
                self.assertEqual((session.spent[seal.PASS_ID], self.conn.routes().count(CREATE)), (paid, 1))

    def test_kick_with_the_next_room_already_paid_counts_both(self):
        for owned, rooms in ((3, 2), (2, 1), (4, 3)):  # 开打前 4 张：少 1 = 付了一场，少 2 = 下一场也付了，没少 = 没付
            result = self.go(count=owned, times=3, options={"resume_done": {"10011?left": 4}})
            self.assertEqual((result.status, self.conn.routes().count(CREATE)), ("submitted", rooms) if rooms <= owned else ("blocked", owned), result.detail)

    def test_unknown_time_blocks(self):
        result = self.go(info={**info_with_passes(), "bag": {"item": []}}, override={p.ROUTE_ENTER: {"info": info_with_passes()}})
        self.assertEqual(result.status, "blocked")
        self.assertIn("服务器时间", result.detail)
        self.assertNotIn(CREATE, self.conn.routes())

    def test_refresh_failure_does_not_enter(self):
        result = self.go(count=0, override={p.ROUTE_ENTER: {"code": 500, "error": "拒绝"}})
        self.assertEqual(result.status, "blocked")
        self.assertEqual(self.conn.routes(), [p.ROUTE_ENTER])

    def test_low_or_unknown_star_record_blocks(self):
        for records in ({}, None, [None], {"1": {"id": 1, "star": "bad"}}):
            current = info_with_passes()
            current["dungeon"] = records
            result = self.go(info=current)
            self.assertEqual(result.status, "blocked", result.detail)
            self.assertNotIn(CREATE, self.conn.routes())

    def test_changed_cost_currency_fails_before_refresh_or_entry(self):
        original = data.row

        def row(table, key):
            result = original(table, key)
            return {**result, "consume_type": "coin", "consume_subType": "ticket"} if table == "Dungeon" and key == 10011 else result

        with mock.patch.object(data, "row", side_effect=row):
            result = self.go()
        self.assertEqual((result.status, self.conn.sent), ("blocked", []))

    def test_unknown_settlement_does_not_start_another_room(self):
        with self.assertRaises(UncertainOutcome):
            self.go(times=2, override={FINISH: TimeoutError("lost")})
        self.assertEqual(self.conn.routes().count(CREATE), 1)
        self.assertEqual(self.conn.routes().count(FINISH), 1)

    def test_rejected_settlement_does_not_start_another_room(self):
        result = self.go(times=2, override={FINISH: {"code": 500, "error": "拒绝"}})
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.progress, {})
        self.assertEqual(self.conn.routes().count(CREATE), 1)

    def test_unknown_create_does_not_retry_or_capture(self):
        with self.assertRaises(UncertainOutcome):
            self.go(times=2, override={CREATE: TimeoutError("lost")})
        self.assertEqual(self.conn.routes().count(CREATE), 1)
        self.assertNotIn(FINISH, self.conn.routes())

    def test_failed_pickup_keeps_room_and_never_reenters(self):
        result = self.go(times=2, override={PICKUP: {"code": 500, "error": "拒绝"}})
        self.assertEqual(result.status, "blocked")
        self.assertEqual(self.conn.routes().count(CREATE), 1)
        self.assertNotIn(FINISH, self.conn.routes())

    def test_bag_full_counts_settled_room_but_blocks_next_room(self):
        result = self.go(times=2, override={PICKUP: {"code": 500, "error": "背包空间不足"}})
        self.assertEqual(result.status, "blocked", result.detail)
        self.assertEqual(result.progress["10011"], 1)
        self.assertEqual(self.conn.routes().count(CREATE), 1)
        self.assertEqual(self.conn.routes().count(FINISH), 1)

    def test_resume_counts_completed_challenges(self):
        result = self.go(times=3, options={"resume_done": {"10011": 2}})
        self.assertEqual(result.status, "submitted", result.detail)
        self.assertEqual(self.conn.routes().count(CREATE), 1)
        self.assertEqual(result.progress["10011"], 3)

    def test_pause_preserves_progress_and_spends_nothing(self):
        stop = threading.Event()
        stop.set()
        result = self.go(times=3, options={"resume_done": {"10011": 1}}, stop=stop)
        self.assertEqual(result.status, "paused")
        self.assertEqual(result.progress["10011"], 1)
        self.assertEqual(self.conn.sent, [])

    def test_zero_times_and_already_completed_do_not_refresh(self):
        self.assertEqual(self.go(times=0).status, "skipped")
        self.assertEqual(self.conn.sent, [])
        self.assertEqual(self.go(options={"resume_done": {"10011": 1}}).status, "submitted")
        self.assertEqual(self.conn.sent, [])

    def test_mixed_capture_and_seal_selection_blocks(self):
        result = self.go(options={"levels": [10001, 10011]})
        self.assertEqual((result.status, self.conn.sent), ("blocked", []))


if __name__ == "__main__":
    unittest.main()
