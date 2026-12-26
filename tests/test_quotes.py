"""语录系统测试：默认文件生成、用户编辑、损坏兜底、随机可复现。"""
import json
import random

from cream_pet import quotes


def test_ensure_and_default_content(tmp_path):
    path = tmp_path / "quotes.json"
    qs = quotes.load_quotes(path)
    assert path.exists()
    assert qs == quotes.DEFAULT_QUOTES
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["quotes"] == quotes.DEFAULT_QUOTES


def test_user_edited_quotes_loaded(tmp_path):
    path = tmp_path / "quotes.json"
    path.write_text(
        json.dumps({"quotes": ["你好", "  ", 42, "加油"]}, ensure_ascii=False),
        encoding="utf-8",
    )
    assert quotes.load_quotes(path) == ["你好", "加油"]


def test_plain_array_format_supported(tmp_path):
    path = tmp_path / "quotes.json"
    path.write_text('["甲", "乙"]', encoding="utf-8")
    assert quotes.load_quotes(path) == ["甲", "乙"]


def test_empty_list_falls_back_to_defaults(tmp_path):
    path = tmp_path / "quotes.json"
    path.write_text('{"quotes": []}', encoding="utf-8")
    assert quotes.load_quotes(path) == quotes.DEFAULT_QUOTES


def test_corrupt_file_falls_back(tmp_path):
    path = tmp_path / "quotes.json"
    path.write_text("{not json", encoding="utf-8")
    assert quotes.load_quotes(path) == quotes.DEFAULT_QUOTES


def test_random_quote_reproducible_with_seed(tmp_path):
    path = tmp_path / "quotes.json"
    a = quotes.random_quote(path, random.Random(7))
    b = quotes.random_quote(path, random.Random(7))
    assert a == b
    assert a in quotes.DEFAULT_QUOTES


def test_quote_ms_scales_with_length():
    assert quotes.quote_ms("喵") == 3500          # 下限
    assert quotes.quote_ms("很长的语录" * 40) == 9000  # 上限


def test_utf8_bom_file_is_accepted(tmp_path):
    path = tmp_path / "quotes.json"
    path.write_text('{"quotes": ["你好"]}', encoding="utf-8-sig")
    assert quotes.load_quotes(path) == ["你好"]


def test_non_utf8_file_falls_back(tmp_path):
    """记事本选 ANSI 保存（GBK）时回退默认语录，不能让程序启动不了。"""
    path = tmp_path / "quotes.json"
    path.write_bytes('{"quotes": ["你好"]}'.encode("gbk"))
    assert quotes.load_quotes(path) == quotes.DEFAULT_QUOTES
