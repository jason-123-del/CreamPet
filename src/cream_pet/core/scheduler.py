"""提醒调度器：最小堆（heapq）+ 惰性删除 + 每日重复。

课程知识点
----------
- 优先队列 / 最小堆：heapq 的堆顶永远是最早到期的提醒。
  add() 入堆 O(log n)；每条到期提醒的弹出与重排 O(log n)。
- 惰性删除：堆不支持高效删除任意元素。取消一条提醒时只从字典里
  移除，堆中残留的"幽灵"条目会在下次弹出时发现与当前状态对不上，
  直接跳过。均摊代价 O(log n)，避免整堆重建的 O(n)。
- 堆只保证"堆顶最小"，要展示完整有序列表需要额外 sorted()，O(n log n)。

每条提醒还带一个"强度"等级（1 普通 / 2 加强 / 3 强烈），调度器只负责
校验并持久化这个数字；气泡多大、连说几遍由界面层按 reminder_style 决定。

时间源可通过构造参数注入，方便在测试里模拟"时间流逝"。
"""
from __future__ import annotations

import heapq
import itertools
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable

from .reminder_style import DEFAULT_INTENSITY, INTENSITY_LEVELS, INTENSITY_NAMES

REPEAT_NONE = "none"
REPEAT_DAILY = "daily"
REPEAT_INTERVAL = "interval"      # 每隔 N 分钟提醒一次（如每 40 分钟喝水）
REPEATS = (REPEAT_NONE, REPEAT_DAILY, REPEAT_INTERVAL)
MAX_TEXT_LEN = 60
MIN_INTERVAL_MIN, MAX_INTERVAL_MIN = 1, 600
DEFAULT_INTERVAL_MIN = 40
# 间隔提醒比排定时刻晚超过这个量才算"补响"（休眠 / 关机错过）：
# 平时 1 秒轮询的误差远小于它，不会被误判；补响后从当下重新计时。
CATCH_UP_LATE = timedelta(minutes=1)

_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def parse_due_today(when: str, now: datetime) -> datetime:
    """把 "HH:MM" 解析为下一次出现的该时刻。

    - 今天还没到这个时刻 → 今天；
    - 今天已经过了 → 顺延到明天（保证提醒不会一创建就过期）。
    """
    m = _TIME_RE.match(when.strip())
    if not m:
        raise ValueError(f"时间格式应为 HH:MM（00:00–23:59），收到：{when!r}")
    due = now.replace(
        hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0
    )
    if due <= now:
        due += timedelta(days=1)
    return due


def _clean_text(text: str) -> str:
    text = (text or "").strip()
    if not text:
        raise ValueError("提醒内容不能为空")
    if len(text) > MAX_TEXT_LEN:
        text = text[:MAX_TEXT_LEN]
    return text


@dataclass
class Reminder:
    """一条提醒。due 为下一次触发时间；repeat=interval 时按 interval_min 循环。

    intensity 是提醒强度（1 普通 / 2 加强 / 3 强烈），只影响提醒时的表现：
    气泡大小、停留时长、连说几遍、爱心数量（见 core.reminder_style）。
    """

    id: str
    text: str
    due: datetime
    repeat: str = REPEAT_NONE
    interval_min: int = 0   # 仅 repeat == REPEAT_INTERVAL 时有效
    intensity: int = DEFAULT_INTENSITY

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "text": self.text,
            "due": self.due.isoformat(timespec="seconds"),
            "repeat": self.repeat,
            "interval_min": self.interval_min,
            "intensity": self.intensity,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Reminder":
        if not isinstance(data, dict):
            raise ValueError("提醒条目必须是字典")
        text = _clean_text(str(data.get("text", "")))
        repeat = data.get("repeat", REPEAT_NONE)
        if repeat not in REPEATS:
            raise ValueError(f"未知重复规则: {repeat!r}")
        interval_min = int(data.get("interval_min", 0) or 0)
        _check_interval(repeat, interval_min)
        # 旧版数据没有 intensity 字段（或为 null）→ 按普通强度处理，向后兼容
        raw_intensity = data.get("intensity", DEFAULT_INTENSITY)
        intensity = (
            DEFAULT_INTENSITY if raw_intensity is None else _check_intensity(raw_intensity)
        )
        due = datetime.fromisoformat(str(data["due"]))
        if due.tzinfo is not None:
            # 手写的 "...+08:00" / "...Z"：换算成本地时间，否则无法与其余提醒比较
            due = due.astimezone().replace(tzinfo=None)
        rid = str(data.get("id") or uuid.uuid4().hex[:8])
        return cls(
            id=rid,
            text=text,
            due=due,
            repeat=repeat,
            interval_min=interval_min,
            intensity=intensity,
        )


def _check_intensity(value) -> int:
    """提醒强度必须是 1/2/3 之一（超出范围或不是整数一律报错）。"""
    try:
        level = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"提醒强度应为 {INTENSITY_LEVELS} 之一，收到：{value!r}") from None
    if level not in INTENSITY_LEVELS:
        raise ValueError(f"提醒强度应为 {INTENSITY_LEVELS} 之一，收到：{value!r}")
    return level


def _check_interval(repeat: str, interval_min: int) -> None:
    """repeat 为 interval 时，间隔分钟数必须在 [1, 600] 内。"""
    if repeat == REPEAT_INTERVAL and not (
        MIN_INTERVAL_MIN <= interval_min <= MAX_INTERVAL_MIN
    ):
        raise ValueError(
            f"间隔重复的分钟数应在 {MIN_INTERVAL_MIN}–{MAX_INTERVAL_MIN} 之间，"
            f"收到：{interval_min}"
        )


class ReminderScheduler:
    """最小堆驱动的提醒队列。"""

    def __init__(self, now: Callable[[], datetime] | None = None):
        self._now = now or datetime.now
        # 堆元素：(到期时间戳, 递增序号, 提醒 id)
        # 序号用于同到期时间时保持插入顺序（堆本身不保证稳定）。
        self._heap: list[tuple[float, int, str]] = []
        self._items: dict[str, Reminder] = {}
        self._seq = itertools.count()

    def __len__(self) -> int:
        return len(self._items)

    def _push(self, rem: Reminder) -> None:
        heapq.heappush(self._heap, (rem.due.timestamp(), next(self._seq), rem.id))

    # ---------- 增 / 删 / 查 ----------
    def add(
        self,
        text: str,
        due: datetime,
        repeat: str = REPEAT_NONE,
        interval_min: int = 0,
        intensity: int = DEFAULT_INTENSITY,
    ) -> Reminder:
        if not isinstance(due, datetime):
            raise ValueError("due 必须是 datetime")
        if repeat not in REPEATS:
            raise ValueError(f"未知重复规则: {repeat!r}")
        _check_interval(repeat, interval_min)
        level = _check_intensity(intensity)
        rem = Reminder(
            id=uuid.uuid4().hex[:8],
            text=_clean_text(text),
            due=due.replace(microsecond=0),
            repeat=repeat,
            interval_min=interval_min,
            intensity=level,
        )
        self._items[rem.id] = rem
        self._push(rem)
        return rem

    def restore(self, rem: Reminder) -> None:
        """从磁盘恢复一条既有提醒（id 冲突时换新 id，保证唯一）。"""
        if rem.id in self._items:
            rem.id = uuid.uuid4().hex[:8]
        self._items[rem.id] = rem
        self._push(rem)

    def remove(self, rid: str) -> bool:
        """取消提醒（惰性删除：堆里的旧条目弹出时自动跳过）。"""
        return self._items.pop(rid, None) is not None

    def get(self, rid: str) -> Reminder | None:
        return self._items.get(rid)

    def update_intensity(self, rid: str, intensity: int) -> bool:
        """修改一条提醒的强度；提醒不存在返回 False，强度非法抛 ValueError。"""
        level = _check_intensity(intensity)
        rem = self._items.get(rid)
        if rem is None:
            return False
        rem.intensity = level
        return True

    def items(self) -> list[Reminder]:
        """按到期时间排序的列表（用于界面展示，堆本身无序）。"""
        return sorted(self._items.values(), key=lambda r: (r.due, r.id))

    # ---------- 堆操作 ----------
    def _purge(self) -> None:
        """清理堆顶的幽灵条目（被删除或已被重排的旧记录）。"""
        while self._heap:
            ts, _seq, rid = self._heap[0]
            rem = self._items.get(rid)
            if rem is None or rem.due.timestamp() != ts:
                heapq.heappop(self._heap)
            else:
                break

    def next_due(self) -> Reminder | None:
        self._purge()
        return self._items[self._heap[0][2]] if self._heap else None

    def seconds_until_next(self, now: datetime | None = None) -> float | None:
        nxt = self.next_due()
        if nxt is None:
            return None
        now = now or self._now()
        return max(0.0, (nxt.due - now).total_seconds())

    def pop_due(self, now: datetime | None = None) -> list[Reminder]:
        """弹出所有已到期的提醒，按到期先后返回。"""
        now = now or self._now()
        fired: list[Reminder] = []
        while True:
            self._purge()
            if not self._heap or self._heap[0][0] > now.timestamp():
                break
            _ts, _seq, rid = heapq.heappop(self._heap)
            rem = self._items[rid]
            fired.append(rem)
            if rem.repeat == REPEAT_DAILY:
                # 跳到严格晚于 now 的下一次：错过的天数一并跳过。
                # 不能直接按日期差 +1：昨晚 22:00 的提醒今早 8:00 才补响时，
                # 今天 22:00 还没到，下一次应是今晚而不是明晚。
                rem.due += timedelta(days=(now.date() - rem.due.date()).days)
                if rem.due <= now:
                    rem.due += timedelta(days=1)
                self._push(rem)
            elif rem.repeat == REPEAT_INTERVAL:
                # 按固定间隔重排：准点触发的保持在整间隔格点上（due += N）。
                # 若是补响（电脑休眠/关机错过了原定时刻，晚于 CATCH_UP_LATE），
                # 只补发这一次，并从补响这一刻重新计时——不重新计时的话，
                # 下一次可能落在整间隔点上，刚补响一两分钟就又响。
                step = timedelta(minutes=rem.interval_min)
                if now - rem.due > CATCH_UP_LATE:
                    rem.due = now + step
                else:
                    rem.due += step
                self._push(rem)
            else:
                del self._items[rid]
        return fired
