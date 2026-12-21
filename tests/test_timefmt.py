from __future__ import annotations

from datetime import datetime, timedelta

from query_desk.ui.timefmt import humanize_relative


def test_none():
    assert humanize_relative(None) == ""


def test_just_now():
    dt = datetime.now() - timedelta(seconds=10)
    assert humanize_relative(dt) == "just now"


def test_future_clamps():
    dt = datetime.now() + timedelta(hours=1)
    assert humanize_relative(dt) == "just now"


def test_minutes():
    dt = datetime.now() - timedelta(minutes=5)
    assert humanize_relative(dt) == "5m"


def test_minutes_plural():
    dt = datetime.now() - timedelta(minutes=23)
    assert humanize_relative(dt) == "23m"


def test_hours():
    dt = datetime.now() - timedelta(hours=3)
    assert humanize_relative(dt) == "3h"


def test_hours_edge():
    dt = datetime.now() - timedelta(minutes=59)
    assert "m" in humanize_relative(dt)
    dt2 = datetime.now() - timedelta(hours=1, minutes=1)
    assert "h" in humanize_relative(dt2)


def test_days():
    dt = datetime.now() - timedelta(days=5)
    assert humanize_relative(dt) == "5d"


def test_day_edge():
    dt = datetime.now() - timedelta(hours=23)
    assert "h" in humanize_relative(dt)
    dt2 = datetime.now() - timedelta(days=1, hours=1)
    assert humanize_relative(dt2) == "1d"


def test_this_year_date():
    dt = datetime.now() - timedelta(days=10)
    result = humanize_relative(dt)
    assert "d" not in result
    assert result == dt.strftime("%b %-d")


def test_last_year_date():
    jan_first = datetime(datetime.now().year - 1, 1, 1)
    result = humanize_relative(jan_first)
    assert "'" in result
    assert str(jan_first.year % 100) in result


def test_explicit_now():
    now = datetime(2026, 7, 24, 12, 0, 0)
    dt = now - timedelta(minutes=15)
    assert humanize_relative(dt, now=now) == "15m"
