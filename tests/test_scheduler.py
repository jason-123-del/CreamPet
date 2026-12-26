"""提醒调度器测试：堆排序、惰性删除、每日/间隔顺延、解析与校验。"""
from datetime import datetime, timedelta

import pytest

from cream_pet.core.scheduler import (
    REPEAT_DAILY,
    REPEAT_INTERVAL,
    REPEAT_NONE,
    ReminderScheduler,
    parse_due_today,
)

T0 = datetime(2026, 12, 9, 19, 0, 0)


def make_scheduler() -> ReminderScheduler:
    return ReminderScheduler(now=lambda: T0)


def test_add_and_next_due():
    s = make_scheduler()
    rem = s.add("喝水", T0 + timedelta(hours=1))
    assert len(s) == 1
    assert s.next_due() is rem
    assert s.seconds_until_next() == pytest.approx(3600.0)


def test_pop_due_only_fires_mature():
    s = make_scheduler()
    early = s.add("早的", T0 + timedelta(minutes=1))
    late = s.add("晚的", T0 + timedelta(hours=2))
    fired = s.pop_due(T0 + timedelta(minutes=5))
    assert [r.id for r in fired] == [early.id]
    assert s.get(early.id) is None  # 一次性提醒触发后移除
    assert s.get(late.id) is late
    assert len(s) == 1


def test_pop_ties_keep_insertion_order():
    s = make_scheduler()
    first = s.add("先", T0 + timedelta(minutes=1))
    second = s.add("后", T0 + timedelta(minutes=1))
    fired = s.pop_due(T0 + timedelta(minutes=2))
    assert [r.id for r in fired] == [first.id, second.id]


def test_lazy_deletion_skips_removed():
    s = make_scheduler()
    ghost = s.add("会被删掉", T0 + timedelta(minutes=1))
    keeper = s.add("保留", T0 + timedelta(minutes=3))
    assert s.remove(ghost.id)
    assert s.next_due() is keeper  # 堆顶是幽灵，应被跳过
    fired = s.pop_due(T0 + timedelta(minutes=5))
    assert [r.id for r in fired] == [keeper.id]


def test_remove_missing_returns_false():
    s = make_scheduler()
    assert not s.remove("nope")


def test_daily_repeat_reschedules_tomorrow():
    s = make_scheduler()
    rem = s.add("喝水", T0 + timedelta(minutes=1), repeat=REPEAT_DAILY)
    fired = s.pop_due(T0 + timedelta(minutes=2))
    assert [r.id for r in fired] == [rem.id]
    assert rem.due == T0 + timedelta(days=1, minutes=1)
    assert s.get(rem.id) is rem  # 每日提醒不会消失
    assert s.pop_due(T0 + timedelta(hours=3)) == []


def test_daily_skips_missed_days():
    s = make_scheduler()
    rem = s.add("喝水", T0 - timedelta(days=3), repeat=REPEAT_DAILY)
    fired = s.pop_due(T0)
    assert [r.id for r in fired] == [rem.id]
    assert rem.due == T0 + timedelta(days=1)  # 跳到严格晚于 now 的下一次


def test_daily_missed_overnight_still_fires_today():
    """昨晚 22:00 关着机，今早 8:00 补响一次后，今晚 22:00 仍要响。"""
    s = make_scheduler()
    rem = s.add("吃药", datetime(2026, 12, 9, 22, 0), repeat=REPEAT_DAILY)
    assert s.pop_due(datetime(2026, 12, 10, 8, 0)) == [rem]
    assert rem.due == datetime(2026, 12, 10, 22, 0)


def test_daily_next_due_is_first_one_after_now():
    """各种迟到时长下，下一次都等于"逐日 +1 直到晚于 now"。"""
    due = datetime(2026, 12, 1, 22, 30)
    for hours in range(0, 97):
        now = due + timedelta(hours=hours)
        s = make_scheduler()
        rem = s.add("x", due, repeat=REPEAT_DAILY)
        s.pop_due(now)
        expected = due
        while expected <= now:
            expected += timedelta(days=1)
        assert rem.due == expected, hours


def test_past_once_fires_immediately():
    s = make_scheduler()
    rem = s.add("迟到的", T0 - timedelta(hours=1))
    fired = s.pop_due(T0)
    assert [r.id for r in fired] == [rem.id]
    assert s.get(rem.id) is None


def test_interval_fires_and_reschedules():
    s = make_scheduler()
    rem = s.add("喝水", T0 + timedelta(minutes=40), REPEAT_INTERVAL, interval_min=40)
    assert s.pop_due(T0 + timedelta(minutes=39)) == []
    fired = s.pop_due(T0 + timedelta(minutes=40))
    assert [r.id for r in fired] == [rem.id]
    assert rem.due == T0 + timedelta(minutes=80)  # 下一轮：40 分钟后
    assert s.get(rem.id) is rem
    assert s.pop_due(T0 + timedelta(minutes=41)) == []


def test_interval_catch_up_only_once():
    s = make_scheduler()
    rem = s.add("喝水", T0 + timedelta(minutes=40), REPEAT_INTERVAL, interval_min=40)
    # 电脑休眠 3 小时回来：只补响一次，并从补响这一刻重新计时（40 分钟后）
    fired = s.pop_due(T0 + timedelta(hours=3))
    assert [r.id for r in fired] == [rem.id]
    assert rem.due == T0 + timedelta(hours=3, minutes=40)
    assert s.pop_due(T0 + timedelta(hours=3)) == []  # 不会连环轰炸


def test_interval_catch_up_does_not_ring_again_soon():
    """评阅反馈的场景：40 分钟提醒休眠 199 分钟醒来，补响后不应 1 分钟后又响。"""
    s = make_scheduler()
    rem = s.add("喝水", T0 + timedelta(minutes=40), REPEAT_INTERVAL, interval_min=40)
    wake = T0 + timedelta(minutes=40 + 199)
    assert s.pop_due(wake) == [rem]
    assert rem.due == wake + timedelta(minutes=40)            # 从补响时刻起算
    assert s.pop_due(wake + timedelta(minutes=1)) == []       # 1 分钟后不响
    assert s.pop_due(wake + timedelta(minutes=40)) == [rem]   # 40 分钟后才再响


def test_interval_on_time_stays_on_grid():
    """准点触发（轮询误差内）仍保持在整间隔格点上，不累积漂移。"""
    s = make_scheduler()
    rem = s.add("喝水", T0 + timedelta(minutes=40), REPEAT_INTERVAL, interval_min=40)
    fired = s.pop_due(T0 + timedelta(minutes=40, seconds=1))  # 晚了 1 秒：算准点
    assert [r.id for r in fired] == [rem.id]
    assert rem.due == T0 + timedelta(minutes=80)


def test_interval_validation():
    s = make_scheduler()
    for bad in (0, -5, 601):
        with pytest.raises(ValueError):
            s.add("x", T0, REPEAT_INTERVAL, interval_min=bad)
    rem = s.add("ok", T0, REPEAT_INTERVAL, interval_min=40)
    assert rem.interval_min == 40


def test_interval_value_ignored_for_other_repeats():
    s = make_scheduler()
    rem = s.add("x", T0 + timedelta(minutes=1), REPEAT_NONE, interval_min=40)
    assert rem.repeat == REPEAT_NONE
    fired = s.pop_due(T0 + timedelta(minutes=2))
    assert [r.id for r in fired] == [rem.id]
    assert s.get(rem.id) is None  # 一次性提醒行为不受影响


def test_items_sorted_by_due():
    s = make_scheduler()
    late = s.add("晚", T0 + timedelta(hours=2))
    early = s.add("早", T0 + timedelta(hours=1))
    assert [r.id for r in s.items()] == [early.id, late.id]


def test_validation():
    s = make_scheduler()
    with pytest.raises(ValueError):
        s.add("   ", T0)
    with pytest.raises(ValueError):
        s.add("x", T0, repeat="hourly")
    with pytest.raises(ValueError):
        s.add("x", "不是时间")
    long_rem = s.add("长" * 100, T0)
    assert len(long_rem.text) == 60


def test_parse_due_today():
    now = T0  # 19:00
    assert parse_due_today("20:30", now) == now.replace(hour=20, minute=30)
    # 今天已过的时刻 → 顺延到明天
    tomorrow_18 = (now + timedelta(days=1)).replace(hour=18, minute=0)
    assert parse_due_today("18:00", now) == tomorrow_18
    assert parse_due_today("7:05", now).hour == 7
    for bad in ["24:00", "12:60", "abc", ""]:
        with pytest.raises(ValueError):
            parse_due_today(bad, now)


def test_intensity_default_and_validation():
    s = make_scheduler()
    rem = s.add("喝水", T0 + timedelta(minutes=1))
    assert rem.intensity == 1  # 缺省为普通强度
    strong = s.add(
        "起身", T0 + timedelta(minutes=2), REPEAT_INTERVAL, interval_min=30, intensity=3
    )
    assert strong.intensity == 3
    for bad in (0, 4, -1, "强", None):
        with pytest.raises(ValueError):
            s.add("x", T0, intensity=bad)


def test_update_intensity():
    s = make_scheduler()
    rem = s.add("喝水", T0 + timedelta(minutes=1))
    assert s.update_intensity(rem.id, 2)
    assert rem.intensity == 2
    assert not s.update_intensity("nope", 2)  # 提醒不存在
    with pytest.raises(ValueError):
        s.update_intensity(rem.id, 5)
    assert rem.intensity == 2  # 非法值不改动原数据


def test_repeat_firing_keeps_intensity():
    s = make_scheduler()
    rem = s.add(
        "喝水", T0 + timedelta(minutes=40), REPEAT_INTERVAL, interval_min=40, intensity=3
    )
    fired = s.pop_due(T0 + timedelta(minutes=40))
    assert [r.id for r in fired] == [rem.id]
    assert fired[0].intensity == 3
    assert rem.intensity == 3  # 重排到下一轮后强度仍在


def test_intensity_serialization_roundtrip():
    from cream_pet.core.scheduler import Reminder

    rem = Reminder.from_dict({"text": "喝水", "due": T0.isoformat(), "intensity": 2})
    assert rem.intensity == 2
    assert rem.to_dict()["intensity"] == 2
    # 旧版数据没有 intensity 字段 → 按默认普通强度处理（向后兼容）
    old = Reminder.from_dict({"text": "喝水", "due": T0.isoformat()})
    assert old.intensity == 1
    with pytest.raises(ValueError):
        Reminder.from_dict({"text": "喝水", "due": T0.isoformat(), "intensity": 9})
