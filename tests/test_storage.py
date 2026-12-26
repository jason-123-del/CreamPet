"""持久化测试：往返、缺失文件、损坏文件、坏条目跳过。"""
import json
from datetime import datetime, timedelta

import pytest

from cream_pet.core.scheduler import REPEAT_DAILY, REPEAT_INTERVAL
from cream_pet.core.storage import load_reminders, save_reminders

T0 = datetime(2026, 12, 9, 19, 0, 0)


def test_save_load_roundtrip(tmp_path):
    path = tmp_path / "reminders.json"
    s = load_reminders(path)
    a = s.add("喝水", T0 + timedelta(minutes=10))
    s.add("休息", T0 + timedelta(hours=1), repeat=REPEAT_DAILY)
    save_reminders(path, s)

    s2 = load_reminders(path)
    assert len(s2) == 2
    items = s2.items()
    assert [r.text for r in items] == ["喝水", "休息"]
    assert items[1].repeat == REPEAT_DAILY
    assert s2.next_due().id == a.id


def test_atomic_save_leaves_no_tmp(tmp_path):
    path = tmp_path / "reminders.json"
    s = load_reminders(path)
    s.add("水", T0)
    save_reminders(path, s)
    assert path.exists()
    assert not path.with_suffix(".tmp").exists()


def test_missing_file_gives_empty_scheduler(tmp_path):
    s = load_reminders(tmp_path / "nope.json")
    assert len(s) == 0
    assert s.next_due() is None


def test_corrupt_file_is_backed_up(tmp_path):
    path = tmp_path / "reminders.json"
    path.write_text("{ 这不是合法 JSON", encoding="utf-8")
    s = load_reminders(path)
    assert len(s) == 0
    assert not path.exists()
    assert path.with_suffix(".bak").exists()


def test_interval_repeat_roundtrip(tmp_path):
    path = tmp_path / "reminders.json"
    s = load_reminders(path)
    s.add("久坐提醒", T0 + timedelta(minutes=40), REPEAT_INTERVAL, interval_min=40)
    save_reminders(path, s)

    s2 = load_reminders(path)
    rem = s2.items()[0]
    assert rem.repeat == REPEAT_INTERVAL
    assert rem.interval_min == 40
    assert rem.due == T0 + timedelta(minutes=40)


def test_bad_interval_entry_is_skipped(tmp_path):
    path = tmp_path / "reminders.json"
    good = {
        "id": "abcd1234",
        "text": "保留",
        "due": (T0 + timedelta(minutes=10)).isoformat(),
        "repeat": "none",
    }
    bad_interval = {
        "id": "deadbeef",
        "text": "坏间隔",
        "due": (T0 + timedelta(minutes=10)).isoformat(),
        "repeat": "interval",
        "interval_min": 0,  # 非法：必须是 1–600
    }
    payload = {"version": 1, "reminders": [bad_interval, good]}
    path.write_text(json.dumps(payload), encoding="utf-8")
    s = load_reminders(path)
    assert len(s) == 1
    assert s.items()[0].text == "保留"


def test_bad_entries_are_skipped(tmp_path):
    path = tmp_path / "reminders.json"
    good = {
        "id": "abcd1234",
        "text": "保留它",
        "due": (T0 + timedelta(hours=1)).isoformat(),
        "repeat": "none",
    }
    payload = {"version": 1, "reminders": [good, {"text": ""}, {"due": "xxx"}, 42]}
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    s = load_reminders(path)
    assert len(s) == 1
    assert s.items()[0].text == "保留它"


def test_intensity_roundtrip(tmp_path):
    path = tmp_path / "reminders.json"
    s = load_reminders(path)
    s.add(
        "喝水", T0 + timedelta(minutes=10), repeat=REPEAT_INTERVAL,
        interval_min=20, intensity=3,
    )
    save_reminders(path, s)

    s2 = load_reminders(path)
    assert s2.items()[0].intensity == 3
    assert s2.items()[0].interval_min == 20


def test_old_file_without_intensity_defaults_to_normal(tmp_path):
    """旧版 reminders.json 没有 intensity 字段：读进来按普通强度（1）。"""
    path = tmp_path / "reminders.json"
    payload = {
        "version": 1,
        "reminders": [
            {
                "id": "abcd1234",
                "text": "老提醒",
                "due": (T0 + timedelta(minutes=10)).isoformat(),
                "repeat": "none",
            }
        ],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    s = load_reminders(path)
    assert len(s) == 1
    assert s.items()[0].intensity == 1


def test_bad_intensity_entry_is_skipped(tmp_path):
    path = tmp_path / "reminders.json"
    good = {
        "id": "abcd1234",
        "text": "保留",
        "due": (T0 + timedelta(minutes=10)).isoformat(),
        "repeat": "none",
        "intensity": 2,
    }
    bad = {
        "id": "deadbeef",
        "text": "坏强度",
        "due": (T0 + timedelta(minutes=10)).isoformat(),
        "repeat": "none",
        "intensity": 7,  # 非法：只允许 1/2/3
    }
    payload = {"version": 1, "reminders": [bad, good]}
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    s = load_reminders(path)
    assert len(s) == 1
    assert s.items()[0].text == "保留"
    assert s.items()[0].intensity == 2


def _one_reminder_json() -> str:
    item = {"text": "喝水", "due": T0.isoformat()}
    return json.dumps({"version": 1, "reminders": [item]}, ensure_ascii=False)


def test_utf8_bom_file_is_accepted(tmp_path):
    """旧版记事本存的 UTF-8 带 BOM，内容没坏，应正常读入。"""
    path = tmp_path / "reminders.json"
    path.write_text(_one_reminder_json(), encoding="utf-8-sig")
    assert [r.text for r in load_reminders(path).items()] == ["喝水"]


def test_non_utf8_file_is_backed_up(tmp_path):
    path = tmp_path / "reminders.json"
    path.write_bytes(_one_reminder_json().encode("gbk"))
    assert len(load_reminders(path)) == 0
    assert path.with_suffix(".bak").exists()


@pytest.mark.parametrize("value", ["null", "42", '"x"', "{}"])
def test_reminders_field_not_a_list(tmp_path, value):
    path = tmp_path / "reminders.json"
    path.write_text('{"reminders": %s}' % value, encoding="utf-8")
    assert len(load_reminders(path)) == 0


def test_due_with_timezone_becomes_local(tmp_path):
    """手写的带时区时间换算成本地时间，能与普通条目一起排序和触发。"""
    path = tmp_path / "reminders.json"
    items = [
        {"text": "带时区", "due": T0.astimezone().isoformat()},
        {"text": "普通", "due": (T0 + timedelta(hours=1)).isoformat()},
    ]
    path.write_text(json.dumps({"reminders": items}), encoding="utf-8")
    s = load_reminders(path)
    assert [r.text for r in s.items()] == ["带时区", "普通"]
    assert s.items()[0].due == T0
    assert len(s.pop_due(T0 + timedelta(hours=2))) == 2
