"""福禄寿。全部离线。"""

import unittest

from tests.support import all_unlocked, Fake, run

setUpModule, tearDownModule = all_unlocked()  # 这里不关心关卡解锁


class FulushouTests(unittest.TestCase):
    def info(self, vip=0, used=0):
        return {"vip": {"level": vip}, "dungeon": {"200101": {"dailyCount": used}}}

    def test_settles_with_score_100_and_no_pickup(self):
        conn = Fake()
        r = run("fulushou", conn, self.info(), {"levels": [200101], "times": 3})
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual(conn.routes(), ["createSinglePlayerCopy", "finishSingleCopy"])  # 免费 1 次
        self.assertEqual(conn.bodies("finishSingleCopy")[0]["sceneBuffScore"], 100)

    def test_vip3_gets_extra_attempt(self):
        conn = Fake()
        run("fulushou", conn, self.info(vip=3), {"levels": [200101], "times": 3})
        self.assertEqual(len(conn.bodies("createSinglePlayerCopy")), 2)
        conn = Fake()
        r = run("fulushou", conn, self.info(vip=3, used=2), {"levels": [200101], "times": 3})
        self.assertEqual((r.status, conn.sent), ("skipped", []))

    def test_unknown_vip_or_bad_level_blocks(self):
        conn = Fake()
        self.assertEqual(run("fulushou", conn, {"dungeon": {}}, {"levels": [200101], "times": 1}).status, "blocked")
        self.assertEqual(run("fulushou", conn, self.info(), {"levels": [51], "times": 1}).status, "blocked")
        self.assertEqual(run("fulushou", conn, self.info(), {}).status, "skipped")
        self.assertEqual(conn.sent, [])


if __name__ == "__main__":
    unittest.main()
