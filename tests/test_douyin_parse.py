"""Regression tests for douyin friend-row parsing.

Fixtures mirror real Douyin chat-page DOM shapes, including the Docker report
(#1): rows where the streak days are a bare number ("侯 | 392 | 11:25") with
no "天" suffix and no fire emoji in text - the signal lives in the screen
reader label or a spark class. The old parser returned 0 friends for these.

Run: python3 -m pytest tests -q  (or)  python3 tests/test_douyin_parse.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from keeper.douyin import parse_rows  # noqa: E402


def test_aria_label_with_spark():
    rows = [{"lines": ["侯", "11:25", "[早上好]"], "aria": "侯，火花392天", "title": "", "cls": ""}]
    out = parse_rows(rows)
    assert len(out) == 1
    assert out[0]["name"] == "侯" and out[0]["spark"] == 392


def test_bare_number_with_spark_class():
    # issue #1 diagnostic: "侯 | 392 | 11:25 | [早上好]"
    rows = [{"lines": ["侯", "392", "11:25", "[早上好]"], "aria": "", "title": "",
             "cls": "conversation-item spark-badge"}]
    out = parse_rows(rows)
    assert len(out) == 1
    assert out[0]["name"] == "侯" and out[0]["spark"] == 392


def test_days_text_with_fire_in_row():
    rows = [{"lines": ["小李", "火花 12天", "昨天 20:37"], "aria": "", "title": "", "cls": "chat-item"}]
    out = parse_rows(rows)
    assert len(out) == 1
    assert out[0]["name"] == "小李" and out[0]["spark"] == 12


def test_no_fire_signal_is_excluded():
    rows = [{"lines": ["宝宝巴", "358", "昨天 16:54"], "aria": "", "title": "", "cls": "chat-item"}]
    assert parse_rows(rows) == []


def test_bare_number_without_fire_signal_is_excluded():
    # 392 could be an unread badge; never guess without a fire signal
    rows = [{"lines": ["侯", "392", "11:25"], "aria": "", "title": "", "cls": "chat-item"}]
    assert parse_rows(rows) == []


def test_title_attribute_signal():
    rows = [{"lines": ["阿伟", "5"], "aria": "", "title": "火花5天", "cls": ""}]
    out = parse_rows(rows)
    assert len(out) == 1
    assert out[0]["name"] == "阿伟" and out[0]["spark"] == 5


def test_name_from_aria_when_lines_are_noisy():
    rows = [{"lines": ["分享[视频]", "昨天 20:37"], "aria": "李：火花88天", "title": "", "cls": ""}]
    out = parse_rows(rows)
    assert len(out) == 1
    assert out[0]["name"] == "李" and out[0]["spark"] == 88


def test_time_and_message_lines_never_become_names():
    rows = [{"lines": ["11:25", "[早上好]", "火花 30天"], "aria": "王姐，火花30天", "title": "", "cls": ""}]
    out = parse_rows(rows)
    assert len(out) == 1
    assert out[0]["name"] == "王姐"


def test_duplicates_deduplicated():
    rows = [
        {"lines": ["侯", "392"], "aria": "侯，火花392天", "title": "", "cls": ""},
        {"lines": ["侯", "392"], "aria": "侯，火花392天", "title": "", "cls": ""},
    ]
    assert len(parse_rows(rows)) == 1


def test_rekindling_state_is_recognized():
    # 火花断了、正在重燃：徽章文本是「重燃中 1/3」，不是数字天数
    rows = [{"lines": ["王怿", "重燃中 1/3", "20:26", "[早上好]"], "aria": "", "title": "",
             "cls": "commonStreakstreakContainer commonStreakicon"}]
    out = parse_rows(rows)
    assert len(out) == 1
    assert out[0]["name"] == "王怿"
    assert out[0]["state"] == "rekindling"
    assert out[0]["spark"] == 0


def test_expiring_state_is_recognized():
    # 火花尚未熄灭、进入倒计时：徽章文本是「6 天后消失」
    rows = [{"lines": ["陈雨恒", "6 天后消失", "24分钟前", "[表情]"], "aria": "", "title": "",
             "cls": "commonStreakstreakContainer commonStreakicon"}]
    out = parse_rows(rows)
    assert len(out) == 1
    assert out[0]["name"] == "陈雨恒"
    assert out[0]["state"] == "expiring"


def test_active_state_flagged():
    rows = [{"lines": ["王施遇", "351", "20:24", "分享[视频]"], "aria": "", "title": "",
             "cls": "commonStreakstreakContainer commonStreakicon"}]
    out = parse_rows(rows)
    assert len(out) == 1
    assert out[0]["state"] == "active" and out[0]["spark"] == 351


def test_single_digit_spark_days_with_streak_class():
    # 王导：火花 5 天，裸数字只有 1 位；旧规则 ^\d{2,3}$ 会把整行丢掉
    rows = [{"lines": ["王导", "5", "9分钟前", "2"], "aria": " ", "title": "",
             "cls": "commonStreakstreakContainer commonStreakicon commonStreaknormalText"}]
    out = parse_rows(rows)
    assert len(out) == 1
    assert out[0]["name"] == "王导" and out[0]["spark"] == 5 and out[0]["state"] == "active"


def test_single_digit_without_fire_signal_still_excluded():
    rows = [{"lines": ["王导", "5", "9分钟前", "2"], "aria": "", "title": "", "cls": "chat-item"}]
    assert parse_rows(rows) == []


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print(f"{len(fns)} tests passed")
