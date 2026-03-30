from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from gym_bot.config import (
    AppConfig,
    RuntimeSchedulerConfig,
    StrategyConfig,
    build_runtime_config_for_user,
    effective_users,
    load_config,
)


def test_runtime_scheduler_normalizes_time() -> None:
    cfg = RuntimeSchedulerConfig(enabled=True, daily_time="7:5")
    assert cfg.daily_time == "07:05"


def test_runtime_scheduler_rejects_invalid_time() -> None:
    with pytest.raises(ValidationError):
        RuntimeSchedulerConfig(enabled=True, daily_time="24:00")


def test_strategy_until_success_timeout_defaults_to_120() -> None:
    cfg = StrategyConfig()
    assert cfg.until_success_timeout_minutes == 120


def test_strategy_until_success_timeout_rejects_invalid_values() -> None:
    with pytest.raises(ValidationError):
        StrategyConfig(until_success_timeout_minutes=0)


def test_load_config_backfills_top_level_from_first_user(sample_config_file: Path) -> None:
    cfg = load_config(sample_config_file)
    assert cfg.auth.username == "alice"
    assert cfg.target.venue_name == "学生中心"
    assert cfg.strategy.trigger_time == "12:00:00"
    assert cfg.strategy.until_success_timeout_minutes == 120
    assert cfg.runtime.scheduler.daily_time == "11:55"


def test_effective_users_legacy_top_level(tmp_path: Path) -> None:
    legacy = {
        "auth": {"username": "legacy", "password": "pw"},
        "target": {"slot_priority": ["19:00-20:00"]},
        "strategy": {"trigger_time": "12:00:00"},
        "runtime": {"scheduler": {"enabled": True, "daily_time": "11:55"}},
        "notify": {"email": {"to_addrs": ["legacy@example.com"]}},
    }
    path = tmp_path / "legacy.yaml"
    path.write_text(yaml.safe_dump(legacy, sort_keys=False, allow_unicode=True), encoding="utf-8")
    cfg = load_config(path)
    users = effective_users(cfg)
    assert len(users) == 1
    assert users[0].id == "default"
    assert users[0].auth.username == "legacy"


def test_build_runtime_config_for_user_keeps_user_specific_fields(sample_config_file: Path) -> None:
    cfg = load_config(sample_config_file)
    user = effective_users(cfg)[0]
    runtime_cfg: AppConfig = build_runtime_config_for_user(cfg, user)
    assert runtime_cfg.auth.username == user.auth.username
    assert runtime_cfg.target.venue_name == user.target.venue_name
    assert runtime_cfg.notify.email.to_addrs == user.notify.to_addrs
    assert runtime_cfg.users == []
