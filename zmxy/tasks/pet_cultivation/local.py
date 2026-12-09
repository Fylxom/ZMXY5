"""本地账：照游戏客户端，用写请求的回复改进角快照，不重进角色。

重进角色会把服务器的在线计时清零（2026-12-04 真机实测），刷益灵花全程只在开始时进一次角色。
客户端点开背包、灵宠看到的也是这样一路改出来的本地数据（PutonItemCmd / PutdownItemCmd / PetHorseProxy.freeBack /
useItemBack / ConsumeItemCmd / WarehouseProxy）。每个函数返回 False = 回复和预期对不上，调用方改用重进角色核对。
"""
from __future__ import annotations

import copy
from collections.abc import Mapping

from ... import localbag, state
from ...localbag import add_item


def _pets(info):
    bag = info.get('bag')
    pets = bag.get('pet') if isinstance(bag, Mapping) else None
    return pets if isinstance(pets, dict) else None


def _player(info, index):
    player = info.get('p1' if index == 0 else 'p2') if index in (0, 1) else None
    equipments = player.get('equipments') if isinstance(player, Mapping) else None
    return equipments if isinstance(equipments, dict) else None


def _entity(pet):
    return pet.get('entityId') if isinstance(pet, Mapping) and isinstance(pet.get('entityId'), str) else None


def add_pet(info, pet):
    pets, entity = _pets(info), _entity(pet)
    if pets is None or entity is None or entity in pets or find_copies(info, entity):
        return False
    pets[entity] = copy.deepcopy(dict(pet))
    return True


def find_copies(info, entity):
    """快照里这只宠物的所有副本（背包里一份，出战时在角色身上一份）。"""
    found = []
    pets = _pets(info) or {}
    if isinstance(pets.get(entity), dict):
        found.append(pets[entity])
    for index in (0, 1):
        pet = (_player(info, index) or {}).get('pet')
        if _entity(pet) == entity:
            found.append(pet)
    return found


def apply_lists(info, reply, *, skip_pets=False):
    """consume 扣、give 加（``localbag``）；另外认新宠和宠物经验，别的类型返回 False。"""
    def other(sign, row):
        if row.get('type') == 'petAttr':
            return True  # 宠物经验：升级由推送和刷图推算更新
        if row.get('type') == 'pet' and sign > 0:
            return skip_pets or add_pet(info, row.get('data'))
        return None
    return localbag.apply_lists(info, reply, other)


def capture(info, body, reply):
    if 'consume' not in reply and not add_item(info, body.get('itemId'), -1):
        return False  # 失败的捕捉回复不一定带 consume：一次捕捉扣一个葫芦
    return apply_lists(info, reply)


def transfer(info, body, to_bag):
    """仓库存取的回复只有 code（2026-12-05 实测）；客户端也按请求里的数量记账。"""
    count, item = state.num(body.get('count')), body.get('itemId')
    if count is None or count <= 0:
        return False
    sign = 1 if to_bag else -1
    return add_item(info, item, sign * count) and add_item(info, item, -sign * count, warehouse=True)


def equip(info, body, reply):
    """上阵：宠物从背包挪到出战位；位上原来的那只回背包（PutonItemCmd）。"""
    entity, index = body.get('entityId'), body.get('index')
    pets, slot = _pets(info), _player(info, index)
    if (pets is None or slot is None or reply.get('equipEntityId') != entity or reply.get('index') != index
            or not isinstance(pets.get(entity), dict)):
        return False
    old = slot.get('pet')
    if old is not None:
        if _entity(old) is None or reply.get('oldEntityId', old['entityId']) != old['entityId']:
            return False
        pets[old['entityId']] = old
    elif reply.get('oldEntityId'):
        return False
    slot['pet'] = pets.pop(entity)
    return True


def takeoff(info, body, reply):
    """卸下：出战位上的宠物回背包（PutdownItemCmd）。"""
    index = body.get('index')
    pets, slot = _pets(info), _player(info, index)
    pet = slot.get('pet') if slot is not None else None
    if pets is None or _entity(pet) is None or reply.get('index') != index or reply.get('entityId') != pet['entityId']:
        return False
    pets[pet['entityId']] = slot.pop('pet')
    return True


def free(info, body, reply):
    """放生：从背包删掉（PetHorseProxy.freeBack）。出战中的宠物不放，先卸下。"""
    entity, pets = body.get('entityId'), _pets(info)
    if pets is None or reply.get('entityId') != entity or entity not in pets:
        return False
    if any(_entity((_player(info, i) or {}).get('pet')) == entity for i in (0, 1)):
        return False
    pets.pop(entity)
    return True


def update_pet(info, pet):
    """回复/推送里的整只宠物覆盖快照里的每一份副本（PetHorseManager.updateItem）。"""
    copies = find_copies(info, _entity(pet)) if _entity(pet) else []
    for target in copies:
        target.clear()
        target.update(copy.deepcopy(dict(pet)))
    return bool(copies)


def remove_skill(info, body, reply):
    """遗忘潜能：回复里带改好的整只宠物，consume 去灵花、give 益灵花（useItemBack）。"""
    pet = reply.get('pet')
    if _entity(pet) != body.get('entityId') or not reply.get('consume') or not reply.get('give'):
        return False
    return update_pet(info, pet) and apply_lists(info, reply, skip_pets=True)


def buy(info, reply):
    return bool(reply.get('give')) and bool(reply.get('consume')) and apply_lists(info, reply)
