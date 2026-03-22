from __future__ import annotations

from typing import Any

import gym_bot.bot as bot_module
from gym_bot.bot import GymBookingBot
from gym_bot.config import build_runtime_config_for_user, effective_users, load_config


class FakePage:
    def __init__(self, url: str = "https://sports.sjtu.edu.cn/pc/#/") -> None:
        self.url = url
        self.waits: list[int] = []

    def wait_for_timeout(self, ms: int) -> None:
        self.waits.append(ms)


def _make_bot(sample_config_file, monkeypatch) -> GymBookingBot:
    monkeypatch.setattr(bot_module.ddddocr, "DdddOcr", lambda show_ad=False: object())
    cfg = load_config(sample_config_file)
    user = effective_users(cfg)[0]
    runtime_cfg = build_runtime_config_for_user(cfg, user)
    return GymBookingBot(runtime_cfg, mode="scheduled-run")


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
