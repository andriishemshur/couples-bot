from datetime import datetime
from zoneinfo import ZoneInfo

from bot.services import parse_date

TZ = ZoneInfo("Europe/Prague")
NOW = datetime(2026, 12, 20, 18, 0, tzinfo=TZ)


def test_day_month():
    assert parse_date("27.12 19:00", NOW, TZ) == datetime(2026, 12, 27, 19, 0, tzinfo=TZ)


def test_past_day_month_goes_to_next_year():
    assert parse_date("05.01 10:30", NOW, TZ) == datetime(2027, 1, 5, 10, 30, tzinfo=TZ)


def test_full_date_and_words():
    assert parse_date("03.01.2027 19:00", NOW, TZ).year == 2027
    assert parse_date("завтра 19:00", NOW, TZ) == datetime(2026, 12, 21, 19, 0, tzinfo=TZ)
    assert parse_date("Сегодня 20.15", NOW, TZ) == datetime(2026, 12, 20, 20, 15, tzinfo=TZ)


def test_invalid_or_past():
    assert parse_date("сегодня 10:00", NOW, TZ) is None
    assert parse_date("31.02 10:00", NOW, TZ) is None
    assert parse_date("в пятницу", NOW, TZ) is None
    assert parse_date("01.01.2020 10:00", NOW, TZ) is None


def test_day_words_in_other_languages():
    assert parse_date("tomorrow 19:00", NOW, TZ) == datetime(2026, 12, 21, 19, 0, tzinfo=TZ)
    assert parse_date("Zítra 19:00", NOW, TZ) == datetime(2026, 12, 21, 19, 0, tzinfo=TZ)
    assert parse_date("післязавтра 9:30", NOW, TZ) == datetime(2026, 12, 22, 9, 30, tzinfo=TZ)
    assert parse_date("dnes 21:00", NOW, TZ) == datetime(2026, 12, 20, 21, 0, tzinfo=TZ)
