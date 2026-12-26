"""提醒数据的 JSON 持久化。

- 保存：先写临时文件再 os.replace 原子替换，避免写一半断电/崩溃留下坏文件。
- 读取：文件缺失 → 空队列；文件损坏（含编码不是 UTF-8）→ 备份为 .bak 后从空开始；
  单条坏数据跳过，不影响其余提醒。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .scheduler import Reminder, ReminderScheduler

DATA_VERSION = 1


def save_reminders(path: Path, scheduler: ReminderScheduler) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": DATA_VERSION,
        "reminders": [r.to_dict() for r in scheduler.items()],
    }
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(tmp, path)


def load_reminders(path: Path, now=None) -> ReminderScheduler:
    scheduler = ReminderScheduler(now)
    try:
        # utf-8-sig：兼容记事本保存的带 BOM 文件
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return scheduler
    except (ValueError, OSError):  # ValueError 含 JSONDecodeError / UnicodeDecodeError
        try:
            path.replace(path.with_suffix(".bak"))
        except OSError:
            pass
        return scheduler
    items = raw.get("reminders", []) if isinstance(raw, dict) else []
    if not isinstance(items, list):
        items = []
    for item in items:
        try:
            scheduler.restore(Reminder.from_dict(item))
        except (KeyError, TypeError, ValueError):
            continue
    return scheduler
