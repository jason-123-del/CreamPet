"""项目内各路径统一在这里计算，避免到处写相对路径。"""
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parents[1]          # src/cream_pet -> 仓库根目录
ASSETS = REPO_ROOT / "assets"
DATA_DIR = REPO_ROOT / "data"
REMINDERS_FILE = DATA_DIR / "reminders.json"
QUOTES_FILE = DATA_DIR / "quotes.json"
LOCK_FILE = DATA_DIR / "creampet.lock"      # 单实例锁
