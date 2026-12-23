"""自绘控件和设计令牌（PySide6）。界面各处都从这里取：from .widgets import …；加了新控件要给外面用，在下面补上名字。

theme.py     颜色、字体、圆角的画法
windows.py   独立窗口：刚显示时补画、摆放位置
layout.py    横排竖排、折行、滚动的一页
motion.py    展开收起、滑动的衔接动画
text.py      标签、长说明、悬停说明
controls.py  按钮、开关、输入框、勾选框等能点能填的
menus.py     下拉框、右键菜单
stage.py     弹窗背后变暗的那一层、打开和关掉的动画
dialog.py    弹窗外壳、提示、确认

所有控件都画在主窗口自己的画面上，不向系统另要子窗口：最小化后恢复、切页都是一次画完。
尺寸一律写逻辑像素，高分屏的缩放交给 Qt。样子要精简：白底、浅灰圆角卡片，不画边框和分隔线，靠对齐和留白分开；颜色都在 theme.py 里。
独立窗口建好时都要调 repaint_after_show：系统会不打招呼地把背后的画面写进刚显示的窗口。
"""

from .theme import (ACCENT, BG, CARD, CAUTION, CHOSEN, FAINT, PICKED, RED, SIDEBAR, STATUS_COLOR, SUB, TEXT, WARN, apply_theme, fit, font, frame,
                    measure, pill, rounded, set_fg, turning_arrow)
from .windows import hold, repaint_after_show
from .layout import FlowLayout, clear_layout, hbox, scroll_page, steady_width, vbox
from .motion import Folds, Reveal, Unroll
from .text import ElideLabel, NoteLabel, PickLabel, elide_label, hint, label, set_tip, tip
from .controls import (AccountRow, Card, Check, Chip, ClockField, Field, Fill, Hoverable, LinkRow, ProgressBar, RButton, Segmented, SlotRow,
                       StatusPill, Steady, Switch, TextButton)
from .menus import PopupMenu, Select
from .stage import close_dialogs, dialog_open
from .dialog import Dialog, ask_choice, ask_confirm, notice

__all__ = [
    "ACCENT", "BG", "CARD", "CAUTION", "CHOSEN", "FAINT", "PICKED", "RED", "SIDEBAR", "STATUS_COLOR", "SUB", "TEXT", "WARN", "apply_theme", "fit",
    "font", "frame", "measure", "pill", "rounded", "set_fg", "turning_arrow", "hold", "repaint_after_show", "FlowLayout", "clear_layout", "hbox", "scroll_page",
    "steady_width", "vbox", "Folds", "Reveal", "Unroll", "ElideLabel", "NoteLabel", "PickLabel", "elide_label", "hint", "label", "set_tip", "tip", "AccountRow", "Card",
    "Check", "Chip", "ClockField", "Field", "Fill", "Hoverable", "LinkRow", "ProgressBar", "RButton", "Segmented", "SlotRow", "StatusPill",
    "Steady", "Switch", "TextButton", "PopupMenu", "Select", "close_dialogs", "dialog_open", "Dialog", "ask_choice", "ask_confirm", "notice",
]
