from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, field_validator


class AuthConfig(BaseModel):
    username: str
    password: str = ""
    password_keyring_service: str | None = "sjtu-gym-bot"
    password_keyring_username: str | None = None
    max_login_rounds: int = Field(default=5, ge=1, le=30)
    max_captcha_retries_per_round: int = Field(default=8, ge=1, le=50)


class TargetConfig(BaseModel):
    venue_name: str = "南洋北苑健身房"
    field_type: str = "健身房"
    date_strategy: str = "next_week_same_weekday"
    target_date: str | None = None
    fallback_any_slot: bool = True
    date_offset_days: int = Field(default=0, ge=0, le=14)
    slot_priority: list[str] = Field(default_factory=lambda: ["19:00-20:00", "20:00-21:00"])

    @field_validator("date_strategy")
    @classmethod
    def validate_date_strategy(cls, value: str) -> str:
        allowed = {"next_week_same_weekday", "offset_days"}
        if value not in allowed:
            raise ValueError(f"target.date_strategy must be one of {sorted(allowed)}")
        return value

    @field_validator("target_date")
    @classmethod
    def validate_target_date(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if not text:
            return None
        try:
            date.fromisoformat(text)
        except ValueError as exc:
            raise ValueError("target.target_date must be YYYY-MM-DD") from exc
        return text

    @field_validator("slot_priority")
    @classmethod
    def validate_slot_priority(cls, value: list[str]) -> list[str]:
        cleaned = [v.strip() for v in value if v and v.strip()]
        if not cleaned:
            raise ValueError("target.slot_priority cannot be empty")
        return cleaned


class StrategyConfig(BaseModel):
    trigger_time: str | None = "11:59:58"
    prewarm_minutes: int = Field(default=5, ge=0, le=120)
    keepalive_interval_sec: int = Field(default=30, ge=5, le=3600)
    max_attempts: int = Field(default=120, ge=1, le=5000)
    interval_ms: int = Field(default=700, ge=50, le=30000)
    jitter_ms: int = Field(default=200, ge=0, le=30000)
    until_success_timeout_minutes: int = Field(default=120, ge=1, le=1440)


class RuntimeSchedulerConfig(BaseModel):
    enabled: bool = True
    daily_time: str = "11:55"

    @field_validator("daily_time")
    @classmethod
    def validate_daily_time(cls, value: str) -> str:
        text = value.strip()
        parts = text.split(":")
        if len(parts) != 2:
            raise ValueError("runtime.scheduler.daily_time must be HH:MM")
        try:
            hour = int(parts[0])
            minute = int(parts[1])
        except ValueError as exc:
            raise ValueError("runtime.scheduler.daily_time must be HH:MM") from exc
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError("runtime.scheduler.daily_time out of range")
        return f"{hour:02d}:{minute:02d}"


class RuntimeConfig(BaseModel):
    headless: bool = True
    timezone: str = "Asia/Shanghai"
    slow_mo_ms: int = Field(default=0, ge=0, le=5000)
    parallel_users: int = Field(default=2, ge=1, le=20)
    scheduler: RuntimeSchedulerConfig = Field(default_factory=RuntimeSchedulerConfig)
    artifacts_dir: str = "artifacts"
    artifacts_cleanup_enabled: bool = True
    artifacts_retention_days: int = Field(default=7, ge=1, le=365)
    artifacts_max_runs: int = Field(default=120, ge=1, le=5000)
    base_url: str = "https://sports.sjtu.edu.cn/pc/#/"
    navigation_timeout_ms: int = Field(default=20_000, ge=1_000, le=120_000)
    action_timeout_ms: int = Field(default=8_000, ge=500, le=120_000)


class EmailNotifyConfig(BaseModel):
    enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = Field(default=465, ge=1, le=65535)
    smtp_user: str = ""
    smtp_password: str = ""
    from_addr: str = ""
    to_addrs: list[str] = Field(default_factory=list)
    use_tls: bool = True

    @field_validator("to_addrs")
    @classmethod
    def validate_to_addrs(cls, value: list[str]) -> list[str]:
        return [item.strip() for item in value if item and item.strip()]


class NotifyConfig(BaseModel):
    enable_console: bool = True
    webhook_url: str | None = None
    send_on_success: bool = True
    send_on_terminal_failure: bool = True
    email: EmailNotifyConfig = Field(default_factory=EmailNotifyConfig)


class UserNotifyConfig(BaseModel):
    to_addrs: list[str] = Field(default_factory=list)

    @field_validator("to_addrs")
    @classmethod
    def validate_to_addrs(cls, value: list[str]) -> list[str]:
        return [item.strip() for item in value if item and item.strip()]


class UserConfig(BaseModel):
    id: str
    enabled: bool = True
    auth: AuthConfig
    target: TargetConfig = Field(default_factory=TargetConfig)
    strategy: StrategyConfig = Field(default_factory=StrategyConfig)
    notify: UserNotifyConfig = Field(default_factory=UserNotifyConfig)

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("user.id cannot be empty")
        return text


class AppConfig(BaseModel):
    auth: AuthConfig
    target: TargetConfig = Field(default_factory=TargetConfig)
    strategy: StrategyConfig = Field(default_factory=StrategyConfig)
    runtime: RuntimeConfig = Field(default_factory=RuntimeConfig)
    notify: NotifyConfig = Field(default_factory=NotifyConfig)
    users: list[UserConfig] = Field(default_factory=list)

    @field_validator("users")
    @classmethod
    def validate_users(cls, value: list[UserConfig]) -> list[UserConfig]:
        seen: set[str] = set()
        for user in value:
            user_id = user.id
            if user_id in seen:
                raise ValueError(f"duplicate user.id: {user_id}")
            seen.add(user_id)
        return value


def load_config(path: str | Path) -> AppConfig:
    config_path = Path(path).expanduser().resolve()
    if not config_path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")

    with config_path.open("r", encoding="utf-8") as f:
        data: Any = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise ValueError("config root must be object")

    users_raw = data.get("users")
    if isinstance(users_raw, list) and users_raw:
        first_user = users_raw[0] if isinstance(users_raw[0], dict) else None
        if isinstance(first_user, dict):
            if "auth" not in data and isinstance(first_user.get("auth"), dict):
                data["auth"] = first_user["auth"]
            if "target" not in data and isinstance(first_user.get("target"), dict):
                data["target"] = first_user["target"]
            if "strategy" not in data and isinstance(first_user.get("strategy"), dict):
                data["strategy"] = first_user["strategy"]

            # Legacy fallback: if global notify.email.to_addrs is absent, use first user's recipients.
            notify_obj = data.get("notify")
            if not isinstance(notify_obj, dict):
                notify_obj = {}
                data["notify"] = notify_obj
            email_obj = notify_obj.get("email")
            if not isinstance(email_obj, dict):
                email_obj = {}
                notify_obj["email"] = email_obj
            if "to_addrs" not in email_obj:
                user_notify = first_user.get("notify")
                if isinstance(user_notify, dict) and isinstance(user_notify.get("to_addrs"), list):
                    email_obj["to_addrs"] = user_notify["to_addrs"]

    return AppConfig.model_validate(data)


def build_runtime_config_for_user(config: AppConfig, user: UserConfig) -> AppConfig:
    cfg = config.model_copy(deep=True)
    cfg.auth = user.auth.model_copy(deep=True)
    cfg.target = user.target.model_copy(deep=True)
    cfg.strategy = user.strategy.model_copy(deep=True)
    cfg.notify.email.to_addrs = user.notify.to_addrs.copy()
    cfg.users = []
    return cfg


def effective_users(config: AppConfig) -> list[UserConfig]:
    if config.users:
        return config.users

    return [
        UserConfig(
            id="default",
            enabled=True,
            auth=config.auth.model_copy(deep=True),
            target=config.target.model_copy(deep=True),
            strategy=config.strategy.model_copy(deep=True),
            notify=UserNotifyConfig(to_addrs=config.notify.email.to_addrs.copy()),
        )
    ]
