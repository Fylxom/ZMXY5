"""任务登记：各页任务的次序、花钱的路由都声明了。全部离线。"""

import unittest

from zmxy.core import load_tasks


class RegistryTests(unittest.TestCase):
    def test_all_tasks_registered_in_current_page_order(self):
        ids = [i for i, spec in load_tasks().items() if not i.startswith("dungeon") and spec.group not in ("周常", "活动")]
        self.assertEqual(ids, ["fulushou", "growth_road", "pet_collection", "fairy_trial", "mystery_shop",
                               "black_market", "pet_elf", "shanfa_like", "monster_card", "wish_pool", "fairy_feed", "union_warehouse",
                               "arena", "pet_arena", "treasure_cave", "quick_develop", "pet_trial", "daily_quest",
                               "nine_tower", "ten_yama", "forest", "wanxiang_tree", "tree_king", "free_maze", "refine",
                               "teacher_teach", "teacher_learn", "alliance", "vip_gift", "month_card", "pet_brawl_pve", "group_signin"])

    def test_weekly_page_tasks(self):
        weekly = [i for i, spec in load_tasks().items() if spec.group == "周常"]
        self.assertEqual(weekly, ["fairy_flag_shop", "ancient_wilderness", "demon_tower", "last_rewards", "tree_king_nightmare", "star_maze",
                                  "time_boat", "time_boat_auto", "limited_time_shop", "speed_develop_gift", "tongtian_consult", "tongtian_hire", "tongtian_escort", "ten_jue", "teacher_trial", "teacher_trial_student", "pet_brawl", "pvp_match", "star_seal", "pet_catch", "pet_gourd_buy", "pet_cultivation", "arena_apply", "pet_arena_apply", "garden", "union_boss", "world_boss", "uid_lookup"])

    def test_purchase_routes_are_declared_as_spends(self):
        from zmxy import guard

        for spec in load_tasks().values():
            for route in spec.reads | spec.writes:
                if any(w in guard._norm(route) for w in guard.PURCHASE_WORDS):
                    self.assertIn(route, spec.spends, f"{spec.id}: {route}")


if __name__ == "__main__":
    unittest.main()
