"""灵宠采集。全部离线。"""

import unittest

from tests.support import FakeConn, new_session, run_daily as run, Together
from zmxy.core import load_tasks, TaskContext


class PetCollectionTests(unittest.TestCase):
    def slot(self, reward, finish, pet="e1"):
        return {"reward": reward, "collectId": 5, "gear": 1, "petEntityId": pet, "finishTime": finish}

    def test_claims_then_redispatches_same_config(self):
        conn = FakeConn({
            "scene.petHandler.getCollectReward": {"collectData": {"0": self.slot(1, 0)}},
            "scene.petHandler.collect": {"collectData": {"0": self.slot(0, 9_999_999)}},
        })
        r = run("pet_collection", conn, {"collectData": {"0": self.slot(0, 100)}})
        self.assertEqual(r.status, "submitted")
        self.assertEqual(conn.bodies("scene.petHandler.getCollectReward"), [{"pos": 0, "double": 0, "must": 0}])
        self.assertEqual(conn.bodies("scene.petHandler.collect"), [{"collectId": 5, "entityId": "e1", "gear": 1, "pos": 0}])

    def test_photo_is_reported_and_full_album_prompts_switch(self):
        ids = ["49", "50", "51", "52", "53", "54"]
        slot = {"reward": 0, "collectId": 101003008, "gear": 1, "petEntityId": "e1", "finishTime": 100}
        conn = FakeConn({
            "scene.petHandler.getCollectReward": {"photoId": 54, "petAlbum": {i: {"time": 1} for i in ids},
                                                  "collectData": {"0": {**slot, "reward": 1}}},
            "scene.petHandler.collect": {"collectData": {"0": {**slot, "finishTime": 9_999_999}}},
        })
        info = {"collectData": {"0": slot}, "petAlbum": {i: {"time": 1} for i in ids[:5]}}
        r = run("pet_collection", conn, info)
        self.assertEqual(r.status, "submitted")
        self.assertIn("获得 相片×1", r.detail)
        self.assertIn("已集齐，请切换采集材料", r.detail)
        self.assertIn("已集齐，请切换采集材料", r.todo)  # 另记一行“待处理”，状态仍是已完成

    def test_incomplete_album_has_no_switch_prompt(self):
        slot = {"reward": 0, "collectId": 101003008, "gear": 1, "petEntityId": "e1", "finishTime": 2_000_000}
        r = run("pet_collection", FakeConn(), {"collectData": {"0": slot}, "petAlbum": {"49": {}}})
        self.assertNotIn("切换", r.detail)
        self.assertEqual(r.todo, "")

    def test_unfinished_is_left_alone(self):
        conn = FakeConn()
        r = run("pet_collection", conn, {"collectData": {"0": self.slot(0, 2_000_000)}})
        self.assertEqual(r.status, "skipped")
        self.assertEqual(conn.sent, [])

    def test_missing_data_or_time_blocks(self):
        self.assertEqual(run("pet_collection", FakeConn(), {}).status, "blocked")
        s_conn = FakeConn()
        s = new_session(s_conn, {"collectData": {"0": self.slot(0, 1)}}, records=[])
        s.bind(load_tasks()["pet_collection"])
        self.assertEqual(load_tasks()["pet_collection"].run(TaskContext(s)).status, "blocked")
        self.assertEqual(s_conn.sent, [])

    def test_unconfirmed_claim_does_not_redispatch(self):
        conn = FakeConn({"scene.petHandler.getCollectReward": {}})
        r = run("pet_collection", conn, {"collectData": {"0": self.slot(0, 100)}})
        self.assertEqual(r.status, "blocked")
        self.assertNotIn("scene.petHandler.collect", conn.routes())


    def server(self, refuse=()):
        """三个采集位的假服务器；refuse 里的位置领取时被拒。"""
        slots = {str(i): self.slot(0, 100, f"e{i}") for i in range(3)}

        def handler(route, body):
            pos = str(body["pos"])
            if route.endswith("getCollectReward"):
                if body["pos"] in refuse:
                    return "背包已满"
                slots[pos] = {**slots[pos], "reward": 1}
            else:
                slots[pos] = self.slot(0, 9_999_999, body["entityId"])
            return {"collectData": {k: dict(v) for k, v in slots.items()}}
        return Together(handler), {"collectData": {k: dict(v) for k, v in slots.items()}}

    def test_all_slots_are_claimed_together_then_sent_out_together(self):
        conn, info = self.server()
        r = run("pet_collection", conn, info)
        self.assertEqual(r.status, "submitted", r.detail)
        self.assertEqual([[(name, b["pos"]) for name, b in batch] for batch in conn.batches],
                         [[("getCollectReward", i) for i in range(3)], [("collect", i) for i in range(3)]])

    def test_a_refused_slot_does_not_hold_back_the_others(self):
        conn, info = self.server(refuse=(1,))
        r = run("pet_collection", conn, info)
        self.assertIn("采集位 2 领取失败", r.detail)
        self.assertEqual([b["pos"] for b in conn.bodies("scene.petHandler.collect")], [0, 2])  # 没领到的那个不重派

    def test_one_pet_is_not_sent_to_two_slots(self):
        conn, info = self.server()
        info["collectData"]["2"]["petEntityId"] = "e0"
        r = run("pet_collection", conn, info)
        self.assertEqual([b["pos"] for b in conn.bodies("scene.petHandler.collect")], [0, 1])
        self.assertIn("采集位 3 宠物被其他采集位占用", r.detail)


if __name__ == "__main__":
    unittest.main()
