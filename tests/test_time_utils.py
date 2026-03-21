from __future__ import annotations

from datetime import datetime

import pytest
from dateutil import tz

from gym_bot import time_utils


def test_now_in_tz_rejects_invalid_timezone() -> None:
    with pytest.raises(ValueError):
        time_utils.now_in_tz("Not/AZone")


def test_sleep_until_trigger_none_returns() -> None:
    time_utils.sleep_until_trigger(None, "Asia/Shanghai")


def test_sleep_until_trigger_rejects_invalid_format() -> None:
    with pytest.raises(ValueError):
        time_utils.sleep_until_trigger("1200", "Asia/Shanghai")


def test_sleep_until_trigger_passed_time_no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 3, 21, 12, 0, 0, tzinfo=tz.gettz("Asia/Shanghai"))
    monkeypatch.setattr(time_utils, "now_in_tz", lambda tz_name: now)
    slept: list[float] = []
    monkeypatch.setattr(time_utils.time, "sleep", lambda seconds: slept.append(seconds))
    time_utils.sleep_until_trigger("11:59:59", "Asia/Shanghai")
    assert slept == []


def test_sleep_until_trigger_future_time_sleeps(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 3, 21, 12, 0, 0, tzinfo=tz.gettz("Asia/Shanghai"))
    monkeypatch.setattr(time_utils, "now_in_tz", lambda tz_name: now)
    slept: list[float] = []
    monkeypatch.setattr(time_utils.time, "sleep", lambda seconds: slept.append(seconds))
    time_utils.sleep_until_trigger("12:00:03", "Asia/Shanghai")
    assert sum(slept) >= 3.0
