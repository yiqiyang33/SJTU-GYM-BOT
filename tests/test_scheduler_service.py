from __future__ import annotations

from pathlib import Path

import pytest

from gym_bot import scheduler_service as svc


def test_parse_daily_time() -> None:
    assert svc.parse_daily_time("11:55") == (11, 55)
    assert svc.normalize_daily_time("7:3") == "07:03"
    with pytest.raises(svc.SchedulerServiceError):
        svc.parse_daily_time("bad")


def test_build_expected_cron_line_contains_direct_conda(tmp_path: Path) -> None:
    config_path = (tmp_path / "config.yaml").resolve()
    line = svc.build_expected_cron_line(config_path, "11:55")
    assert line.startswith("55 11 * * * /bin/bash -lc ")
    assert "python -m gym_bot scheduled-run --config" in line
    assert "/opt/anaconda3/bin/conda run --live-stream -n sjtu-gym-bot" in line
    assert str(tmp_path / "cron.log") in line


def test_apply_scheduler_is_idempotent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_path = (tmp_path / "config.yaml").resolve()
    state = {"lines": ["SHELL=/bin/bash"]}

    def fake_read() -> list[str]:
        return list(state["lines"])

    def fake_write(lines: list[str]) -> None:
        state["lines"] = list(lines)

    monkeypatch.setattr(svc, "_read_crontab_lines", fake_read)
    monkeypatch.setattr(svc, "_write_crontab_lines", fake_write)

    first = svc.apply_scheduler(config_path, enabled=True, daily_time="11:55")
    assert first.changed is True
    assert first.installed is True
    assert svc.MARKER_LINE in state["lines"]

    second = svc.apply_scheduler(config_path, enabled=True, daily_time="11:55")
    assert second.changed is False
    assert second.installed is True


def test_remove_scheduler_keeps_other_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_path = (tmp_path / "config.yaml").resolve()
    expected = svc.build_expected_cron_line(config_path, "11:55")
    state = {
        "lines": [
            "SHELL=/bin/bash",
            "1 2 * * * echo keep_me",
            svc.MARKER_LINE,
            expected,
        ]
    }

    def fake_read() -> list[str]:
        return list(state["lines"])

    def fake_write(lines: list[str]) -> None:
        state["lines"] = list(lines)

    monkeypatch.setattr(svc, "_read_crontab_lines", fake_read)
    monkeypatch.setattr(svc, "_write_crontab_lines", fake_write)

    status = svc.remove_scheduler(config_path, daily_time="11:55")
    assert status.changed is True
    assert status.installed is False
    assert "1 2 * * * echo keep_me" in state["lines"]
    assert svc.MARKER_LINE not in state["lines"]


def test_scheduler_status_returns_error_payload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_path = (tmp_path / "config.yaml").resolve()

    def fake_read() -> list[str]:
        raise svc.SchedulerServiceError("boom")

    monkeypatch.setattr(svc, "_read_crontab_lines", fake_read)
    status = svc.get_scheduler_status(config_path, enabled=True, daily_time="11:55")
    assert status.error == "boom"
    assert status.installed is False
