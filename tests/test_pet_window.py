"""界面回归测试：用 Qt 的 offscreen 平台，不需要显示器，也不读写真实的提醒和设置。"""
import json
import os
from datetime import datetime, timedelta

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from cream_pet import app as app_module  # noqa: E402
from cream_pet.core.motion import EDGE_TOLERANCE  # noqa: E402
from cream_pet.ui import pet_window  # noqa: E402


class FakeSettings:
    """代替 QSettings：不碰注册表 / 用户配置。"""

    def __init__(self, *_args):
        pass

    def value(self, _key, default=None):
        return default

    def setValue(self, _key, _value):
        pass


@pytest.fixture(scope="module")
def qapp():
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def make_pet(qapp, tmp_path, monkeypatch):
    path = tmp_path / "reminders.json"
    monkeypatch.setattr(pet_window, "REMINDERS_FILE", path)
    monkeypatch.setattr(pet_window, "QSettings", FakeSettings)
    pets = []

    def make(*texts):
        """建一只猫，带若干条已经过期的一次性提醒。"""
        due = (datetime.now() - timedelta(minutes=5)).isoformat(timespec="seconds")
        items = [{"text": t, "due": due} for t in texts]
        path.write_text(json.dumps({"reminders": items}), encoding="utf-8")
        pet = pet_window.Pet()
        pet.said = []
        pet.bubble.say = lambda text, ms=0, style=None: pet.said.append(text)
        pets.append(pet)
        return pet

    yield make
    for pet in pets:
        for timer in (pet.tick_timer, pet.reminder_timer, pet.decide_timer,
                      pet.blink_timer, pet.reminder_repeat):
            timer.stop()
        pet.deleteLater()


def test_all_simultaneous_reminders_are_spoken(make_pet):
    pet = make_pet("交作业", "打电话", "取快递")
    pet._check_reminders()
    assert all(t in pet.said[-1] for t in ("交作业", "打电话", "取快递"))


def test_save_failure_does_not_escape(make_pet, monkeypatch):
    def fail(*_args):
        raise PermissionError("文件被占用")

    pet = make_pet("喝水")
    monkeypatch.setattr(pet_window, "save_reminders", fail)
    pet._check_reminders()  # 不抛异常，提醒照常说出来
    assert "喝水" in pet.said[-1]


def test_opening_line_holds_reminders_back(make_pet):
    pet = make_pet("喝水")
    pet.say_opening("开场语录", 5000)
    assert not pet.reminder_timer.isActive()


def test_put_down_past_edge_is_pulled_back(make_pet):
    pet = make_pet()
    avail = pet._screen().availableGeometry()
    pet._x, pet._y = float(avail.right() - 40), pet._floor_y()
    pet._apply_pos()
    pet._start_fall(0.0, 0.0)
    assert pet._x == avail.right() - pet._w + EDGE_TOLERANCE


def test_call_out_brings_offscreen_pet_back(make_pet):
    pet = make_pet()
    pet._x = -3000.0
    pet._apply_pos()
    pet.call_out()
    assert pet._visible_on_any_screen()


def test_second_instance_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "LOCK_FILE", tmp_path / "data" / "creampet.lock")
    first = app_module.acquire_lock()
    assert first is not None
    assert app_module.acquire_lock() is None
    first.unlock()
    assert app_module.acquire_lock() is not None
