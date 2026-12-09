"""刷益灵花本地账：用写请求的回复改快照（不重进角色），认不出就返回 False；会话里推送和应答的先后。"""
import copy
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from zmxy import core, protocol as p
from zmxy.tasks.pet_cultivation import local

GOURD, FORGET, FLOWER = 101017001, 101704002, 101704003


def pet(entity, **over):
    return {'entityId': entity, 'id': '170111101', 'level': 1, 'nickName': '', 'equipments': {}, 'hpQualification': 500,
            'skill': {'passivity': {'8200610': 1}}, **over}


def info():
    return {'spirit': 1000,
            'bag': {'item': {str(GOURD): {'id': str(GOURD), 'count': 3}, str(FORGET): {'id': str(FORGET), 'count': 1}},
                    'warehouseItem': {str(FORGET): {'id': FORGET, 'count': 5}},
                    'pet': {'a': pet('a')}},
            'p1': {'equipments': {'pet': pet('old')}}}


class LocalTests(unittest.TestCase):
    def test_capture_adds_pet_and_spends_gourd(self):
        i = info()
        reply = {'success': 1, 'consume': [{'type': 'item', 'subType': GOURD, 'count': 1}],
                 'give': [{'type': 'pet', 'subType': '170111101', 'count': 1, 'data': pet('n')}]}
        self.assertTrue(local.capture(i, {'itemId': GOURD}, reply))
        self.assertEqual(i['bag']['item'][str(GOURD)]['count'], 2)
        self.assertIn('n', i['bag']['pet'])

    def test_failed_capture_without_consume_still_spends_one(self):
        i = info()
        self.assertTrue(local.capture(i, {'itemId': GOURD}, {'success': 0}))
        self.assertEqual(i['bag']['item'][str(GOURD)]['count'], 2)

    def test_capture_of_known_entity_is_rejected(self):
        i = info()
        reply = {'give': [{'type': 'pet', 'count': 1, 'data': pet('old')}], 'consume': []}
        self.assertFalse(local.capture(i, {'itemId': GOURD}, reply))

    def test_transfer_moves_between_bag_and_warehouse(self):
        i = info()
        self.assertTrue(local.transfer(i, {'itemId': FORGET, 'count': 5}, True))
        self.assertEqual(i['bag']['item'][str(FORGET)]['count'], 6)
        self.assertNotIn(str(FORGET), i['bag']['warehouseItem'])  # 取空的格子删掉
        self.assertFalse(local.transfer(i, {'itemId': FORGET, 'count': 1}, True))  # 仓库已经没有

    def test_equip_and_takeoff_move_pets_like_the_client(self):
        i = info()
        self.assertTrue(local.equip(i, {'entityId': 'a', 'index': 0},
                                    {'equipEntityId': 'a', 'index': 0, 'oldEntityId': 'old'}))
        self.assertEqual(i['p1']['equipments']['pet']['entityId'], 'a')
        self.assertEqual(set(i['bag']['pet']), {'old'})
        self.assertTrue(local.takeoff(i, {'index': 0}, {'index': 0, 'entityId': 'a'}))
        self.assertNotIn('pet', i['p1']['equipments'])
        self.assertEqual(set(i['bag']['pet']), {'old', 'a'})

    def test_equip_reply_naming_another_old_pet_is_rejected(self):
        i = info()
        self.assertFalse(local.equip(i, {'entityId': 'a', 'index': 0},
                                     {'equipEntityId': 'a', 'index': 0, 'oldEntityId': 'x'}))
        self.assertFalse(local.equip(i, {'entityId': 'a', 'index': 1}, {'equipEntityId': 'a', 'index': 1}))  # 没有 2P

    def test_free_removes_only_matching_bag_pet(self):
        i = info()
        self.assertFalse(local.free(i, {'entityId': 'a'}, {'code': 200}))
        self.assertFalse(local.free(i, {'entityId': 'old'}, {'entityId': 'old'}))  # 出战中的不在背包
        self.assertTrue(local.free(i, {'entityId': 'a'}, {'entityId': 'a'}))
        self.assertNotIn('a', i['bag']['pet'])

    def test_remove_skill_updates_every_copy_and_items(self):
        i = info()
        changed = pet('old', skill={'passivity': {}})
        reply = {'pet': changed, 'consume': [{'type': 'item', 'subType': FORGET, 'count': 1}],
                 'give': [{'type': 'item', 'subType': FLOWER, 'count': 2}]}
        self.assertTrue(local.remove_skill(i, {'entityId': 'old'}, reply))
        self.assertEqual(i['p1']['equipments']['pet']['skill']['passivity'], {})
        self.assertNotIn(str(FORGET), i['bag']['item'])
        self.assertEqual(i['bag']['item'][str(FLOWER)]['count'], 2)
        self.assertFalse(local.remove_skill(info(), {'entityId': 'old'}, {'pet': changed}))  # 没有消耗/获得

    def test_buy_spends_coin(self):
        i = info()
        reply = {'give': [{'type': 'item', 'subType': GOURD, 'count': 10}],
                 'consume': [{'type': 'coin', 'subType': 'spirit', 'count': 30}]}
        self.assertTrue(local.buy(i, reply))
        self.assertEqual((i['spirit'], i['bag']['item'][str(GOURD)]['count']), (970, 13))
        self.assertFalse(local.buy(info(), {'give': [{'type': 'equip', 'subType': 1, 'count': 1}], 'consume': [{'type': 'coin', 'subType': 'spirit', 'count': 1}]}))


class _Conn:
    def __init__(self):
        self.pushes, self.reply = [], {}

    def request(self, route, body):
        return {'code': 200, **self.reply}

    def pending_pushes(self):
        return list(self.pushes)

    def drain_pushes(self):
        out, self.pushes = self.pushes, []
        return out


class SessionOrderTests(unittest.TestCase):
    def session(self):
        s = core.Session(p.ClientConfig(uid=1, username='order-test', record_index=0))
        s._conn = _Conn()
        s.info = {}
        s.bind(SimpleNamespace(id='x', reads=frozenset({'r'}), writes=frozenset(), spends=frozenset()))
        return s

    def test_push_received_before_reply_does_not_overwrite_it(self):
        s = self.session()
        old, new = pet('a', level=5), pet('a', level=6)
        s._conn.pushes.append(SimpleNamespace(route='onPetUpgrade', body={'data': old}))
        s._conn.reply = {'pet': new}
        s.request('r', {})
        s.drain_pushes()  # 取走那条旧推送：不能盖掉应答里的新数据
        self.assertEqual(s.pet_entity('a')['level'], 6)

    def test_push_after_reply_still_counts(self):
        s = self.session()
        s._conn.reply = {'pet': pet('a', level=6)}
        s.request('r', {})
        s._conn.pushes.append(SimpleNamespace(route='onPetUpgrade', body={'data': pet('a', level=7)}))
        s.drain_pushes()
        self.assertEqual(s.pet_entity('a')['level'], 7)


class _Real(p.PomeloConnection):
    """当成真连接的空壳：只为走 refresh 的“断开再登录”分支。"""
    def __init__(self, pushes=()):
        self.pushes = list(pushes)

    def drain_pushes(self):
        out, self.pushes = self.pushes, []
        return out


class ReconnectRefreshTests(unittest.TestCase):
    def session(self, pushes=()):
        s = core.Session(p.ClientConfig(uid=1, username='reconnect-test', record_index=0))
        s._conn, s._link, s.info = _Real(pushes), SimpleNamespace(), {'n': 0}
        s._loaded_at = time.monotonic()
        s.bind(SimpleNamespace(id='x', reads=frozenset({'r'}), writes=frozenset({'w'}), spends=frozenset()))
        self.logins = 0
        def disconnect(*exc):
            s._conn = s._link = None
        def connect(reuse=None):
            self.logins += 1
            s._conn, s._link, s.info = _Real(), SimpleNamespace(), {'n': self.logins}
            s._loaded_at, s._dirty = time.monotonic(), False
        s._disconnect, s._connect = disconnect, connect
        return s

    def test_clean_recent_snapshot_is_reused_without_network(self):
        s = self.session()
        self.assertEqual(s.refresh(), {'n': 0})
        self.assertEqual((self.logins, s.refresh_reused), (0, 1))

    def test_write_or_age_makes_refresh_reconnect(self):
        s = self.session()
        s._check('w', {})
        self.assertEqual(s.refresh(), {'n': 1})  # 发过写请求：断开再登录
        s._loaded_at -= 60
        self.assertEqual(s.refresh(), {'n': 2})  # 太久没读：也重新登录
        s._check('r', {})
        self.assertEqual(s.refresh(), {'n': 2})  # 只读过：直接用

    def test_old_pushes_survive_reconnect(self):
        msg = SimpleNamespace(route='onQuestFinish', body={'id': 1})
        s = self.session([msg])
        s._dirty = True
        s.refresh()
        self.assertEqual(s.drain_pushes(), [{'id': 1}])
        self.assertEqual(s.drain_pushes(), [])

    def test_reconnect_reuses_token_then_falls_back_to_full_login(self):
        s = self.session()
        old = s._link
        seen = []
        def connect(reuse=None):
            seen.append(reuse)
            if reuse is not None and len(seen) == 1:
                raise p.AllianceError('token 过期')
            s._conn, s._link, s.info = _Real(), SimpleNamespace(), {'n': len(seen)}
        s._connect = connect
        s._dirty = True
        self.assertEqual(s.refresh(), {'n': 2})
        self.assertEqual(seen, [old, None])  # 先沿用旧 token / 地址，失败再完整登录


class ReuseLoginTests(unittest.TestCase):
    def test_connect_with_reuse_skips_token_and_gate(self):
        from zmxy import login
        made = []
        class Conn:
            def __init__(self, host, port, **kw):
                made.append((host, port))
            def __enter__(self):
                return self
            def __exit__(self, *a):
                pass
            def request(self, route, body):
                self.body = body
                return {'code': 200, 'user': {'records': [{'index': 0}]}}
        old = login.Link(None, p.ClientConfig(uid=1, username='u'), [], token='tok', connector=('h', 9))
        with mock.patch.object(login.p, 'PomeloConnection', Conn), \
                mock.patch.object(login, 'authenticate', side_effect=AssertionError('不该取 token')):
            link = login.connect(old.config, reuse=old)
        self.assertEqual(made, [('h', 9)])
        self.assertEqual((link.token, link.connector), ('tok', ('h', 9)))


class OnlineTimerTests(unittest.TestCase):
    def test_reentering_role_restarts_online_seconds(self):
        s = core.Session(p.ClientConfig(uid=1, username='online-test', record_index=0))
        s._conn = object()
        s._link = SimpleNamespace(at=time.monotonic() - 100)
        s._online_started_at = s._link.at
        self.assertGreaterEqual(s.online_seconds, 100)
        def enter(link):
            link.at = time.monotonic()
            return {}
        from zmxy import session as module
        real = module.login.enter
        module.login.enter = enter
        try:
            s.refresh()
        finally:
            module.login.enter = real
        self.assertLess(s.online_seconds, 5)  # 服务器按最后一次进角算在线时长


if __name__ == '__main__':
    unittest.main()
