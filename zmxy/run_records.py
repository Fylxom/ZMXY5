"""实战记录：源码运行时全量归档进项目；AppData 缓存只留最近几份完成记录，暂停的培养断点始终保留。"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

from .store import settings_path
from .tablesync import frozen

PROJECT = Path(__file__).resolve().parents[1]
KEEP_COMPLETED = 3
FOLDERS = {'boss': ('world_boss_log', '世界Boss'), 'pet': ('pet_cultivation_runs', '宠物潜能研究')}
PET_FILE_PREFIX = 'gpt_'  # 磁盘格式：用户已有的培养记录都用这个文件名前缀，不能改
PET_RELEASED_SUFFIX = '.released.jsonl'  # 同一轮已放生的宠物记录（journal.py），跟主断点一起归档、一起清理
EMPTY = {'records': 0, 'archived': 0, 'removed': 0, 'unfinished': 0, 'errors': 0}


def canonical(kind, root):
    return Path(root).resolve() == settings_path().with_name(FOLDERS[kind][0]).resolve()


def archive_root(kind):
    return None if frozen() else PROJECT / FOLDERS[kind][1] / '实战记录'


def _replace(temp, destination):
    """目标可能被杀毒或索引短暂占用，稍等几次。"""
    for delay in (.02, .05, .1, .2, .4):
        try:
            return os.replace(temp, destination)
        except PermissionError:
            time.sleep(delay)
    os.replace(temp, destination)


def archive_file(kind, root, file, blob=None):
    """项目副本与 blob（默认读源文件）逐字节一致才返回 True；不改源文件。"""
    target_root = archive_root(kind)
    if target_root is None:
        return False
    root, file = Path(root).resolve(), Path(file).resolve()
    if not file.is_relative_to(root):
        raise ValueError('记录文件超出缓存目录')
    destination = target_root.resolve() / file.relative_to(root)
    blob = file.read_bytes() if blob is None else blob
    if destination.is_file() and destination.read_bytes() == blob:
        return True
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = destination.with_name(f'.{destination.name}.{uuid.uuid4().hex}.tmp')
    temp.write_bytes(blob)
    _replace(temp, destination)
    if destination.read_bytes() != blob:
        raise OSError('归档副本校验失败，缓存未清理')
    return True


def _complete(kind, file, row):
    """记录是否已完成；不是有效记录返回 None，这种文件不归档也不清理。"""
    if not isinstance(row, dict):
        return None
    if kind == 'boss':  # 一场结束才落盘，没有续跑断点
        return True if all(k in row for k in ('time', 'boss', 'players', 'outcome')) else None
    if (row.get('version') != 1 or row.get('owner') != file.parent.name
            or file.name != f"{PET_FILE_PREFIX}{row.get('runId')}.json"):
        return None
    return row.get('status') == 'completed' and not row.get('pending') and not row.get('field')


def _sidecar(file):
    return file.with_name(file.stem + PET_RELEASED_SUFFIX)


def maintain(kind, root):
    """先归档全部有效记录（打包版不归档），再清理超额的完成缓存；归档失败的留在原地。"""
    root = Path(root).resolve()
    result = dict(EMPTY)
    if not root.is_dir():
        return result
    completed = []
    for file in root.glob('*.json') if kind == 'boss' else root.rglob(f'{PET_FILE_PREFIX}*.json'):
        try:
            blob = file.read_bytes()
            complete = _complete(kind, file, json.loads(blob))
            if complete is None:
                continue
            stamp = file.stat().st_mtime_ns
            if archive_root(kind) is not None:
                archive_file(kind, root, file, blob)
                if kind == 'pet' and _sidecar(file).is_file():
                    archive_file(kind, root, _sidecar(file))
                result['archived'] += 1
        except (OSError, ValueError):
            result['errors'] += 1
            continue
        result['records'] += 1
        if complete:
            completed.append((stamp, file.name, file, blob))
        else:
            result['unfinished'] += 1
    completed.sort(key=lambda r: r[:2], reverse=True)
    for stamp, _, file, blob in completed[KEEP_COMPLETED:]:
        try:
            if file.stat().st_mtime_ns == stamp and file.read_bytes() == blob:  # 期间改过的不算旧缓存
                file.unlink()
                if kind == 'pet':
                    _sidecar(file).unlink(missing_ok=True)
                result['removed'] += 1
        except OSError:
            pass
    return result


def maintain_all(base=None):
    """归档不可用不能挡住界面启动，缓存原样保留。"""
    base = Path(base) if base is not None else settings_path().parent
    results = {}
    for kind, names in FOLDERS.items():
        try:
            results[kind] = maintain(kind, base / names[0])
        except (OSError, ValueError):
            results[kind] = {**EMPTY, 'errors': 1}
    return results
