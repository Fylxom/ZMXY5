"""聚灵池。全部离线。"""

import unittest

from tests.support import day, FakeConn, run_daily as run


class PetElfTests(unittest.TestCase):
    def info(self, vip=6, used=0):
        return {"vip": {"level": vip}, **day(petElfLottery={"1": used})}

    def test_uses_free_draw(self):
        conn = FakeConn()
        self.assertEqual(run("pet_elf", conn, self.info()).status, "submitted")
        self.assertEqual(conn.sent, [("scene.petHandler.petElfLottery", {"id": 1})])

    def test_used_up_or_unknown(self):
        self.assertEqual(run("pet_elf", FakeConn(), self.info(used=1)).status, "skipped")
        conn = FakeConn()
        self.assertEqual(run("pet_elf", conn, {"vip": {"level": 6}}).status, "blocked")
        self.assertEqual(conn.sent, [])


if __name__ == "__main__":
    unittest.main()
