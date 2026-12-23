"""导入即注册。新增任务：在本目录加一个文件，并在下面加一行 import。

这里主要决定界面显示顺序；core.py 还会按 first/last/terminal 调整执行顺序。
"""

from . import (  # noqa: F401
    double_drop, online_welfare,
)
from .events import festival  # noqa: F401
from .events import hallowmas  # noqa: F401
from .events import double11_dog  # noqa: F401
from . import (  # noqa: F401
    fulushou, growth_road, pet_collection, fairy_trial, mystery_shop, black_market, pet_elf, shanfa,
    monster_card, wish_pool, fairy_feed, union_warehouse, arena, treasure_cave, fairy_flag_shop,
    quick_develop, pet_trial, daily_quest, special, wanxiang_tree, tree_king, maze_free, refine,
    teacher, dungeons, alliance, vip_gift, month_card, limited, cyclic_trial,
)
from .events import game_high_jump  # noqa: F401
from .events import teacher_day  # noqa: F401
from .events import three_hit  # noqa: F401
from .events import danfang  # noqa: F401
from .events import pet_cup_guess  # noqa: F401
from . import (  # noqa: F401
    chapter_role, login_gift, limited_quest, dragon_treasure, relic_treasure, ancient, demon_tower, last_rewards,
    tree_king_nightmare, star_maze, time_boat, time_boat_auto, limited_shop, speed_develop, tongtian, tongtian_escort, ten_jue,
    teacher_trial, pet_brawl, pet_brawl_pve, pvp_match, star_seal, pet_catch,
)
from .pet_cultivation import task  # noqa: F401
from . import (  # noqa: F401
    arena_apply, garden, union_boss, boss_raid, uid_lookup, group_signin,
)
