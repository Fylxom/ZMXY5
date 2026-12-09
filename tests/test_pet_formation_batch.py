"""双槽上阵：两次上阵都按回复记进本地，不重进角色；回复不带 oldEntityId 也照样认。"""
import unittest
from tests import test_pet_cultivation as fixtures
from zmxy import core
from zmxy.tasks.pet_cultivation import task


class AckWorld(fixtures.World):
    """上阵回复不带 oldEntityId（服务器有时只回这四项）。"""

    def request(self, route, body):
        reply = super().request(route, body)
        if route == task.R_EQUIP:
            return {'code': 200, 'index': body['index'], 'equipEntityId': body['entityId'], 'type': 'pet'}
        return reply


class FormationTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.HarvestFlowTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)

    def test_two_equips_without_old_entity_change_nothing(self):
        base = fixtures.World(dual=True)
        self.assertEqual(self.f.execute(base).status, core.SUBMITTED)
        fast = AckWorld(dual=True)
        result = self.f.execute(fast)
        self.assertEqual(result.status, core.SUBMITTED, result.detail)
        self.assertEqual(base.capture_count, fast.capture_count)
        self.assertEqual(base.count(task.FLOWER), fast.count(task.FLOWER))
        self.assertEqual(self.f.reentries(base), 0)
        self.assertEqual(self.f.reentries(fast), 0)
        self.assertEqual(fast.info['p1']['equipments']['pet']['entityId'], 'old')


if __name__ == '__main__':
    unittest.main()
