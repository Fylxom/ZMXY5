"""任务框架的入口：任务文件、界面和命令行都从这里 import。

taskdef.py   结果类型、异常、@task 注册表
activity.py  运行中的任务登记、三种停止
session.py   Session（受控发包）
context.py   一个执行项 Account、任务拿到的 TaskContext
door.py      登录进角、接连几项共用一次登录、只登录读一下
runner.py    run_account：一个执行项从头做到尾
batch.py     run_batch：多个账号、存档一起做；暂停后还剩哪些
"""

from .activity import engaged, force_stop, stop_after, stopping
from .batch import pending, run_batch, task_order
from .context import Account, TaskContext
from .door import Door, read_auto, read_clock, read_info
from .runner import hosting, inject, run_account
from .session import Session, TeamLink, login_lock, wanted
from .taskdef import (BAG_FULL_HINT, BLOCKED, DISPLAY_ORDER, ERROR, FORCE_STOP_HINT, PAUSED, PROGRESS, REGISTRY, SKIPPED,
                      SUBMITTED, TODO, UNCERTAIN, Choices, ForceStop, GuardViolation, Pick, TaskResult, TaskSpec,
                      InterleavedKick, UncertainOutcome, display_rank, is_bag_full, is_kicked, kicked_unsure, load_tasks, named_tasks, run_order, task)
