"""应用入口：组装 QApplication、宠物窗口和托盘图标。"""
from __future__ import annotations

import sys

from PyQt6.QtCore import QLockFile, QTimer
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

from . import quotes
from .paths import ASSETS, LOCK_FILE, QUOTES_FILE
from .ui.pet_window import Pet


def acquire_lock() -> QLockFile | None:
    """单实例锁；已有一只在运行时返回 None。

    两只猫各自在内存里保存一份提醒，后退出的会用旧数据覆盖 reminders.json。
    锁里记着进程号，上次崩溃留下的锁会被自动识别并清掉。
    """
    lock = QLockFile(str(LOCK_FILE))
    lock.setStaleLockTime(0)  # 不按时间判过期：猫可能一开就是好几天
    try:
        LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return lock
    if not lock.tryLock(100) and lock.error() == QLockFile.LockError.LockFailedError:
        return None
    return lock  # 目录不可写等其他原因拿不到锁时照常启动


def main() -> None:
    if not (ASSETS / "cat_sit_open.png").exists():
        print("assets missing: run `python tools/make_assets.py` first")
        sys.exit(1)

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("CreamPet")

    lock = acquire_lock()  # 变量要一直留着，被回收就等于放锁
    if lock is None:
        msg = "奶油已经在桌面上啦，找不到的话可以点托盘图标叫它一声。"
        if "--smoke" in sys.argv:
            print(msg)
        else:
            QMessageBox.information(None, "奶油", msg)
        sys.exit(1)

    pet = Pet()

    # 托盘图标：即使猫跑到屏幕外面也能找回来
    tray = QSystemTrayIcon(QIcon(str(ASSETS / "tray.png")), app)
    tray_menu = QMenu()
    tray_menu.addAction("叫它一声", pet.call_out)
    tray_menu.addAction("换一句语录", pet._new_quote)
    tray_menu.addAction("退出", pet._quit)
    tray.setContextMenu(tray_menu)
    tray.setToolTip("奶油：双击我试试")
    tray.show()

    pet.show()
    pet.raise_()
    # 开场白：每次启动随机播报一条语录（data/quotes.json 可自己编辑）
    quote = quotes.random_quote(QUOTES_FILE)
    pet.say_opening(quote, quotes.quote_ms(quote))
    pet._spawn_hearts(1)

    if "--smoke" in sys.argv:  # 自检：跑一小会儿，截图后自动退出
        def _smoke() -> None:
            pet.grab().save("smoke_pet.png")
            pet.bubble.grab().save("smoke_bubble.png")
            app.quit()

        QTimer.singleShot(1200, _smoke)

    app.aboutToQuit.connect(pet._save_all)
    sys.exit(app.exec())
