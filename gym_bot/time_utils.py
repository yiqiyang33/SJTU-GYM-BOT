from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from dateutil import tz
from loguru import logger


def now_in_tz(tz_name: str) -> datetime:
    tzinfo = tz.gettz(tz_name)
    if tzinfo is None:
        raise ValueError(f"Invalid timezone: {tz_name}")
    return datetime.now(tzinfo)


def sleep_until_trigger(trigger_time: str | None, tz_name: str) -> None:
    if not trigger_time:
        return

    pieces = trigger_time.split(":")
    if len(pieces) not in (2, 3):
        raise ValueError("strategy.trigger_time must be HH:MM or HH:MM:SS")

    hour = int(pieces[0])
    minute = int(pieces[1])
    second = int(pieces[2]) if len(pieces) == 3 else 0

    if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
        raise ValueError("strategy.trigger_time out of range")

    current = now_in_tz(tz_name)
    target = current.replace(hour=hour, minute=minute, second=second, microsecond=0)

    if target <= current:
        logger.info(
            "trigger_time already passed today, starting immediately",
            extra={"now": current.isoformat(), "trigger_time": trigger_time},
        )
        return

    wait_seconds = (target - current).total_seconds()
    logger.info(f"waiting for trigger_time={trigger_time}, remaining={wait_seconds:.1f}s")
    while wait_seconds > 0:
        sleep_step = 5 if wait_seconds > 10 else min(wait_seconds, 1)
        time.sleep(sleep_step)
        wait_seconds -= sleep_step

