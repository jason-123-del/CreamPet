"""宠物主窗口：透明置顶、坐/趴两姿势、逐帧过渡、表情与大小调节。

设计取舍：小猫不再满屏走、站、躺——只保留两个安静姿势：
- 坐着（睁眼 / 眨眼用闭眼帧）
- 趴着（放松脸休息 → 闭眼睡觉，睡觉时身体有轻微呼吸起伏）

表情（只换脸不换身体位置，表情帧与姿势锚点帧像素级对齐）：
- 摸摸头 / 双击 → 开心脸（眯眼笑 + 腮红），保持 HAPPY_HOLD 秒；
- 从高处被摔下来（撞击强度 > CRY_IMPACT）→ 哭哭脸（眼泪汪汪），保持 CRY_HOLD 秒，
  趴着被摔会自己爬起来哭；
- 趴着清醒时始终是放松脸（半眯眼 + 淡淡的笑），睡着后换成闭眼帧。

"坐 → 趴"与"趴 → 坐"之间不是交叉淡化，而是播放一组逐帧手绘过渡帧
（assets/cat_down_1..9.png 共 9 张中间帧，前后各加一拍"预备/落定"帧，共 11 帧）；
"趴 → 坐"直接把同一组帧倒序播放（收爪 → … → 前倾起势），两个方向共用一套图，
尺寸/构图天生一致。每帧停留时长单独标定（慢起 → 中段略快 → 慢收，整段约 2 秒）；
60fps 的 _tick 里，帧与帧之间再用 smoothstep 缓入缓出的补间做交叉淡入——
两张半透明贴图在离屏缓冲里用"预乘 alpha 相加"合成（不是普通叠加），
中间帧的亮度/透明度全程不变，不会发灰闪烁。另外每张素材在 pupil_align.json
里记录了"两眼瞳孔中点相对画布中心的水平偏移"，绘制时把偏移平移掉，
相邻帧的猫头始终落在窗口正中，不会左右滑移或重影。
睡着时的呼吸起伏用包络渐入/渐出（相位从 0 开始），入睡瞬间不会突然拉伸身体。
所有贴图都以"底部中心 + 对齐偏移"为锚点绘制在固定窗口内，窗口大小 = 基础尺寸 × 缩放比例，
缩放比例可在右键菜单"大小"里选预设，或按住 Ctrl 滚轮无级调节（QSettings 记住）。

提醒到期时按提醒的强度（普通 / 加强 / 强烈）决定表现：强度越高气泡越大、
停留越久、连说越多遍、爱心越多（样式见 core.reminder_style），多遍播报由
reminder_repeat 定时器排队完成；普通说话（say）会打断正在排队的提醒连播。

拖拽抛掷：拖着猫移动时记录鼠标轨迹（时间 + 全局坐标），松手时取最后约 0.1 秒的
平均速度当初始速度（vx, vy），交给 core.motion.step_throw 做抛物线飞行：
重力加速下落，撞到屏幕左右边缘 / 顶边按 WALL_BOUNCE 反弹，直到落地；
飞行中身体顺着水平速度方向倾斜。松手前已停住（或速度太小）就只是原地落下。

界面层只负责"怎么表现"；节奏决策来自 core.behavior（纯逻辑，可单独测试）：
坐着 sit_s() 秒 → 趴下 → 睁眼放松 lie_awake_s() 秒 → 闭眼睡 sleep_s() 秒 → 醒来坐回去。
"""
from __future__ import annotations

import json
import math
import os
import random
import sys
import time
from datetime import datetime, timedelta

from PyQt6.QtCore import Qt, QElapsedTimer, QRect, QRectF, QSettings, QTimer
from PyQt6.QtGui import (
    QActionGroup,
    QColor,
    QContextMenuEvent,
    QFont,
    QImage,
    QMouseEvent,
    QPainter,
    QPixmap,
    QWheelEvent,
)
from PyQt6.QtWidgets import QApplication, QMenu, QWidget

from .. import autostart, quotes
from ..core.behavior import BLINK_HOLD_MS, BehaviorEngine
from ..core.motion import EDGE_TOLERANCE, clamp_x, step_throw
from ..core.reminder_style import NORMAL_STYLE, reminder_lines, style_for
from ..core.scheduler import REPEAT_INTERVAL
from ..core.storage import load_reminders, save_reminders
from ..paths import ASSETS, QUOTES_FILE, REMINDERS_FILE
from .bubble import Bubble
from .dialogs import AddReminderDialog, ManageRemindersDialog


ORG, APP = "CreamPet", "CreamPet"
FLOOR_MARGIN = 2

# 逐帧过渡节奏：每帧的停留时长（秒），逐帧单独标定，不再是"每帧一样快"的匀速播放。
# 节奏是"慢起 → 中段略快 → 慢收"：动作最舒展的中间帧过得快一些，
# 起始的预备拍和终点的落定拍停留久一些，让整段动作看起来有蓄力和收势。
#   帧序列 = 起始姿势预备拍 + 9 张手绘中间帧 + 终态落定拍
#   坐 → 趴：坐姿预备 + down_1..9 + 趴姿落定 = 11 帧，合计 2.02s
#   睡醒 → 坐：趴姿睁眼清醒拍 + down_9..1（倒序复用）+ 坐姿落定 = 11 帧，合计 2.10s
#   醒着趴 → 坐：down_9..1（倒序复用）+ 坐姿落定 = 10 帧（没有睁眼拍），合计 1.76s
# 起身与趴下共用同一组 9 张手绘帧（倒序播放），两个方向的尺寸/构图完全一致。
DOWN_DWELL = (0.26, 0.20, 0.18, 0.16, 0.15, 0.15, 0.14, 0.14, 0.16, 0.18, 0.30)
UP_SLEEP_DWELL = (0.34, 0.20, 0.18, 0.16, 0.15, 0.15, 0.14, 0.14, 0.16, 0.18, 0.30)
UP_AWAKE_DWELL = UP_SLEEP_DWELL[1:]

# 帧间补间（in-between）：每一帧停留的"开头 blend 秒"内，从上一帧交叉淡入到本帧
# （smoothstep 缓入缓出，首尾速度为 0），之后是纯本帧的极短停顿。
# 补间时长接近停留时长（约 0.8 倍）：刚停稳下一帧就开始淡入，
# 60fps 的 _tick 每段渲染约 9~14 个中间混合帧，帧与帧之间几乎连成连续运动。
# 没有补间时画面是几 fps 的"硬切翻页"，补间太短则仍有明显的"停—动—停"阶梯感。
# 第一项对下行是 0（坐姿预备拍与静止坐姿是同一张图）；上行第一项是从"睡着闭眼"
# 淡入到"睁眼清醒"（醒着起身时是从趴姿放松脸淡入到 down_9）。每项都 <= 对应帧的停留时长。
DOWN_BLEND = (0.00, 0.16, 0.14, 0.13, 0.12, 0.12, 0.11, 0.11, 0.13, 0.15, 0.24)
UP_SLEEP_BLEND = (0.18, 0.16, 0.14, 0.13, 0.12, 0.12, 0.11, 0.11, 0.13, 0.15, 0.24)
UP_AWAKE_BLEND = UP_SLEEP_BLEND[1:]

# 睡着时的呼吸起伏：sy 乘以 (1 ± BREATH_AMP)，周期 2π/BREATH_SPEED ≈ 4.05s。
# 幅度带一个 0→1 的包络（入睡后 BREATH_FADE_IN 秒内线性渐入，醒来 0.25s 内渐出），
# 且相位从 0 开始：sin(0)=0，所以入睡的一瞬间幅度为 0，不会"突然拱一下背"。
BREATH_AMP = 0.012            # 呼吸起伏幅度（相对身高的比例，±1.2%）
BREATH_SPEED = 1.55           # 呼吸相位速度（rad/s）
BREATH_FADE_IN = 0.9          # 入睡后呼吸幅度渐入时长（秒）
BREATH_FADE_OUT = 0.25        # 醒来时呼吸幅度渐出时长（秒）
TICK_MS = 16                  # 刷新间隔：约 60fps，补间更顺滑

# 表情节奏：摸摸/双击 → 开心脸；从高处摔落 → 哭哭脸；趴着清醒 → 放松脸（在 POSE_FILES 里）
HAPPY_HOLD = 2.2              # 开心脸保持时长（秒）
CRY_HOLD = 3.6                # 哭哭脸保持时长（秒；趴着被摔要先爬起来，起身 1.76s 后还能哭 ≈1.8 秒）
CRY_IMPACT = 0.25             # 撞击强度阈值（落地速度/2800）：0.25 ≈ 从 100px 高处掉下，超过就摔哭
LAND_SAY_IMPACT = 0.15        # 轻放/小高度落地（≈ 35px 以上）时说一句台词，但不哭

# 拖拽抛掷：松手时把鼠标最后约 0.1 秒的速度作为猫的初速度（抛物线飞行 + 撞屏幕边缘反弹）
THROW_WINDOW_S = 0.10         # 估算松手速度的回看时间窗（秒）：窗口首尾两点的平均速度
THROW_STALE_S = 0.09          # 最后一个移动样本比这还旧 → 松手前已停住，不算甩
THROW_MIN_SPEED = 120.0       # 松手速度低于它不算甩（像素/秒），直接松手落下
THROW_MAX_SPEED = 2600.0      # 抛出速度上限（像素/秒），防止一下甩飞
THROW_TILT_PER_PX = 0.008     # 飞行中身体顺水平速度倾斜的系数（度 / 像素每秒）

SCALE_MIN, SCALE_MAX = 0.5, 2.0
SCALE_WHEEL_STEP = 0.08         # Ctrl+滚轮 每格（120）缩放步进
SCALE_PRESETS = (("小", 0.7), ("标准", 1.0), ("大", 1.4), ("超大", 1.8))

# 姿势 -> (清醒帧, 闭眼帧)。趴着清醒时用放松表情帧（半眯眼 + 淡淡的笑），睡着用闭眼帧
POSE_FILES = {
    "sit": ("cat_sit_open.png", "cat_sit_closed.png"),
    "lie": ("cat_prone_relaxed.png", "cat_prone_closed.png"),
}
# 临时表情 -> 贴图（坐姿专用，只换脸；趴着清醒的放松脸已在 POSE_FILES 里）
MOOD_FILES = {
    "happy": "cat_sit_happy.png",
    "cry": "cat_sit_cry.png",
}
# 趴下过渡：9 张手绘中间帧，按播放顺序（高度一路单调矮下去：408→397→…→325）：
# 前倾起势 → 迈爪 → 前撑 → 屈肘 → 半卧 → 卧平 → 落定 → 收拢 → 收爪。
# 起身过渡不另出图：把同一组帧倒序播放（收爪 → … → 前倾起势 → 坐姿），
# 两个方向共用一套图，尺寸/构图天生一致，不会再出现"趴下顺、起身跳"。
DOWN_FILES = [f"cat_down_{i}.png" for i in range(1, 10)]
TRANS_FILES = {
    "down": DOWN_FILES,
    "up": list(reversed(DOWN_FILES)),
}

LINES_PAT = ["呼噜呼噜~", "好舒服…", "再摸一下！", "嘿嘿，好痒"]
LINES_DRAG = ["哇——", "放我下来！", "飞起来啦~"]
LINES_LAND = ["稳稳落地！", "安全着陆~", "嘿，站得稳稳的"]
LINES_CRY = ["呜呜…摔疼了…", "哎哟！屁股好痛…", "呜呜…要抱抱才能起来"]
LINES_WAKE = ["唔…几点了…", "再睡五分钟嘛…", "睡醒啦！"]
LINES_SPECIAL = ["哇！好痒～", "最喜欢你了！", "嘿嘿嘿"]


def load_pixmap(name: str) -> QPixmap:
    pm = QPixmap(str(ASSETS / name))
    pm.setDevicePixelRatio(2.0)  # 素材是 2x 高清图，逻辑尺寸减半
    return pm


def load_align() -> dict[str, float]:
    """读取 assets/pupil_align.json（素材名 → 瞳孔中点水平偏移比例）。

    比例 =（两眼瞳孔中点 − 画布中心）/ 画布宽，负值表示瞳孔偏左。
    文件缺失或损坏时返回空表（退化为不做对齐，不影响运行）。
    """
    try:
        raw = json.loads((ASSETS / "pupil_align.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, float] = {}
    for name, value in raw.items():
        try:
            out[str(name)] = float(value)
        except (TypeError, ValueError):
            continue
    return out


class Pet(QWidget):
    def __init__(self):
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle("奶油")
        self.setCursor(Qt.CursorShape.OpenHandCursor)

        # ---- 贴图 ----
        # 每张已加载的 QPixmap 登记"瞳孔对齐比例"（id(pm) -> ratio），绘制时按它平移
        align = load_align()
        self._align: dict[int, float] = {}

        def lp(name: str) -> QPixmap:
            pm = load_pixmap(name)
            self._align[id(pm)] = align.get(name, 0.0)
            return pm

        self.pix: dict[str, tuple[QPixmap, QPixmap]] = {}
        for pose, (open_name, closed_name) in POSE_FILES.items():
            self.pix[pose] = (lp(open_name), lp(closed_name))
        self.mood_pix: dict[str, QPixmap] = {
            mood: lp(name) for mood, name in MOOD_FILES.items()
        }
        # 趴下 = 9 张手绘帧；起身 = 同一组 QPixmap 对象倒序复用（不是重新加载一遍），
        # 两个方向天然共用同一套图，尺寸/构图完全一致。
        self.trans: dict[str, list[QPixmap]] = {
            "down": [lp(name) for name in TRANS_FILES["down"]],
        }
        self.trans["up"] = list(reversed(self.trans["down"]))

        # 基础窗口尺寸：高 = 所有贴图里最大的逻辑高度；宽要能装下"按瞳孔对齐平移后"
        # 的所有贴图——每张贴图横向平移 -ratio*逻辑宽 后再以窗口中线为底边中心绘制，
        # 半宽取所有贴图平移后向左/右伸出量的最大值，任何一帧都不会被窗口边缘裁掉。
        all_pix = [p for pair in self.pix.values() for p in pair]
        all_pix += list(self.mood_pix.values())
        all_pix += [p for frames in self.trans.values() for p in frames]
        half_w = max(
            (0.5 + abs(self._align.get(id(p), 0.0)))
            * p.deviceIndependentSize().width()
            for p in all_pix
        )
        self._base_w = 2 * math.ceil(half_w)
        self._base_h = math.ceil(
            max(p.deviceIndependentSize().height() for p in all_pix)
        )

        # ---- 缩放设置（QSettings 里记住上次大小）----
        s = QSettings(ORG, APP)
        try:
            self._scale = float(s.value("scale", 1.0))
        except (TypeError, ValueError):
            self._scale = 1.0
        self._scale = max(SCALE_MIN, min(SCALE_MAX, self._scale))
        self._w = max(1, round(self._base_w * self._scale))
        self._h = max(1, round(self._base_h * self._scale))
        self.setFixedSize(self._w, self._h)

        # ---- 核心逻辑（不依赖界面，可测试）----
        self._engine = BehaviorEngine()
        self._scheduler = load_reminders(REMINDERS_FILE)
        if not REMINDERS_FILE.exists() and len(self._scheduler) == 0:
            # 首次运行：种一条开箱即用的久坐提醒（每 40 分钟），可在管理提醒里删改
            first_due = datetime.now().replace(microsecond=0) + timedelta(minutes=40)
            self._scheduler.add(
                "起来活动一下，喝口水",
                first_due,
                REPEAT_INTERVAL,
                interval_min=40,
            )
            self._save_reminders()

        # ---- 姿势 / 动作状态 ----
        self.state = "idle"          # idle / trans / hold / drag / fall
        self.pose = "sit"            # sit / lie
        self._asleep = False         # 趴着且闭眼（睡着）
        self._blinking = False
        self._x = 0.0                # 窗口左上角（浮点）
        self._y = 0.0
        self._vx = 0.0               # 抛掷飞行速度（像素/秒；被拖拽时由鼠标轨迹给出）
        self._vy = 0.0
        self._tilt = 0.0
        self._breath = 0.0           # 呼吸幅度包络 0~1（渐入/渐出，避免入睡瞬间跳变）
        self._breath_t = 0.0         # 呼吸相位（秒）
        self._mood: str | None = None  # 临时表情：None / "happy"（被摸摸）/ "cry"（被摔疼）
        self._mood_t = 0.0           # 当前临时表情的剩余时间（秒）
        self._squash_t = 10.0
        self._squash_amp = 0.0
        self._hearts: list[dict] = []

        # ---- 节律计划 & 逐帧过渡 ----
        self._plan: str | None = None   # lie_down / close_eyes / wake
        # {"dir","frames","i","t","dwells","blends","from","sleep_after"}
        # dwells / blends 与 frames 一一对应；from = 过渡开始前正显示的姿势帧（补间起点）
        self._trans: dict | None = None
        self._blend_buf: QImage | None = None    # 补间用的离屏图层 A（预乘 ARGB，按需重建）
        self._blend_buf2: QImage | None = None   # 补间用的离屏图层 B

        # ---- 提醒连播（强度 > 1 时同一个提醒连说几遍）----
        self._reminder_queue: list[str] = []
        self._reminder_style = NORMAL_STYLE

        # ---- 鼠标状态 ----
        self._press_global = None
        self._drag_offset = None
        self._dragging = False
        self._last_global = None
        self._woke_by_drag = False
        # 拖拽轨迹：[(time.perf_counter(), 全局 x, 全局 y), ...]，松手时用来估算抛出速度
        self._drag_trail: list[tuple[float, float, float]] = []

        self.bubble = Bubble(self)

        # ---- 定时器 ----
        self._clock = QElapsedTimer()
        self._clock.start()
        self.tick_timer = QTimer(self)
        self.tick_timer.timeout.connect(self._tick)
        self.tick_timer.start(TICK_MS)

        self.decide_timer = QTimer(self)
        self.decide_timer.setSingleShot(True)
        self.decide_timer.timeout.connect(self._on_plan)

        self.blink_timer = QTimer(self)
        self.blink_timer.setSingleShot(True)
        self.blink_timer.timeout.connect(self._do_blink)

        self.blink_hold = QTimer(self)
        self.blink_hold.setSingleShot(True)
        self.blink_hold.timeout.connect(self._end_blink)

        self.click_timer = QTimer(self)
        self.click_timer.setSingleShot(True)
        self.click_timer.timeout.connect(self._on_single_click)

        self.reminder_timer = QTimer(self)
        self.reminder_timer.timeout.connect(self._check_reminders)
        self.reminder_timer.start(1000)  # 每秒检查是否有提醒到期

        self.reminder_repeat = QTimer(self)
        self.reminder_repeat.setSingleShot(True)
        self.reminder_repeat.timeout.connect(self._show_reminder_line)

        # ---- 初始位置（恢复上次的横向位置，纵向始终贴地）----
        avail = QApplication.primaryScreen().availableGeometry()
        floor = avail.bottom() - self._h + 1 - FLOOR_MARGIN
        self._x = float(int(s.value("pos/x", avail.right() - self._w - 80)))
        self._y = float(floor)
        if not self._visible_on_any_screen(
            QRect(round(self._x), round(self._y), self._w, self._h)
        ):
            self._x = float(avail.right() - self._w - 80)
            self._y = float(floor)
        self.move(round(self._x), round(self._y))
        self._schedule_blink()
        self._enter_idle()

    # ---------- 屏幕与位置 ----------
    def _screen(self):
        center = self.frameGeometry().center()
        return QApplication.screenAt(center) or QApplication.primaryScreen()

    def _floor_y(self) -> float:
        avail = self._screen().availableGeometry()
        return float(avail.bottom() - self._h + 1 - FLOOR_MARGIN)

    def _visible_on_any_screen(self, rect: QRect | None = None) -> bool:
        rect = rect or self.frameGeometry()
        return any(
            scr.availableGeometry().adjusted(-60, -60, 60, 60).contains(rect)
            for scr in QApplication.screens()
        )

    def _apply_pos(self) -> None:
        self.move(round(self._x), round(self._y))

    def _save_pos(self) -> None:
        s = QSettings(ORG, APP)
        s.setValue("pos/x", int(round(self._x)))
        s.setValue("pos/y", int(round(self._y)))

    def _save_scale(self) -> None:
        s = QSettings(ORG, APP)
        s.setValue("scale", round(self._scale, 3))

    def _save_reminders(self) -> bool:
        """保存提醒；写不进去时返回 False（槽函数里漏出异常会让 PyQt6 直接终止进程）。"""
        try:
            save_reminders(REMINDERS_FILE, self._scheduler)
        except OSError as exc:
            print(f"提醒保存失败：{exc}", file=sys.stderr)
            return False
        return True

    def _save_all(self) -> None:
        self._save_pos()
        self._save_scale()
        self._save_reminders()

    # ---------- 大小调节 ----------
    def _set_scale(self, value: float, announce: bool = False) -> None:
        """把小猫缩放到 value 倍（0.5~2.0），保持脚底位置不动并贴地。"""
        value = max(SCALE_MIN, min(SCALE_MAX, float(value)))
        value = round(value, 3)
        if abs(value - self._scale) < 1e-3:
            return
        old = self._scale
        avail = self._screen().availableGeometry()
        foot_x = self._x + self._w / 2.0
        self._scale = value
        self._w = max(1, round(self._base_w * value))
        self._h = max(1, round(self._base_h * value))
        self.setFixedSize(self._w, self._h)
        self._x = float(
            clamp_x(
                foot_x - self._w / 2.0,
                float(self._w),
                float(avail.left()),
                float(avail.right()),
            )
        )
        self._y = float(avail.bottom() - self._h + 1 - FLOOR_MARGIN)
        self._apply_pos()
        self._save_scale()
        self._save_pos()
        if self.bubble.isVisible():
            self.bubble.follow()
        self.update()
        if announce:
            self.say("变大一点啦~" if value > old else "变小一点啦~", 1600)

    def wheelEvent(self, e: QWheelEvent) -> None:
        # 仅当按住 Ctrl 时才缩放，普通滚轮不影响宠物
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            steps = e.angleDelta().y() / 120.0
            if steps:
                self._set_scale(
                    self._scale + steps * SCALE_WHEEL_STEP, announce=True
                )
            e.accept()
            return
        e.ignore()

    # ---------- 表情 ----------
    def _set_mood(self, mood: str | None, seconds: float = 0.0) -> None:
        """切换临时表情（"happy" / "cry" / None），seconds 秒后自动恢复普通脸。"""
        self._mood = mood if mood in self.mood_pix else None
        self._mood_t = max(0.0, float(seconds)) if self._mood else 0.0
        self._blinking = False  # 有表情时不眨眼，避免闭眼帧把表情盖掉

    def _step_mood(self, dt: float) -> None:
        if self._mood is None:
            return
        self._mood_t -= dt
        if self._mood_t <= 0.0:
            self._set_mood(None)

    def _sit_frame(self) -> QPixmap:
        """坐姿的"当前表情帧"：开心 / 哭哭 / 普通睁眼（用作过渡的首尾拍）。"""
        if self._mood is not None:
            return self.mood_pix[self._mood]
        return self.pix["sit"][0]

    # ---------- 节律状态机 ----------
    def _enter_idle(self, schedule: bool = True) -> None:
        """回到自由节律状态：按当前姿势/睡眠决定下一件事什么时候发生。"""
        self.state = "idle"
        if not schedule:
            return
        if self.pose == "sit":
            self._schedule("lie_down", self._engine.sit_s())
        elif self._asleep:
            self._schedule("wake", self._engine.sleep_s())
        else:
            self._schedule("close_eyes", self._engine.lie_awake_s())

    def _schedule(self, plan: str, seconds: float) -> None:
        self._plan = plan
        self.decide_timer.start(max(50, int(seconds * 1000)))

    def _on_plan(self) -> None:
        plan = self._plan
        self._plan = None
        if plan is None or self.state != "idle" or self._dragging:
            return
        if plan == "lie_down":
            if self.pose == "sit":
                self._begin_transition("down")
        elif plan == "close_eyes":
            if self.pose == "lie" and not self._asleep:
                self._asleep = True
                self._schedule("wake", self._engine.sleep_s())
        elif plan == "wake":
            if self.pose == "lie" and self._asleep:
                self._begin_transition("up")

    # ---------- 逐帧过渡 ----------
    def _transition_frames(self, direction: str) -> list[QPixmap]:
        if direction == "down":
            # 坐姿预备拍（停一拍再动，沿用当前表情）→ 9 张手绘过渡帧 → 趴姿落定拍（放松脸）
            return [self._sit_frame()] + self.trans["down"] + [self.pix["lie"][0]]
        frames: list[QPixmap] = []
        if self._asleep:
            # 睡梦中醒来：先切到趴姿放松睁眼帧（睁眼清醒拍），再播放起身过渡
            frames.append(self.pix["lie"][0])
        # （醒着趴时）9 张手绘过渡帧倒序播放（收爪 → … → 前倾起势）→ 坐姿落定拍（沿用当前表情）
        return frames + self.trans["up"] + [self._sit_frame()]

    def _transition_dwells(self, direction: str) -> list[float]:
        """每帧停留时长，与 _transition_frames 的帧数一一对应。"""
        if direction == "down":
            return list(DOWN_DWELL)
        return list(UP_SLEEP_DWELL if self._asleep else UP_AWAKE_DWELL)

    def _transition_blends(self, direction: str) -> list[float]:
        """每帧开头用于"从上一帧淡入"的补间时长，与帧数一一对应（0 = 不补间）。"""
        if direction == "down":
            return list(DOWN_BLEND)
        return list(UP_SLEEP_BLEND if self._asleep else UP_AWAKE_BLEND)

    def _begin_transition(self, direction: str, sleep_after: bool = False) -> None:
        self.decide_timer.stop()
        self._plan = None
        self._blinking = False
        frames = self._transition_frames(direction)
        dwells = self._transition_dwells(direction)
        blends = self._transition_blends(direction)
        assert len(frames) == len(dwells) == len(blends), (
            direction, len(frames), len(dwells), len(blends)
        )
        assert all(0.0 <= b <= d for b, d in zip(blends, dwells)), (direction, blends, dwells)
        from_pix = self._current_pixmap()  # 过渡开始前正显示的帧（第一段补间的起点）
        self._trans = {
            "dir": direction,
            "frames": frames,
            "i": 0,
            "t": 0.0,
            "dwells": dwells,
            "blends": blends,
            "from": from_pix,
            "sleep_after": sleep_after,
        }
        self.state = "trans"

    def _step_transition(self, dt: float) -> None:
        tr = self._trans
        if tr is None:
            self.state = "idle"
            return
        tr["t"] += dt
        dwells = tr["dwells"]
        while tr["i"] < len(tr["frames"]):
            dwell = dwells[min(tr["i"], len(dwells) - 1)]
            if tr["t"] < dwell:
                return
            tr["t"] -= dwell
            tr["i"] += 1
        self._finish_transition()

    def _finish_transition(self) -> None:
        """过渡结束（或被打断时直接跳到终态），并重新排下一次节律。"""
        tr = self._trans
        self._trans = None
        if tr is None:
            return
        if tr["dir"] == "down":
            self.pose = "lie"
            self._asleep = bool(tr["sleep_after"])
            self._set_mood(None)  # 趴下后只有放松/闭眼两种脸，清掉坐姿的临时表情
        else:
            self.pose = "sit"
            self._asleep = False
            # 注意：这里不清表情——被摸摸叫醒 / 摔疼爬起来时，坐稳后还要接着开心或哭
        self._blinking = False
        self._tilt = 0.0
        self._enter_idle()

    # ---------- 醒来 / 睡觉 ----------
    def _wake_up(self, announce: bool = True) -> None:
        """让趴着的小猫坐起来；睡着时先睁眼再起身。被摸摸叫醒会笑着坐起来。"""
        if self.state == "trans":
            self._finish_transition()
        if self.pose != "lie" or self.state in ("drag", "fall"):
            return
        if announce:
            # 摸摸叫醒：落定拍直接坐成开心脸，过渡结束后再保持 HAPPY_HOLD 秒
            total = sum(self._transition_dwells("up"))
            self._set_mood("happy", total + HAPPY_HOLD)
        self._begin_transition("up")
        if announce:
            self._spawn_hearts(1)
            self.say(random.choice(LINES_WAKE), 2200)

    def _sleep_now(self) -> None:
        """右键"让它睡觉"：坐着就趴下并直接闭眼；趴着睁眼则直接闭眼。"""
        if self.state == "trans":
            self._finish_transition()
        if self.pose == "lie":
            if not self._asleep and self.state == "idle":
                self._asleep = True
                self._schedule("wake", self._engine.sleep_s())
            return
        self._begin_transition("down", sleep_after=True)
        self.say("晚安…做个好梦", 2400)

    # ---------- 每帧更新 ----------
    def _tick(self) -> None:
        dt = self._clock.restart() / 1000.0
        dt = max(0.008, min(dt, 0.05))
        self._squash_t += dt
        self._step_breath(dt)
        self._step_mood(dt)

        if self.state == "trans":
            self._step_transition(dt)
        elif self.state == "fall":
            self._step_fall(dt)
        else:
            self._tilt *= max(0.0, 1.0 - dt * 10)

        self._step_hearts(dt)
        if self.bubble.isVisible():
            self.bubble.follow()
        self.update()

    def _step_breath(self, dt: float) -> None:
        """睡着时的呼吸包络：幅度 0→1 渐入、1→0 渐出，相位归零后再起步。

        旧做法直接用 sin(全局时间) 乘固定幅度：入睡的一瞬间 sin 处在什么相位
        完全随机，身体会"啪"地拉伸 1.8%（就是看到的突然拱一下背）。
        改成包络之后，入睡瞬间幅度为 0，之后 ~0.9 秒内才慢慢起伏起来。
        """
        asleep_idle = self.pose == "lie" and self._asleep and self.state == "idle"
        if asleep_idle:
            self._breath = min(1.0, self._breath + dt / BREATH_FADE_IN)
            self._breath_t += dt
        else:
            self._breath = max(0.0, self._breath - dt / BREATH_FADE_OUT)
            if self._breath <= 0.0:
                self._breath_t = 0.0  # 完全醒来后相位清零，下次入睡从头渐入

    def _start_fall(self, vx: float = 0.0, vy: float = 0.0) -> None:
        """松手：带着松手时的鼠标速度 (vx, vy) 进入抛掷飞行（抛物线 + 边缘反弹）。"""
        floor = self._floor_y()
        if self._y >= floor - 2 and vy >= 0.0:
            # 只是原地拿起来又放下（松手时没有向上甩）：直接落地，不飞
            self._vx = 0.0
            self._vy = 0.0
            self._y = floor
            avail = self._screen().availableGeometry()
            self._x = clamp_x(
                self._x, float(self._w), float(avail.left()), float(avail.right())
            )
            self._squash_amp = 0.12
            self._squash_t = 0.0
            self._enter_idle()
            self._apply_pos()
            self._save_pos()
        else:
            self.state = "fall"
            self._vx = float(vx)
            self._vy = float(vy)
            if random.random() < 0.35:
                self.say(random.choice(LINES_DRAG), 1500)

    def _step_fall(self, dt: float) -> None:
        avail = self._screen().availableGeometry()
        self._x, self._y, self._vx, self._vy, landed, impact = step_throw(
            self._x,
            self._y,
            self._vx,
            self._vy,
            self._floor_y(),
            float(avail.left()) - EDGE_TOLERANCE,          # 左缘（与 clamp_x 同一容差）
            float(avail.right()) - self._w + EDGE_TOLERANCE,  # 右缘
            float(avail.top()),                             # 顶边
            dt,
        )
        if landed:
            self._squash_amp = 0.15 + 0.24 * impact
            self._squash_t = 0.0
            self._enter_idle()
            if impact > CRY_IMPACT:
                # 摔疼了：哭哭脸 + 委屈台词；趴着被摔会自己爬起来哭
                self._set_mood("cry", CRY_HOLD)
                self.say(random.choice(LINES_CRY), 2200)
                if self.pose == "lie":
                    self._wake_up(announce=False)
            elif impact > LAND_SAY_IMPACT:
                self.say(random.choice(LINES_LAND), 1600)
            self._save_pos()
        else:
            # 飞行中身体顺着水平速度方向倾斜（往哪边飞就往哪边偏）
            target = max(-18.0, min(18.0, self._vx * THROW_TILT_PER_PX))
            self._tilt += (target - self._tilt) * min(1.0, dt * 8.0)
        self._apply_pos()

    def _step_hearts(self, dt: float) -> None:
        for heart in self._hearts:
            heart["t"] += dt
        self._hearts = [h for h in self._hearts if h["t"] < 0.9]

    # ---------- 提醒 ----------
    def _check_reminders(self) -> None:
        fired = self._scheduler.pop_due()
        if not fired:
            return
        self._save_reminders()
        if self.state == "trans":
            self._finish_transition()
        if self._asleep or self.pose == "lie":
            self._wake_up(announce=False)
        # 全部念出来：一次性提醒触发后就删掉了，省略的内容再也查不到
        names = "、".join(r.text for r in fired)
        # 同时到期的多条提醒取最强的一档：喝水和起身同时到期、若其中一条是"强烈"，
        # 就用"强烈"的气泡和遍数播报，不会被另一条普通提醒冲淡。
        level = max(getattr(r, "intensity", 1) for r in fired)
        self._announce_reminder(names, level)

    def _announce_reminder(self, names: str, level: int) -> None:
        """按提醒强度播报：气泡样式随等级放大，并按 repeats 连说几遍（定时器排队）。"""
        st = style_for(level)
        self.reminder_repeat.stop()
        self._reminder_style = st
        self._reminder_queue = reminder_lines(names, st.repeats)
        self._spawn_hearts(st.hearts)
        self._show_reminder_line()

    def _show_reminder_line(self) -> None:
        """播报队列里的下一遍；后面还有就定时再播，最后一遍播完气泡自动消失。"""
        self.reminder_repeat.stop()
        if not self._reminder_queue:
            return
        line = self._reminder_queue.pop(0)
        st = self._reminder_style
        hold = max(st.hold_ms, quotes.quote_ms(line))  # 多条合并时句子长，多停一会儿
        self.bubble.say(line, hold, st)
        if self._reminder_queue:
            self.reminder_repeat.start(hold + st.gap_ms)

    def _add_reminder(self) -> None:
        dlg = AddReminderDialog(self)
        if dlg.exec() and dlg.values():
            text, due, repeat, interval_min, intensity = dlg.values()
            self._scheduler.add(
                text, due, repeat, interval_min=interval_min, intensity=intensity
            )
            if not self._save_reminders():
                self.say("记住了，但没能写进文件，重启后会忘掉…", 3600)
            elif repeat == REPEAT_INTERVAL:
                self.say(f"好的，每 {interval_min} 分钟提醒你：{text}", 3200)
            else:
                when = "明天" if due.date() > datetime.now().date() else "今天"
                self.say(f"记住啦：{when} {due:%H:%M}，{text}", 3000)

    def _manage_reminders(self) -> None:
        dlg = ManageRemindersDialog(self._scheduler, self)
        dlg.exec()
        if not self._save_reminders():
            self.say("改动没能写进文件，重启后会变回去…", 3600)

    # ---------- 语录 / 自启动 ----------
    def _new_quote(self) -> None:
        q = quotes.random_quote(QUOTES_FILE)
        self.say(q, quotes.quote_ms(q))
        self._spawn_hearts(1)

    def _edit_quotes(self) -> None:
        try:
            quotes.ensure_file(QUOTES_FILE)
            os.startfile(QUOTES_FILE)  # type: ignore[attr-defined]
            self.say("改完保存，下一次播放就会生效~", 3000)
        except (OSError, AttributeError):
            self.say(f"语录文件在：{QUOTES_FILE}", 4000)

    def _toggle_autostart(self, on: bool) -> None:
        ok = autostart.enable() if on else autostart.disable()
        if ok:
            self.say("好耶，开机后我会自己出现~" if on else "好，开机时不出现啦", 2600)
        else:
            self.say("设置失败了…（仅支持 Windows）", 2800)

    # ---------- 眨眼（仅坐着时）----------
    def _schedule_blink(self) -> None:
        self.blink_timer.start(self._engine.blink_delay_ms())

    def _do_blink(self) -> None:
        can_blink = (
            not self._asleep
            and self._mood is None
            and self.pose == "sit"
            and self.state == "idle"
        )
        if can_blink:
            self._blinking = True
            self.blink_hold.start(BLINK_HOLD_MS)
        self._schedule_blink()

    def _end_blink(self) -> None:
        self._blinking = False

    # ---------- 表情与说话 ----------
    def _squash(self) -> float:
        t = self._squash_t
        if t > 1.0:
            return 0.0
        return self._squash_amp * math.exp(-6.5 * t) * math.cos(13.0 * t)

    def say(self, text: str, ms: int = 2600) -> None:
        # 普通说话会打断提醒连播：清掉排队中的重复句，气泡回到普通样式
        self._reminder_queue.clear()
        self.reminder_repeat.stop()
        self._reminder_style = NORMAL_STYLE
        self.bubble.say(text, ms, NORMAL_STYLE)

    def say_opening(self, text: str, ms: int) -> None:
        """开场白：说完再开始检查提醒，免得关机期间到点的提醒一秒后就把它顶掉。"""
        self.say(text, ms)
        self.reminder_timer.stop()
        QTimer.singleShot(ms, lambda: self.reminder_timer.start(1000))

    def _spawn_hearts(self, n: int = 3) -> None:
        for _ in range(n):
            self._hearts.append(
                {
                    "dx": random.uniform(-self._w * 0.36, self._w * 0.36),
                    "t": random.uniform(-0.15, 0.1),
                    "size": random.randint(11, 18),
                }
            )

    def _react(self) -> None:
        self._squash_amp = 0.30
        self._squash_t = 0.0
        self._set_mood("happy", HAPPY_HOLD)
        self.say(random.choice(LINES_PAT), 2000)
        self._spawn_hearts(3)

    def _on_single_click(self) -> None:
        if self.state == "trans":
            self._finish_transition()
        if self.pose == "lie":
            self._wake_up()
            return
        self._react()
        if self.state == "hold":
            self._enter_idle()  # 撸完恢复自由节律

    def call_out(self) -> None:
        """托盘"叫它一声"：跑到屏幕外了先接回来，再当作摸了一下。"""
        self.show()
        if self.state not in ("drag", "fall") and not self._visible_on_any_screen():
            self._center_on_screen()
        self._on_single_click()

    def _double_click(self) -> None:
        self._squash_amp = 0.34
        self._squash_t = 0.0
        self._set_mood("happy", HAPPY_HOLD)
        self.say(random.choice(LINES_SPECIAL), 2000)
        self._spawn_hearts(5)
        if self.state == "hold":
            self._enter_idle()

    # ---------- 鼠标交互 ----------
    def _align_dx(self, pix: QPixmap) -> float:
        """把一帧贴图的瞳孔中点平移到窗口正中所需的水平位移（当前缩放下的像素）。"""
        return (
            -self._align.get(id(pix), 0.0)
            * pix.deviceIndependentSize().width()
            * self._scale
        )

    def _hit_alpha(self, pos) -> int:
        """点在当前贴图上的不透明度（0 = 完全透明，用于过滤误点空白区）。"""
        pix = self._current_pixmap()
        lw = pix.deviceIndependentSize().width() * self._scale
        lh = pix.deviceIndependentSize().height() * self._scale
        x0 = self._w / 2.0 + self._align_dx(pix) - lw / 2.0
        y0 = self._h - lh
        fx = (pos.x() - x0) / lw
        fy = (pos.y() - y0) / lh
        if fx < 0.0 or fy < 0.0 or fx >= 1.0 or fy >= 1.0:
            return 0
        ix = int(fx * pix.width())
        iy = int(fy * pix.height())
        if ix < 0 or iy < 0 or ix >= pix.width() or iy >= pix.height():
            return 0
        return pix.toImage().pixelColor(ix, iy).alpha()

    def mousePressEvent(self, e: QMouseEvent) -> None:
        if e.button() != Qt.MouseButton.LeftButton:
            return
        if self._hit_alpha(e.position()) < 25:  # 点在透明空白处，不当成摸猫
            e.ignore()
            return
        self._press_global = e.globalPosition().toPoint()
        self._drag_offset = self._press_global - self.pos()
        self._last_global = self._press_global
        self._dragging = False
        self._woke_by_drag = False
        # 拖拽轨迹从按下这一刻开始记（时间戳用单调时钟，只用来算速度）
        self._drag_trail = [
            (time.perf_counter(), float(self._press_global.x()), float(self._press_global.y()))
        ]
        if self.state == "trans":
            self._finish_transition()  # 点一下就直接到终态，避免卡在半路
        if self.state == "idle":
            self.decide_timer.stop()
            self._plan = None
            self.state = "hold"  # 松手时再决定是"单击 rua"还是"开始拖拽"
            self._blinking = False
            self._tilt = 0.0
        e.accept()

    def mouseMoveEvent(self, e: QMouseEvent) -> None:
        if self._press_global is None or not (e.buttons() & Qt.MouseButton.LeftButton):
            return
        g = e.globalPosition().toPoint()
        if not self._dragging and (g - self._press_global).manhattanLength() > 6:
            self._dragging = True
            self.state = "drag"
            self.decide_timer.stop()
            self._plan = None
            self._blinking = False
            self._set_mood(None)  # 被拎起来就收起临时表情
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            if self._asleep:
                self._asleep = False  # 被拎起来就醒了（眼睛睁开）
                self._woke_by_drag = True
        if self._dragging and self._drag_offset is not None:
            new_pos = g - self._drag_offset
            self._x = float(new_pos.x())
            self._y = float(new_pos.y())
            self._tilt = max(-16.0, min(16.0, (g.x() - self._last_global.x()) * 1.2))
            self._last_global = g
            # 记下这一小段拖拽轨迹（只要回看窗口附近的样本，旧样本顺手丢掉）
            now = time.perf_counter()
            self._drag_trail.append((now, float(g.x()), float(g.y())))
            while (
                self._drag_trail
                and now - self._drag_trail[0][0] > THROW_WINDOW_S + 0.05
            ):
                self._drag_trail.pop(0)
            self._apply_pos()
        e.accept()

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:
        if e.button() != Qt.MouseButton.LeftButton:
            return
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        was_dragging = self._dragging
        self._dragging = False
        vx, vy = 0.0, 0.0
        if was_dragging:
            # 松手点如果比最后一个移动样本更靠后，补进轨迹再算速度
            g = e.globalPosition().toPoint()
            if self._drag_trail and (g.x(), g.y()) != (
                round(self._drag_trail[-1][1]),
                round(self._drag_trail[-1][2]),
            ):
                self._drag_trail.append((time.perf_counter(), float(g.x()), float(g.y())))
            vx, vy = self._release_velocity()
        self._press_global = None
        self._drag_offset = None
        self._last_global = None
        self._drag_trail.clear()
        if was_dragging:
            if self._woke_by_drag:
                self._woke_by_drag = False
                self.say("唔…地震了？", 1800)
            self._start_fall(vx, vy)
        elif self.state == "hold":
            self.click_timer.start(210)  # 稍等一下，区分单击和双击
        e.accept()

    def _release_velocity(self) -> tuple[float, float]:
        """根据松手前最后约 0.1 秒的拖拽轨迹估算抛出速度（像素/秒）。

        鼠标事件是离散的，相邻两点的差值抖动很大；取回看窗口内首尾两点的平均
        速度，既平滑又能跟上"甩"的方向。松手前已经停住（最后一个移动样本比
        THROW_STALE_S 还旧）就视为没甩，速度归零；低于 THROW_MIN_SPEED 也算没甩；
        速度大小上限 THROW_MAX_SPEED，防止一下甩出天际。
        """
        trail = self._drag_trail
        if len(trail) < 2:
            return 0.0, 0.0
        now = time.perf_counter()
        t_end, x_end, y_end = trail[-1]
        if now - t_end > THROW_STALE_S:
            return 0.0, 0.0  # 松手前已经停住了：原地放下
        i = len(trail) - 1
        while i > 0 and t_end - trail[i - 1][0] <= THROW_WINDOW_S:
            i -= 1
        t0, x0, y0 = trail[i]
        dt = t_end - t0
        if dt <= 1e-3:
            return 0.0, 0.0
        vx = (x_end - x0) / dt
        vy = (y_end - y0) / dt
        speed = math.hypot(vx, vy)
        if speed < THROW_MIN_SPEED:
            return 0.0, 0.0
        if speed > THROW_MAX_SPEED:
            k = THROW_MAX_SPEED / speed
            vx *= k
            vy *= k
        return vx, vy

    def mouseDoubleClickEvent(self, e: QMouseEvent) -> None:
        if e.button() != Qt.MouseButton.LeftButton:
            return
        self.click_timer.stop()
        if self.state == "trans":
            self._finish_transition()
        if self._asleep or self.pose == "lie":
            self._wake_up()
            return
        self._double_click()
        e.accept()

    def contextMenuEvent(self, e: QContextMenuEvent) -> None:
        if self.state == "trans":
            self._finish_transition()
        menu = QMenu(self)
        menu.addAction("摸摸头", self._on_single_click)
        menu.addAction("换一句语录", self._new_quote)
        menu.addSeparator()
        menu.addAction("添加提醒…", self._add_reminder)
        menu.addAction("管理提醒…", self._manage_reminders)
        menu.addSeparator()
        auto = menu.addAction("开机自启动")
        auto.setCheckable(True)
        auto.setChecked(autostart.is_enabled())
        auto.toggled.connect(self._toggle_autostart)
        menu.addAction("编辑语录…", self._edit_quotes)
        menu.addSeparator()

        size_menu = menu.addMenu("大小")
        group = QActionGroup(size_menu)
        group.setExclusive(True)
        for label, value in SCALE_PRESETS:
            act = size_menu.addAction(f"{label}（{round(value * 100)}%）")
            act.setCheckable(True)
            act.setChecked(abs(self._scale - value) < 0.01)
            group.addAction(act)
            act.triggered.connect(
                lambda checked=False, v=value: self._set_scale(v, announce=True)
            )
        size_menu.addSeparator()
        hint = size_menu.addAction("Ctrl + 滚轮：无级缩放")
        hint.setEnabled(False)

        menu.addSeparator()
        if self.pose == "lie":
            menu.addAction(
                "叫醒它" if self._asleep else "让它坐起来",
                lambda: self._wake_up(),
            )
        else:
            menu.addAction("让它睡觉", self._sleep_now)
        menu.addAction("回到屏幕中央", self._center_on_screen)
        menu.addSeparator()
        menu.addAction("退出", self._quit)
        menu.exec(e.globalPos())

    def _center_on_screen(self) -> None:
        avail = self._screen().availableGeometry()
        self._x = float(avail.center().x() - self._w // 2)
        self._y = self._floor_y()
        self._apply_pos()
        self._save_pos()
        self.say("这里视野好~", 1800)

    def _quit(self) -> None:
        self._save_all()
        QApplication.instance().quit()

    # ---------- 绘制 ----------
    def _current_pixmap(self) -> QPixmap:
        if self.state == "trans" and self._trans is not None:
            frames = self._trans["frames"]
            return frames[min(self._trans["i"], len(frames) - 1)]
        open_pix, closed_pix = self.pix[self.pose]
        if self.pose == "sit":
            if self._mood is not None:
                return self.mood_pix[self._mood]
            if self._blinking:
                return closed_pix
            return open_pix
        # 趴着：睡着显示闭眼帧，清醒显示放松表情帧（open_pix 即 relaxed）
        if self._asleep:
            return closed_pix
        return open_pix

    def _current_blend(self) -> tuple[QPixmap, float] | None:
        """当前帧若正处在补间段内，返回 (上一帧贴图, 混合系数 u∈[0,1))；否则 None。"""
        if self.state != "trans" or self._trans is None:
            return None
        tr = self._trans
        i = min(tr["i"], len(tr["frames"]) - 1)
        blends = tr.get("blends") or ()
        b = blends[i] if i < len(blends) else 0.0
        if b <= 0.0 or tr["t"] >= b:
            return None
        prev = tr["from"] if i == 0 else tr["frames"][i - 1]
        cur = tr["frames"][i]
        if prev is cur:
            return None
        u = tr["t"] / b
        u = u * u * (3.0 - 2.0 * u)  # smoothstep：首尾速度为 0，淡入淡出都不突兀
        return prev, u

    def _draw_sprite(
        self, p: QPainter, pix: QPixmap, sx: float, sy: float, opacity: float = 1.0
    ) -> None:
        """以底部中心为锚点绘制一帧贴图（带挤压/缩放/可选不透明度）。

        横向额外平移 _align_dx：让这一帧的两眼瞳孔中点落在窗口正中的竖线上，
        相邻帧的猫头不会在补间里左右滑移/重影。
        """
        size = pix.deviceIndependentSize()
        pw, ph = size.width(), size.height()
        p.save()
        p.translate(self._w / 2.0 + self._align_dx(pix), float(self._h))
        p.rotate(self._tilt)
        p.scale(self._scale * sx, self._scale * sy)
        if opacity < 0.999:
            p.setOpacity(max(0.0, opacity))
        # 注意：必须用带 source 的三参数版本。某些 PyQt6 版本里两参数的缩放重载会直接闪退
        p.drawPixmap(
            QRectF(-pw / 2.0, -ph, pw, ph),
            pix,
            QRectF(0, 0, pix.width(), pix.height()),
        )
        p.restore()

    def _paint_layer(
        self, buf: QImage, pix: QPixmap, sx: float, sy: float, opacity: float
    ) -> None:
        """把一帧按 opacity 画进透明图层（SourceOver 叠在空白上 = 源×opacity 的预乘结果）。"""
        buf.fill(Qt.GlobalColor.transparent)
        p = QPainter(buf)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self._draw_sprite(p, pix, sx, sy, opacity=opacity)
        p.end()

    def _render_blend(
        self, prev_pix: QPixmap, cur_pix: QPixmap, u: float, sx: float, sy: float
    ) -> QImage:
        """帧间补间：把上一帧（不透明度 1-u）与本帧（u）按"预乘相加"合成成一张图。

        旧做法直接在窗口上先后画两张半透明图（普通 SourceOver 叠加）：两张图
        重叠的身体内部透明度会变成 u + (1-u)² = 1-u+u²，u=0.5 时只剩 0.75——
        每一段补间中间猫都会明显发灰变暗再亮回来，肉眼看就是"一闪一闪"。
        改成预乘相加：结果 = (1-u)·上一帧 + u·本帧（预乘 ARGB），重叠处
        alpha 恰好 = 1，亮度/饱和度全程不变，才是真正的交叉淡入。

        实现注意：Qt 光栅引擎在 setOpacity(<1) 时会忽略 CompositionMode_Plus
        （实测重叠 alpha 仍是 0.75，等于没改）。所以先把两张图各自按 opacity
        画进透明图层 A、B（预乘结果已经带上了 (1-u)/u 的权重），再在 A 上用
        Plus 以 opacity=1 把 B 整张加进去——这条路径 Plus 才真正生效。
        """
        dpr = float(self.devicePixelRatioF() or 1.0)
        bw = max(1, round(self._w * dpr))
        bh = max(1, round(self._h * dpr))
        a = self._blend_buf
        if a is None or a.width() != bw or a.height() != bh:
            fmt = QImage.Format.Format_ARGB32_Premultiplied
            a = QImage(bw, bh, fmt)
            a.setDevicePixelRatio(dpr)
            b = QImage(bw, bh, fmt)
            b.setDevicePixelRatio(dpr)
            self._blend_buf = a
            self._blend_buf2 = b
        b = self._blend_buf2
        self._paint_layer(a, prev_pix, sx, sy, max(0.0, 1.0 - u))
        self._paint_layer(b, cur_pix, sx, sy, max(0.0, u))
        p = QPainter(a)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
        p.drawImage(0, 0, b)  # opacity=1：QPainter 默认不透明，Plus 生效
        p.end()
        return a

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        w, h = self._w, self._h
        pix = self._current_pixmap()
        pw = pix.deviceIndependentSize().width() * self._scale

        # 地面影子：离地越高越小越淡（拖起/下落时有空间感，落地时回到脚底）
        floor = self._floor_y()
        lift = max(0.0, floor - float(round(self._y)))
        ground = max(0.0, 1.0 - lift / 150.0)
        shadow_alpha = int(46 * ground)
        if shadow_alpha > 2:
            shadow_h = max(5.0, 11.0 * self._scale)
            shadow_w = pw * 0.55 * (1.0 - 0.3 * (1.0 - ground))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(40, 26, 12, shadow_alpha))
            p.drawEllipse(QRectF(w / 2.0 - shadow_w / 2.0, h - shadow_h, shadow_w, shadow_h))

        # 小猫本体：以"脚底中心"为锚点做缩放（压扁回弹的支点在脚上）
        squash = self._squash()
        sx = 1.0 + squash * 0.55
        sy = 1.0 - squash
        if self._breath > 0.0:
            # 呼吸起伏：幅度由包络 _breath 控制，相位从 0 起算，入睡瞬间幅度为 0
            sy += BREATH_AMP * self._breath * math.sin(self._breath_t * BREATH_SPEED)
        blend = self._current_blend()
        if blend is None:
            self._draw_sprite(p, pix, sx, sy)
        else:
            prev_pix, u = blend
            # 帧间补间：离屏"预乘相加"合成 (1-u)·上一帧 + u·本帧，中间不发灰不闪烁。
            # 目标矩形显式写成逻辑尺寸 __w×__h、源矩形是缓冲的物理像素，避免 DPR 歧义
            img = self._render_blend(prev_pix, pix, u, sx, sy)
            p.drawImage(
                QRectF(0.0, 0.0, float(w), float(h)),
                img,
                QRectF(0.0, 0.0, float(img.width()), float(img.height())),
            )

        # 爱心
        if self._hearts:
            font = QFont("Microsoft YaHei", 12)
            for heart in self._hearts:
                t = heart["t"]
                if t < 0:
                    continue
                alpha = int(255 * max(0.0, 1.0 - t / 0.9))
                if alpha <= 0:
                    continue
                font.setPointSize(heart["size"])
                p.setFont(font)
                p.setPen(QColor(245, 120, 140, alpha))
                hx = w / 2 + heart["dx"] + math.sin(t * 9 + heart["dx"]) * 6
                hy = h * 0.34 - t * 78
                p.drawText(QRectF(hx, hy, 26, 26), int(Qt.AlignmentFlag.AlignCenter), "♥")

    def closeEvent(self, e) -> None:
        self.bubble.close()
        super().closeEvent(e)
