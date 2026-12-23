"""VIP 礼包。全部离线。"""

import unittest

from tests.support import FakeConn, make
from zmxy.tasks import vip_gift


class VipGiftTests(unittest.TestCase):
    def test_no_vip(self):
        conn = FakeConn()
        spec, ctx = make("vip_gift", conn, {"vip": {"level": 0}})
        self.assertEqual(spec.run(ctx).status, "skipped")
        self.assertEqual(conn.sent, [])

    def test_unreadable_vip_blocks(self):
        conn = FakeConn()
        spec, ctx = make("vip_gift", conn, {})
        self.assertEqual(spec.run(ctx).status, "blocked")
        self.assertEqual(conn.sent, [])

    def test_submit_sends_level_gift(self):  # VipMediator：等级礼包 vipGiftBagId 没领先领它，领过才领每日的 giftBagId
        conn = FakeConn()
        spec, ctx = make("vip_gift", conn, {"vip": {"level": 5}})
        self.assertEqual(spec.run(ctx).status, "submitted")
        self.assertEqual(conn.sent, [(vip_gift.ROUTE_VIP_GIFT, {"giftId": 12})])

    def test_daily_gift_follows_the_claimed_level_gift(self):
        conn = FakeConn()
        spec, ctx = make("vip_gift", conn, {"vip": {"level": 5}, "gift": {"12": 1}})
        self.assertEqual(spec.run(ctx).status, "submitted")
        self.assertEqual(conn.sent, [(vip_gift.ROUTE_VIP_GIFT, {"giftId": 5})])

    def test_gift_id_must_not_become_claim_flag(self):
        self.assertIsNone(vip_gift.claim_state({"vip": {"level": 1, "vipGiftBagId": 1}}))


if __name__ == "__main__":
    unittest.main()
