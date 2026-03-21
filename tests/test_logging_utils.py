from __future__ import annotations

from gym_bot.logging_utils import setup_logger


def test_setup_logger_runs_for_both_levels() -> None:
    setup_logger(verbose=False)
    setup_logger(verbose=True)
