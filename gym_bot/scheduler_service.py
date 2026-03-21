from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import shlex
import subprocess


MARKER_LINE = "# SJTU_GYM_BOT_DAILY"


class SchedulerServiceError(RuntimeError):
    pass


@dataclass
class SchedulerStatus:
    enabled: bool
    daily_time: str
    marker: str
    scheduled_command: str
    expected_cron_line: str
    installed: bool
    installed_line: str | None
    matches_expected: bool
    managed_entry_count: int
    error: str | None = None
    changed: bool = False

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def parse_daily_time(value: str) -> tuple[int, int]:
    text = value.strip()
    parts = text.split(":")
    if len(parts) != 2:
        raise SchedulerServiceError("daily_time must be HH:MM")
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except ValueError as exc:
        raise SchedulerServiceError("daily_time must be HH:MM") from exc
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise SchedulerServiceError("daily_time out of range")
    return hour, minute


def normalize_daily_time(value: str) -> str:
    hour, minute = parse_daily_time(value)
    return f"{hour:02d}:{minute:02d}"


def build_scheduled_command(config_path: Path) -> str:
    repo_dir = config_path.parent
    inner = (
        f"cd {shlex.quote(str(repo_dir))} && "
        "/opt/anaconda3/bin/conda run --live-stream -n sjtu-gym-bot "
        f"python -m gym_bot scheduled-run --config {shlex.quote(str(config_path))}"
    )
    return f"/bin/bash -lc {shlex.quote(inner)}"


def build_expected_cron_line(config_path: Path, daily_time: str) -> str:
    hour, minute = parse_daily_time(daily_time)
    log_path = config_path.parent / "cron.log"
    cmd = build_scheduled_command(config_path)
    return f"{minute} {hour} * * * {cmd} >> {shlex.quote(str(log_path))} 2>&1"


def _read_crontab_lines() -> list[str]:
    result = subprocess.run(
        ["crontab", "-l"],
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode == 0:
        return result.stdout.splitlines()

    stderr = (result.stderr or "").strip().lower()
    if "no crontab for" in stderr:
        return []
    raise SchedulerServiceError(result.stderr.strip() or "failed to read crontab")


def _write_crontab_lines(lines: list[str]) -> None:
    text = "\n".join(lines).rstrip("\n")
    if text:
        text += "\n"
    result = subprocess.run(
        ["crontab", "-"],
        input=text,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise SchedulerServiceError(result.stderr.strip() or "failed to write crontab")


def _managed_entry_count(lines: list[str]) -> int:
    return sum(1 for line in lines if line.strip() == MARKER_LINE)


def _find_installed_line(lines: list[str]) -> str | None:
    for idx, line in enumerate(lines):
        if line.strip() != MARKER_LINE:
            continue
        if idx + 1 >= len(lines):
            return ""
        return lines[idx + 1].strip()
    return None


def _strip_managed_entries(lines: list[str]) -> list[str]:
    cleaned: list[str] = []
    skip_next = False
    for line in lines:
        if skip_next:
            skip_next = False
            continue
        if line.strip() == MARKER_LINE:
            skip_next = True
            continue
        cleaned.append(line)
    return cleaned


def get_scheduler_status(config_path: Path, enabled: bool, daily_time: str) -> SchedulerStatus:
    normalized = normalize_daily_time(daily_time)
    expected = build_expected_cron_line(config_path, normalized)
    command = build_scheduled_command(config_path)
    try:
        lines = _read_crontab_lines()
        installed_line = _find_installed_line(lines)
        installed = installed_line is not None
        matches_expected = installed_line == expected if installed else False
        return SchedulerStatus(
            enabled=enabled,
            daily_time=normalized,
            marker=MARKER_LINE,
            scheduled_command=command,
            expected_cron_line=expected,
            installed=installed,
            installed_line=installed_line,
            matches_expected=matches_expected,
            managed_entry_count=_managed_entry_count(lines),
        )
    except SchedulerServiceError as exc:
        return SchedulerStatus(
            enabled=enabled,
            daily_time=normalized,
            marker=MARKER_LINE,
            scheduled_command=command,
            expected_cron_line=expected,
            installed=False,
            installed_line=None,
            matches_expected=False,
            managed_entry_count=0,
            error=str(exc),
        )


def apply_scheduler(config_path: Path, enabled: bool, daily_time: str) -> SchedulerStatus:
    normalized = normalize_daily_time(daily_time)
    expected = build_expected_cron_line(config_path, normalized)
    lines = _read_crontab_lines()
    cleaned = _strip_managed_entries(lines)
    if enabled:
        if cleaned and cleaned[-1].strip():
            cleaned.append("")
        cleaned.append(MARKER_LINE)
        cleaned.append(expected)

    changed = cleaned != lines
    if changed:
        _write_crontab_lines(cleaned)
    status = get_scheduler_status(config_path, enabled=enabled, daily_time=normalized)
    status.changed = changed
    return status


def remove_scheduler(config_path: Path, daily_time: str) -> SchedulerStatus:
    normalized = normalize_daily_time(daily_time)
    lines = _read_crontab_lines()
    cleaned = _strip_managed_entries(lines)
    changed = cleaned != lines
    if changed:
        _write_crontab_lines(cleaned)
    status = get_scheduler_status(config_path, enabled=False, daily_time=normalized)
    status.changed = changed
    return status
