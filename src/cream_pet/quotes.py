"""语录系统：内置默认语录 + 用户可编辑的 data/quotes.json。

- 首次运行自动生成 data/quotes.json（内容即 DEFAULT_QUOTES）；
- 用户用任意文本编辑器修改该文件，保存后立即生效（每次播放都重新读取）；
- 文件请存为 UTF-8（带不带 BOM 都行）；
- 文件损坏、编码不对或内容为空时回退到默认语录，不影响程序运行。
"""
from __future__ import annotations

import json
import random
from pathlib import Path

DEFAULT_QUOTES = [
    "01 睡前列好明日计划。这可以让第二天早晨起来目标清晰，不浪费时间纠结要干什么。",
    "02 琐事集中处理。可以把日常琐事固定在某些时间段统一进行，不切割整块时间。",
    "03 用“先做五分钟”对付拖延。万事开头难，先告诉自己只做五分钟。一旦开始，"
    "大脑的完成欲就会推着你把事情做下去。",
    "04 合理利用碎片时间。排队、通勤的时间可以用来听播客、记单词。",
    "05 给刷手机设心理摩擦。卸载最耗时的App，或把图标藏进文件夹，开启灰度模式，"
    "设置应用限额，减少下意识打开的机会。",
    "06 减少消耗式社交。在需要专注或休息时，减少无意义的沟通和闲聊，"
    "把精力留给真正重要的关系。",
    "07 尝试使用语音输入。语音转文字的功能，可以为我们节省很多打字时间。"
    "重要内容则记得再校对一遍。",
    "08 做一周时间统计。连续一周，每半小时记录一次自己在干什么，只记不评判。"
    "一周之后，你会发现这其中的“时间漏点”。",
    "09 自动化或外包低价值小事。开启自动缴费、定期配送，能外包的家务可以考虑外包。"
    "花小钱买回的整块时间，你可以用它做更重要的事。",
    "10 在日历上先占下“自己的时间”。运动、阅读、发呆、副业都算，"
    "把这些属于自己的时间登记为“不可预约”，否则一定会被挤掉。",
]


def ensure_file(path: Path) -> None:
    """不存在时生成一份含默认语录的 JSON，方便用户直接编辑。"""
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"quotes": DEFAULT_QUOTES}
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def load_quotes(path: Path) -> list[str]:
    """读取语录列表；任何异常都回退到默认语录。

    支持两种格式：{"quotes": [...]} 或直接的字符串数组。
    空的、非字符串的条目会被过滤。
    """
    try:
        ensure_file(path)
        # utf-8-sig：兼容记事本保存的带 BOM 文件
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):  # ValueError 含 JSONDecodeError / UnicodeDecodeError
        return list(DEFAULT_QUOTES)
    raw = data.get("quotes") if isinstance(data, dict) else data
    if not isinstance(raw, list):
        return list(DEFAULT_QUOTES)
    out = [str(q).strip() for q in raw if isinstance(q, str) and str(q).strip()]
    return out or list(DEFAULT_QUOTES)


def random_quote(path: Path, rng: random.Random | None = None) -> str:
    rng = rng or random
    return rng.choice(load_quotes(path))


def quote_ms(text: str) -> int:
    """按字数估算气泡显示时长（毫秒），长语录多停留一会儿。"""
    return max(3500, min(9000, len(text) * 110))
