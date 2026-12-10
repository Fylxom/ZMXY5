"""数据表结构比对：新一版的表和“代码验证过的那一版”相比，结构有没有变。

打包后的程序自动更新数据表时用（``data.table`` 第一次读每张表时比一次）：结构变了说明代码可能读错，
这张表就报错、用到它的功能停下——宁可不做，也不能按读错的数字多打。

``breaking``（报错）：表的形状变了；原来**每一行都有**的字段现在一行都没有了。
``changes``（只提示）：还包括值类型变了、原来只有部分行有的字段没了——真实数据里这类变化每周都有几处
（活动掉落表的稀疏列、同一字段有时是 2 有时是 "2;3"），而读这类字段的代码本来就是“读不懂就停”，所以不拦。
新增的表、字段、行都不算变化。字段的含义悄悄变了查不出来。
"""

from __future__ import annotations

from typing import Any, Mapping


def kind(value: Any) -> str:
    """值的类型大类。数字不分 int/float；空值单独一类，不参与比较。"""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "num"
    if isinstance(value, str):
        return "str"
    return "list" if isinstance(value, list) else "obj"


def shape(table: Any) -> tuple[int, dict[str, tuple[int, set[str]]]] | str:
    """``{id: 行对象}`` 形状的表 →（行数，{字段: (有这个字段的行数, 出现过的类型)}）；别的形状只记类型大类。"""
    if not isinstance(table, Mapping):
        return kind(table)
    rows = [r for r in table.values() if isinstance(r, Mapping)]
    if not rows or len(rows) != len(table):
        return "obj"
    fields: dict[str, tuple[int, set[str]]] = {}
    for row in rows:
        for key, value in row.items():
            count, types = fields.get(str(key), (0, set()))
            fields[str(key)] = (count + 1, types | {kind(value)})
    return len(rows), fields


def _diff(name: str, old: Any, new: Any) -> tuple[list[str], list[str]]:
    """（会让代码读错的变化，其余变化）"""
    before, after = shape(old), shape(new)
    if isinstance(before, str) or isinstance(after, str):
        same = before == after if isinstance(before, str) and isinstance(after, str) else False
        return ([] if same else [f"{name}：表的形状变了"]), []
    (rows, old_fields), (_, new_fields) = before, after
    hard, soft = [], []
    for field, (count, types) in old_fields.items():
        if field not in new_fields:
            (hard if count == rows else soft).append(f"{name}.{field}：字段没了")
            continue
        if count == rows and new_fields[field][0] < after[0]:
            soft.append(f"{name}.{field}：原来每行都有，现在有的行没有了")
        was, now = types - {"null"}, new_fields[field][1] - {"null"}
        if was and now and now != was:
            soft.append(f"{name}.{field}：值类型从 {'/'.join(sorted(was))} 变成了 {'/'.join(sorted(now))}")
    return hard, soft


def breaking(name: str, old: Any, new: Any) -> list[str]:
    return _diff(name, old, new)[0]


def changes(name: str, old: Any, new: Any) -> list[str]:
    hard, soft = _diff(name, old, new)
    return hard + soft
