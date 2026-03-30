from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml


def build_sample_config() -> dict[str, Any]:
    return {
        "runtime": {
            "headless": True,
            "timezone": "Asia/Shanghai",
            "slow_mo_ms": 0,
            "parallel_users": 2,
            "scheduler": {
                "enabled": True,
                "daily_time": "11:55",
            },
            "artifacts_dir": "artifacts",
            "artifacts_cleanup_enabled": True,
            "artifacts_retention_days": 7,
            "artifacts_max_runs": 120,
            "base_url": "https://sports.sjtu.edu.cn/pc/#/",
            "navigation_timeout_ms": 20000,
            "action_timeout_ms": 8000,
        },
        "notify": {
            "enable_console": True,
            "send_on_success": True,
            "send_on_terminal_failure": True,
            "webhook_url": None,
            "email": {
                "enabled": False,
                "smtp_host": "",
                "smtp_port": 465,
                "smtp_user": "",
                "smtp_password": "",
                "from_addr": "",
                "to_addrs": [],
                "use_tls": True,
            },
        },
        "users": [
            {
                "id": "default",
                "enabled": True,
                "auth": {
                    "username": "alice",
                    "password": "secret",
                    "password_keyring_service": "sjtu-gym-bot",
                    "password_keyring_username": None,
                    "max_login_rounds": 5,
                    "max_captcha_retries_per_round": 8,
                },
                "target": {
                    "venue_name": "学生中心",
                    "field_type": "健身房",
                    "date_strategy": "next_week_same_weekday",
                    "target_date": None,
                    "fallback_any_slot": True,
                    "date_offset_days": 0,
                    "slot_priority": ["19:00-20:00", "20:00-21:00"],
                },
                "strategy": {
                    "trigger_time": "12:00:00",
                    "prewarm_minutes": 5,
                    "keepalive_interval_sec": 30,
                    "max_attempts": 3,
                    "interval_ms": 700,
                    "jitter_ms": 200,
                    "until_success_timeout_minutes": 120,
                },
                "notify": {
                    "to_addrs": ["alice@example.com"],
                },
            }
        ],
    }


@pytest.fixture
def sample_config_data() -> dict[str, Any]:
    return build_sample_config()


@pytest.fixture
def sample_config_file(tmp_path: Path, sample_config_data: dict[str, Any]) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(sample_config_data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return path
