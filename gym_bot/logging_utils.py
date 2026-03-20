from __future__ import annotations

import sys

from loguru import logger


def setup_logger(verbose: bool = False) -> None:
    level = "DEBUG" if verbose else "INFO"
    logger.remove()
    logger.add(
        sys.stderr,
        level=level,
        format="{time:YYYY-MM-DD HH:mm:ss.SSS} | {level} | {message}",
        backtrace=False,
        diagnose=False,
    )

