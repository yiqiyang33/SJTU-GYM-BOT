from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import gym_bot.bot as bot_module
from gym_bot.bot import GymBookingBot, RunResult
from gym_bot.config import build_runtime_config_for_user, effective_users, load_config


class FakePage:
    def __init__(self, url: str = "https://sports.sjtu.edu.cn/pc/#/") -> None:
        self.url = url
        self.waits: list[int] = []

    def wait_for_timeout(self, ms: int) -> None:
        self.waits.append(ms)


def _make_bot(sample_config_file, monkeypatch, mode: str = "scheduled-run", **kwargs) -> GymBookingBot:
    monkeypatch.setattr(bot_module.ddddocr, "DdddOcr", lambda show_ad=False: object())
    cfg = load_config(sample_config_file)
    user = effective_users(cfg)[0]
    runtime_cfg = build_runtime_config_for_user(cfg, user)
    return GymBookingBot(runtime_cfg, mode=mode, **kwargs)


def test_booking_loop_recovers_after_unsuccessful_slot_attempt(sample_config_file, monkeypatch) -> None:
    bot = _make_bot(sample_config_file, monkeypatch)
    bot.config.strategy.max_attempts = 1
    page = FakePage()
    recover_calls: list[tuple[str, str]] = []

    monkeypatch.setattr(bot, "_is_target_booking_page", lambda page: True)
    monkeypatch.setattr(
        bot,
        "_click_slot_if_available",
        lambda page, slot: (slot == bot.config.target.slot_priority[0], {"slot": slot}),
    )
    monkeypatch.setattr(bot, "_attempt_booking_after_slot_click", lambda **kwargs: None)
    monkeypatch.setattr(
        bot,
        "_click_any_available_slot",
        lambda page, excluded_slots: (True, "18:00-19:00", {"mode": "fallback_any_slot"}),
    )
    monkeypatch.setattr(bot, "_snapshot", lambda page, name: None)
    monkeypatch.setattr(
        bot,
        "_recover_after_unsuccessful_slot_attempt",
        lambda page, attempt, slot, source: recover_calls.append((slot, source)),
    )

    result = bot._booking_loop(page)

    assert result.success is False
    assert recover_calls == [
        (bot.config.target.slot_priority[0], "priority"),
        ("18:00-19:00", "fallback_any_slot"),
    ]


def test_booking_loop_waits_for_target_date_without_consuming_attempt(sample_config_file, monkeypatch) -> None:
    bot = _make_bot(sample_config_file, monkeypatch)
    bot.config.strategy.max_attempts = 1
    page = FakePage()
    target_ready_states = iter([False, True])
    attempts: list[int] = []
    refresh_calls: list[int] = []
    sleep_calls: list[int] = []

    monkeypatch.setattr(bot, "_ensure_target_date_ready", lambda page: next(target_ready_states))
    monkeypatch.setattr(bot, "_active_booking_tab_date", lambda page: "2026-04-01")
    monkeypatch.setattr(bot, "_is_target_booking_page", lambda page: True)
    monkeypatch.setattr(bot, "_refresh_for_next_attempt", lambda page: refresh_calls.append(1))
    monkeypatch.setattr(bot, "_sleep_before_next_attempt", lambda deadline: sleep_calls.append(1))
    monkeypatch.setattr(bot, "_snapshot", lambda page, name: None)
    monkeypatch.setattr(bot, "_click_any_available_slot", lambda page, excluded_slots: (False, None, {}))
    monkeypatch.setattr(
        bot,
        "_click_slot_if_available",
        lambda page, slot: (slot == bot.config.target.slot_priority[0], {"slot": slot}),
    )

    def attempt_booking_after_slot_click(**kwargs):
        attempts.append(kwargs["attempt"])
        return RunResult(mode=bot.mode, success=True, message="booking success")

    monkeypatch.setattr(bot, "_attempt_booking_after_slot_click", attempt_booking_after_slot_click)
    monkeypatch.setattr(bot, "_recover_after_unsuccessful_slot_attempt", lambda *args, **kwargs: None)

    result = bot._booking_loop(page)

    assert result.success is True
    assert attempts == [1]
    assert len(refresh_calls) == 1
    assert len(sleep_calls) == 1


def test_submit_order_does_not_treat_known_refs_as_direct_submit(sample_config_file, monkeypatch) -> None:
    bot = _make_bot(sample_config_file, monkeypatch)
    page = FakePage()
    click_results = iter([(True, "立即下单"), (False, None)])

    monkeypatch.setattr(bot, "_click_first_text", lambda page, texts: next(click_results))
    monkeypatch.setattr(bot, "_ensure_agreement_checked", lambda page: False)
    monkeypatch.setattr(bot, "_order_refs_from_events", lambda start_idx: ["known-order-ref"])
    monkeypatch.setattr(bot, "_extract_order_ref", lambda page: None)

    detail = bot._submit_order(page, event_cursor=0, known_order_ids={"known-order-ref"})

    assert detail["immediate_clicked"] is True
    assert detail["submitted"] is False
    assert detail["direct_submit_detected"] is False


def test_submit_order_accepts_direct_detail_page_with_new_ref(sample_config_file, monkeypatch) -> None:
    bot = _make_bot(sample_config_file, monkeypatch)
    page = FakePage(url="https://sports.sjtu.edu.cn/pc/#/orderDetails/0")
    click_results = iter([(True, "立即下单"), (False, None)])

    monkeypatch.setattr(bot, "_click_first_text", lambda page, texts: next(click_results))
    monkeypatch.setattr(bot, "_ensure_agreement_checked", lambda page: False)
    monkeypatch.setattr(bot, "_order_refs_from_events", lambda start_idx: [])
    monkeypatch.setattr(bot, "_extract_order_ref", lambda page: "new-order-ref")

    detail = bot._submit_order(page, event_cursor=0, known_order_ids={"known-order-ref"})

    assert detail["submitted"] is True
    assert detail["direct_submit_detected"] is True
    assert detail["direct_submit_page_ref"] == "new-order-ref"


def test_login_stops_when_jaccount_requires_two_factor(sample_config_file, monkeypatch) -> None:
    bot = _make_bot(sample_config_file, monkeypatch)
    page = FakePage(url="https://jaccount.sjtu.edu.cn/jaccount/jalogin")
    snapshots: list[str] = []

    monkeypatch.setattr(bot, "_open_home", lambda page: None)
    monkeypatch.setattr(bot, "_click_if_exists", lambda page, selectors: False)
    monkeypatch.setattr(bot, "_switch_to_password_login_if_needed", lambda page: None)
    monkeypatch.setattr(bot, "_fill_login_credentials", lambda page: False)
    monkeypatch.setattr(
        bot,
        "_body_text",
        lambda page: "请进行二次验证 您需要完成验证后才能继续登录 交我办消息 邮箱 短信 信任此浏览器/应用",
    )
    monkeypatch.setattr(bot, "_snapshot", lambda page, name: snapshots.append(name))

    assert bot._login(page) is False
    assert bot._last_login_issue == "jaccount two-factor verification required via app, email, sms"
    assert snapshots == ["login_round_1_two_factor_required"]


def test_browser_profile_dir_uses_sanitized_user_key(sample_config_file, monkeypatch) -> None:
    bot = _make_bot(sample_config_file, monkeypatch)
    bot.user_id = "Yiqi / gym"

    profile_dir = bot._browser_profile_dir()

    assert profile_dir.name == "Yiqi_gym"
    assert profile_dir.parent.name == ".playwright_profiles"


def test_run_until_success_ignores_max_attempts_until_booking_succeeds(sample_config_file, monkeypatch) -> None:
    bot = _make_bot(sample_config_file, monkeypatch, mode="run-until-success")
    bot.config.strategy.max_attempts = 1
    page = FakePage()
    attempts: list[int] = []

    monkeypatch.setattr(bot, "_is_target_booking_page", lambda page: True)
    monkeypatch.setattr(
        bot,
        "_click_slot_if_available",
        lambda page, slot: (slot == bot.config.target.slot_priority[0], {"slot": slot}),
    )
    monkeypatch.setattr(bot, "_recover_after_unsuccessful_slot_attempt", lambda *args, **kwargs: None)
    monkeypatch.setattr(bot, "_click_any_available_slot", lambda page, excluded_slots: (False, None, {}))
    monkeypatch.setattr(bot, "_snapshot", lambda page, name: None)
    monkeypatch.setattr(bot, "_refresh_for_next_attempt", lambda page: None)
    monkeypatch.setattr(bot, "_sleep_before_next_attempt", lambda deadline: None)

    def attempt_booking_after_slot_click(**kwargs):
        attempts.append(kwargs["attempt"])
        if kwargs["attempt"] == 2:
            return RunResult(mode=bot.mode, success=True, message="booking success")
        return None

    monkeypatch.setattr(bot, "_attempt_booking_after_slot_click", attempt_booking_after_slot_click)

    deadline = bot_module.now_in_tz(bot.config.runtime.timezone) + timedelta(minutes=5)
    result = bot._booking_loop(page, max_attempts=None, deadline=deadline)

    assert result.success is True
    assert attempts == [1, 2]


def test_run_until_success_timeout_returns_explicit_failure(sample_config_file, monkeypatch) -> None:
    bot = _make_bot(sample_config_file, monkeypatch, mode="run-until-success")
    page = FakePage()

    result = bot._booking_loop(page, max_attempts=None, deadline=bot_module.now_in_tz(bot.config.runtime.timezone))

    assert result.success is False
    assert result.message == "run-until-success timeout after 120 minutes"
    assert result.details["timeout_minutes"] == 120


def test_target_date_override_takes_precedence_for_run_until_success(sample_config_file, monkeypatch) -> None:
    default_target = bot_module.now_in_tz("Asia/Shanghai").date() + timedelta(days=7)
    override_target = bot_module.now_in_tz("Asia/Shanghai").date() + timedelta(days=10)
    bot = _make_bot(
        sample_config_file,
        monkeypatch,
        mode="run-until-success",
        target_date_override=override_target.isoformat(),
    )
    bot.config.target.target_date = default_target.isoformat()

    assert bot._resolve_target_date().isoformat() == override_target.isoformat()


def test_select_target_date_rejects_wrong_fallback_tab(sample_config_file, monkeypatch) -> None:
    bot = _make_bot(sample_config_file, monkeypatch)
    bot._target_date = date.fromisoformat("2026-04-06")

    class EmptyLocator:
        def __init__(self) -> None:
            self.first = self

        def count(self) -> int:
            return 0

        def is_visible(self) -> bool:
            return False

    class DatePage(FakePage):
        def locator(self, *args, **kwargs):
            return EmptyLocator()

    page = DatePage()
    monkeypatch.setattr(bot, "_click_by_date_text", lambda page, target_date: False)
    monkeypatch.setattr(bot, "_select_date_offset", lambda page, offset: True)
    monkeypatch.setattr(bot, "_active_booking_tab_date", lambda page: "2026-04-01")

    assert bot._select_target_date(page) is False


def test_run_until_success_recovers_session_within_timeout(sample_config_file, monkeypatch) -> None:
    bot = _make_bot(sample_config_file, monkeypatch, mode="run-until-success")
    page = FakePage()
    target_page_states = iter([False, True])
    recover_calls: list[int] = []

    monkeypatch.setattr(bot, "_is_target_booking_page", lambda page: next(target_page_states))
    monkeypatch.setattr(bot, "_is_logged_in", lambda page: False)
    monkeypatch.setattr(bot, "_ensure_ready_session", lambda page: recover_calls.append(1) or True)
    monkeypatch.setattr(
        bot,
        "_click_slot_if_available",
        lambda page, slot: (slot == bot.config.target.slot_priority[0], {"slot": slot}),
    )
    monkeypatch.setattr(
        bot,
        "_attempt_booking_after_slot_click",
        lambda **kwargs: RunResult(mode=bot.mode, success=True, message="booking success"),
    )
    monkeypatch.setattr(bot, "_click_any_available_slot", lambda page, excluded_slots: (False, None, {}))
    monkeypatch.setattr(bot, "_snapshot", lambda page, name: None)

    deadline = bot_module.now_in_tz(bot.config.runtime.timezone) + timedelta(minutes=5)
    result = bot._booking_loop(page, max_attempts=None, deadline=deadline)

    assert result.success is True
    assert recover_calls == [1]
