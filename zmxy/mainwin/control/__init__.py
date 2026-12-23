"""本机控制接口（照 Surge 的 External Controller，2026-11-22 用户要求：让 AI 一条命令就能查、改、执行，不用点界面）。

主程序开着时在 127.0.0.1 的随机端口监听，端口和口令写进设置文件夹的 ``controller.json``（``cli.controller_path()``）。客户端是 ``python -m zmxy.cli``。

协议：一行 JSON 请求 ``{"token": 口令, "cmd": 命令, "args": {...}}``；回一行或多行 JSON，最后一行带 ``"end": true``，
出错是 ``{"error": 说明, "end": true}``。``run`` 边执行边回进度，``watch`` 一直推日志直到客户端断开。
执行走主程序原来的路：消费保护、路由声明、同账号互斥都照旧。命令都在界面线程里处理。

加一条命令：在下面合适的文件里写一个方法，上面标 ``@command("命令名")``，再到 ``cli.py`` 加对应的写法。
* ``base``     连接、口令、找账号和任务、等后台读取的结果
* ``settings`` 查看和修改：状态、任务开关和选项、日志、定时、全局开关、存档设置、账号
* ``running``  执行、继续、停止，把结果推给等着的客户端
* ``reading``  要登录读的：自动配置、时光之舟、识别活动、选择框能选什么、对手预览、估伤、UID 资料
* ``tools``    导出手机技能、程序更新、狗卡轮转
"""

from __future__ import annotations

from .base import ControlBase
from .reading import ReadingCommands
from .running import RunningCommands
from .settings import SettingsCommands
from .tools import ToolCommands


class ControlMixin(SettingsCommands, RunningCommands, ReadingCommands, ToolCommands, ControlBase):
    """主窗口的控制接口部分。"""
