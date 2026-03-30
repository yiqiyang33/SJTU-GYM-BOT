from __future__ import annotations

import json
import random
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import ddddocr
from loguru import logger
from playwright.sync_api import BrowserContext, Error, Locator, Page, Playwright, sync_playwright

from gym_bot.artifacts import ArtifactWriter
from gym_bot.config import AppConfig
from gym_bot.notifier import Notifier
from gym_bot.time_utils import now_in_tz, sleep_until_trigger


LOGIN_ENTRY_SELECTORS = [
    "text=校内人员登录",
    "text=校内登录",
    "a:has-text('校内人员登录')",
]

USERNAME_SELECTORS = [
    "#input-login-user",
    "form#passwordForm input[id='input-login-user']",
    "input[name='user']",
    "input[name='username']",
    "input[id='username']",
    "input[placeholder*='账号']",
    "input[placeholder*='学号']",
    "input[placeholder*='用户名']",
]

PASSWORD_SELECTORS = [
    "#input-login-pass",
    "form#passwordForm input[id='input-login-pass']",
    "input[name='pass']",
    "input[name='password']",
    "input[id='password']",
    "input[type='password']",
]

CAPTCHA_INPUT_SELECTORS = [
    "#input-login-captcha",
    "form#passwordForm input[id='input-login-captcha']",
    "form#passwordForm input[name='captcha']",
    "input[placeholder*='验证码']:not([placeholder*='短信'])",
    "input[name='captcha']",
    "input[id='captcha']",
    "input[placeholder*='验证码']",
    "input[placeholder*='校验码']",
]

CAPTCHA_IMAGE_SELECTORS = [
    "#captcha-img",
    "form#passwordForm img[id='captcha-img']",
    "img[id*='captcha']",
    "img[class*='captcha']",
    "img[src*='captcha']",
    "img[alt*='验证码']",
]

LOGIN_BUTTON_SELECTORS = [
    "#submit-password-button",
    "form#passwordForm input[id='submit-password-button']",
    "button:has-text('登录')",
    "input[type='submit']",
    "button[type='submit']",
    ".btn-login",
]

POST_LOGIN_KEYWORDS = ["退出", "个人信息", "我的订单", "我的预约", "场馆列表"]
LOGIN_ERROR_KEYWORDS = ["用户名或密码错误", "登录失败", "密码错误", "账号错误", "认证失败"]
CAPTCHA_ERROR_KEYWORDS = ["验证码错误", "验证码不正确", "验证码有误", "验证码过期"]
CAPTCHA_MISSING_KEYWORDS = ["请输入验证码", "请输入图形验证码"]
TWO_FACTOR_PAGE_KEYWORDS = ["请进行二次验证", "您需要完成验证后才能继续登录", "信任此浏览器/应用"]
TWO_FACTOR_CHANNEL_LABELS = {
    "交我办消息": "app",
    "邮箱": "email",
    "短信": "sms",
    "微信": "wechat",
}

SEARCH_INPUT_SELECTORS = [
    "input[placeholder*='场馆']",
    "input[placeholder*='名称']",
    "input[placeholder*='搜索']",
]

IMMEDIATE_ORDER_BUTTON_TEXTS = [
    "立即下单",
    "立即预约",
    "立即预订",
]

AGREEMENT_TEXTS = [
    "我已阅读并同意",
    "我已阅读并同意《",
    "同意须知",
    "同意协议",
    "阅读并同意",
]

SUBMIT_ORDER_BUTTON_TEXTS = [
    "提交订单",
    "确认提交",
    "确认下单",
    "确定提交",
    "确认订单",
]

MAX_TARGET_DATE_WAIT_CYCLES = 240

ORDER_RELATED_URL_KEYWORDS = [
    "order",
    "appoint",
    "reservation",
    "book",
    "payment",
]

ORDER_DETAIL_URL_KEYWORDS = [
    "orderdetails",
    "individualorderdetails",
    "paymentresult",
    "/order",
]
USE_CONFIG_MAX_ATTEMPTS = object()


@dataclass
class RunResult:
    mode: str
    success: bool
    message: str
    order_ref: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


class GymBookingBot:
    def __init__(
        self,
        config: AppConfig,
        mode: str,
        user_id: str | None = None,
        target_date_override: str | None = None,
        until_success_timeout_minutes_override: int | None = None,
    ) -> None:
        self.config = config
        self.mode = mode
        self.user_id = user_id
        self.target_date_override = target_date_override
        self.until_success_timeout_minutes_override = until_success_timeout_minutes_override
        self.run_id = time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:8]
        self.artifacts = ArtifactWriter(
            config.runtime.artifacts_dir,
            self.run_id,
            cleanup_enabled=config.runtime.artifacts_cleanup_enabled,
            retention_days=config.runtime.artifacts_retention_days,
            max_runs=config.runtime.artifacts_max_runs,
        )
        self.notifier = Notifier(
            webhook_url=config.notify.webhook_url,
            enable_console=config.notify.enable_console,
            email_config=config.notify.email.model_dump(),
        )
        self.ocr = ddddocr.DdddOcr(show_ad=False)
        self._network_events: list[dict[str, Any]] = []
        self._target_date: date | None = None
        self._recent_ui_hints: list[str] = []
        self._last_login_issue: str | None = None

    def execute(self) -> RunResult:
        self.notifier.info("bot started", {"mode": self.mode, "run_id": self.run_id, "user_id": self.user_id})
        result: RunResult
        try:
            with sync_playwright() as playwright:
                result = self._run_playwright(playwright)
        except Exception as exc:
            self.notifier.error("fatal error", {"error": repr(exc)})
            result = RunResult(mode=self.mode, success=False, message=f"fatal error: {exc}")
        self._notify_terminal_result(result)
        return result

    def _run_playwright(self, playwright: Playwright) -> RunResult:
        context: BrowserContext | None = None
        page: Page | None = None
        try:
            profile_dir = self._browser_profile_dir()
            profile_dir.mkdir(parents=True, exist_ok=True)
            context = playwright.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir),
                headless=self.config.runtime.headless,
                slow_mo=self.config.runtime.slow_mo_ms,
                locale="zh-CN",
            )
            page = context.pages[0] if context.pages else context.new_page()
            page.set_default_timeout(self.config.runtime.action_timeout_ms)
            page.set_default_navigation_timeout(self.config.runtime.navigation_timeout_ms)
            page.on("response", self._on_response)

            self._target_date = self._resolve_target_date()
            self.notifier.info(
                "booking target resolved",
                {"target_date": self._target_date.isoformat(), "date_strategy": self.config.target.date_strategy},
            )
            self._log_release_window_hint()

            if self.mode == "scheduled-run":
                return self._scheduled_run(page)

            if not self._login(page):
                self._snapshot(page, "login_failed")
                return RunResult(mode=self.mode, success=False, message=self._failure_message("login failed"))

            if self.mode == "login-test":
                return RunResult(mode=self.mode, success=True, message="login-test passed")

            until_success_deadline: datetime | None = None
            if self.mode == "run-until-success":
                until_success_deadline = self._until_success_deadline()

            if not self._open_target_venue(page):
                self._snapshot(page, "open_target_failed")
                return RunResult(mode=self.mode, success=False, message="failed to open target venue")

            if self.mode == "dry-run":
                slot_state = self._collect_slot_state(page)
                self.artifacts.write_json("dry_run_slot_state", slot_state)
                return RunResult(
                    mode=self.mode,
                    success=True,
                    message="dry-run completed",
                    details={"slot_state": slot_state},
                )

            if self.mode == "run-until-success":
                return self._run_until_success(page, deadline=until_success_deadline)

            sleep_until_trigger(self.config.strategy.trigger_time, self.config.runtime.timezone)
            return self._booking_loop(page)
        except Exception as exc:
            if page is not None:
                self._snapshot(page, "unhandled_exception")
            return RunResult(mode=self.mode, success=False, message=f"exception: {exc}")
        finally:
            if context is not None:
                context.close()

    def _scheduled_run(self, page: Page) -> RunResult:
        trigger_dt = self._trigger_datetime_today()
        prewarm_dt = trigger_dt - timedelta(minutes=self.config.strategy.prewarm_minutes)
        now = now_in_tz(self.config.runtime.timezone)

        self.notifier.info(
            "scheduled-run timeline",
            {
                "now": now.isoformat(),
                "prewarm_time": prewarm_dt.isoformat(),
                "trigger_time": trigger_dt.isoformat(),
                "prewarm_minutes": self.config.strategy.prewarm_minutes,
            },
        )

        if now < prewarm_dt:
            self.notifier.info("waiting for prewarm window", {"until": prewarm_dt.isoformat()})
            self._sleep_until_datetime(prewarm_dt)
        elif now < trigger_dt:
            self.notifier.info("already in prewarm window, starting prewarm immediately", {})
        else:
            self.notifier.info("trigger_time already passed today, starting immediately", {})

        if not self._ensure_ready_session(page):
            self._snapshot(page, "scheduled_prewarm_failed")
            return RunResult(mode=self.mode, success=False, message=self._failure_message("scheduled prewarm failed"))

        now = now_in_tz(self.config.runtime.timezone)
        if now < trigger_dt:
            keepalive_ok = self._keepalive_until_trigger(page, trigger_dt)
            if not keepalive_ok:
                self._snapshot(page, "scheduled_keepalive_failed")
                return RunResult(mode=self.mode, success=False, message=self._failure_message("scheduled keepalive failed"))

        return self._booking_loop(page)

    def _run_until_success(self, page: Page, deadline: datetime | None = None) -> RunResult:
        if deadline is None:
            deadline = self._until_success_deadline()
        timeout_minutes = self._until_success_timeout_minutes()
        self.notifier.info(
            "run-until-success started",
            {
                "target_date": self._target_date_iso(),
                "timeout_minutes": timeout_minutes,
                "deadline": deadline.isoformat(),
            },
        )
        return self._booking_loop(page, max_attempts=None, deadline=deadline)

    def _trigger_datetime_today(self) -> datetime:
        trigger_time = self.config.strategy.trigger_time
        if not trigger_time:
            raise ValueError("strategy.trigger_time is required for scheduled-run")

        pieces = trigger_time.split(":")
        if len(pieces) not in (2, 3):
            raise ValueError("strategy.trigger_time must be HH:MM or HH:MM:SS")

        hour = int(pieces[0])
        minute = int(pieces[1])
        second = int(pieces[2]) if len(pieces) == 3 else 0
        if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
            raise ValueError("strategy.trigger_time out of range")

        now = now_in_tz(self.config.runtime.timezone)
        return now.replace(hour=hour, minute=minute, second=second, microsecond=0)

    def _log_release_window_hint(self) -> None:
        if self._target_date is None:
            return
        now = now_in_tz(self.config.runtime.timezone)
        if self._target_date <= now.date():
            return

        release_time = now.replace(hour=12, minute=0, second=0, microsecond=0)
        if now >= release_time:
            return

        remaining_sec = int((release_time - now).total_seconds())
        if remaining_sec <= 0:
            return
        self.notifier.info(
            "release window hint",
            {
                "message": "future-date slots are typically released after 12:00 local time",
                "now": now.isoformat(),
                "target_date": self._target_date.isoformat(),
                "release_time_today": release_time.isoformat(),
                "seconds_until_release": remaining_sec,
            },
        )

    def _sleep_until_datetime(self, target: datetime) -> None:
        while True:
            now = now_in_tz(self.config.runtime.timezone)
            remaining = (target - now).total_seconds()
            if remaining <= 0:
                return
            step = min(5.0, remaining)
            time.sleep(step)

    def _ensure_ready_session(self, page: Page) -> bool:
        if not self._is_logged_in(page):
            if not self._login(page):
                return False
        if not self._open_target_venue(page):
            return False
        return True

    def _keepalive_until_trigger(self, page: Page, trigger_dt: datetime) -> bool:
        interval = self.config.strategy.keepalive_interval_sec
        while True:
            now = now_in_tz(self.config.runtime.timezone)
            remaining = (trigger_dt - now).total_seconds()
            if remaining <= 0:
                self.notifier.info("trigger reached, start booking", {"trigger_time": trigger_dt.isoformat()})
                return True

            sleep_for = min(float(interval), max(1.0, remaining))
            time.sleep(sleep_for)

            if not self._is_logged_in(page):
                self.notifier.info("session lost during keepalive, relogin", {})
                if not self._ensure_ready_session(page):
                    return False
                continue

            if not self._is_target_booking_page(page):
                self.notifier.info("target page drift detected, recovering target venue", {})
                if not self._open_target_venue(page):
                    return False

    def _login(self, page: Page) -> bool:
        self._last_login_issue = None
        for login_round in range(1, self.config.auth.max_login_rounds + 1):
            self.notifier.info("login round", {"round": login_round})
            self._open_home(page)
            self._click_if_exists(page, LOGIN_ENTRY_SELECTORS)
            page.wait_for_timeout(800)
            self._switch_to_password_login_if_needed(page)

            if self._handle_two_factor_requirement(page, login_round):
                return False

            if not self._fill_login_credentials(page):
                if self._handle_two_factor_requirement(page, login_round):
                    return False
                self.notifier.error("username/password input not found", {})
                continue

            captcha_locator = self._first_visible_locator(page, CAPTCHA_INPUT_SELECTORS)
            captcha_enabled = captcha_locator is not None
            captcha_retries = self.config.auth.max_captcha_retries_per_round if captcha_enabled else 1

            for captcha_try in range(1, captcha_retries + 1):
                if captcha_enabled:
                    code = self._recognize_captcha(page)
                    if not code:
                        self.notifier.info(
                            "captcha recognize returned empty",
                            {"round": login_round, "try": captcha_try},
                        )
                        self._refresh_captcha(page)
                        continue
                    assert captcha_locator is not None
                    captcha_locator.fill("")
                    captcha_locator.fill(code)
                    self.notifier.info(
                        "captcha recognized",
                        {"round": login_round, "try": captcha_try, "code": code},
                    )

                if not self._submit_login(page):
                    self.notifier.error("login submit button not found", {"round": login_round})
                    break

                page.wait_for_timeout(1800)
                if self._is_logged_in(page):
                    self._last_login_issue = None
                    self.notifier.success("login success", {"round": login_round, "try": captcha_try})
                    return True

                if self._handle_two_factor_requirement(page, login_round):
                    return False

                body_text = self._body_text(page)
                if any(keyword in body_text for keyword in CAPTCHA_ERROR_KEYWORDS):
                    self.notifier.info(
                        "captcha rejected, retrying",
                        {"round": login_round, "try": captcha_try},
                    )
                    self._refresh_captcha(page)
                    continue
                if any(keyword in body_text for keyword in CAPTCHA_MISSING_KEYWORDS):
                    self.notifier.info(
                        "captcha missing prompt detected, retrying",
                        {"round": login_round, "try": captcha_try},
                    )
                    self._refresh_captcha(page)
                    continue

                if any(keyword in body_text for keyword in LOGIN_ERROR_KEYWORDS):
                    self.notifier.error("login rejected", {"round": login_round, "text": body_text[:120]})
                    break

            self._snapshot(page, f"login_round_{login_round}_failed")
        return False

    def _handle_two_factor_requirement(self, page: Page, login_round: int) -> bool:
        issue = self._two_factor_issue(page)
        if issue is None:
            return False
        self._last_login_issue = issue
        payload: dict[str, Any] = {"round": login_round, "url": page.url}
        channels = self._two_factor_channels(page)
        if channels:
            payload["channels"] = channels
        self.notifier.error("two-factor verification required", payload)
        self._snapshot(page, f"login_round_{login_round}_two_factor_required")
        return True

    def _two_factor_issue(self, page: Page) -> str | None:
        if not self._is_two_factor_page(page):
            return None
        channels = self._two_factor_channels(page)
        if channels:
            return f"jaccount two-factor verification required via {', '.join(channels)}"
        return "jaccount two-factor verification required"

    def _two_factor_channels(self, page: Page) -> list[str]:
        body_text = self._body_text(page)
        return [name for label, name in TWO_FACTOR_CHANNEL_LABELS.items() if label in body_text]

    def _is_two_factor_page(self, page: Page) -> bool:
        if "jaccount.sjtu.edu.cn" not in page.url:
            return False
        body_text = self._body_text(page)
        if "获取验证码" in body_text and "信任此浏览器/应用" in body_text:
            return True
        return all(keyword in body_text for keyword in TWO_FACTOR_PAGE_KEYWORDS[:2]) or any(
            keyword in body_text for keyword in TWO_FACTOR_PAGE_KEYWORDS
        )

    def _fill_login_credentials(self, page: Page) -> bool:
        user_ok = self._fill_if_exists(page, USERNAME_SELECTORS, self.config.auth.username)
        pass_ok = self._fill_if_exists(page, PASSWORD_SELECTORS, self.config.auth.password)
        return user_ok and pass_ok

    def _switch_to_password_login_if_needed(self, page: Page) -> None:
        if "jaccount.sjtu.edu.cn" not in page.url and "登录jAccount" not in self._body_text(page):
            return
        self._click_text(page, "使用账号密码登录")
        page.wait_for_timeout(300)

    def _submit_login(self, page: Page) -> bool:
        for selector in LOGIN_BUTTON_SELECTORS:
            try:
                loc = page.locator(selector).first
                if loc.count() > 0 and loc.is_visible():
                    loc.click()
                    return True
            except Error:
                continue
        try:
            page.keyboard.press("Enter")
            return True
        except Error:
            return False

    def _is_logged_in(self, page: Page) -> bool:
        body_text = self._body_text(page)
        if any(keyword in body_text for keyword in POST_LOGIN_KEYWORDS):
            if not self._has_visible_login_inputs(page):
                return True

        parsed = urlparse(page.url)
        if "sports.sjtu.edu.cn" in parsed.netloc:
            try:
                data = page.evaluate(
                    """
                    async () => {
                      const r = await fetch('/system/user/currentUser', {credentials: 'include'});
                      const text = await r.text();
                      return {status: r.status, text};
                    }
                    """
                )
                text = data.get("text", "")
                return data.get("status") == 200 and ('"code":0' in text or '"code":"0"' in text)
            except Exception:
                return False
        return False

    def _has_visible_login_inputs(self, page: Page) -> bool:
        for selector in USERNAME_SELECTORS + PASSWORD_SELECTORS:
            try:
                loc = page.locator(selector).first
                if loc.count() > 0 and loc.is_visible():
                    return True
            except Error:
                continue
        return False

    def _open_home(self, page: Page) -> None:
        page.goto(self.config.runtime.base_url, wait_until="domcontentloaded")
        page.wait_for_timeout(1200)

    def _browser_profile_dir(self) -> Path:
        return self.artifacts.base_dir.parent / ".playwright_profiles" / self._profile_key()

    def _profile_key(self) -> str:
        raw = (self.user_id or self.config.auth.username or "default").strip()
        normalized = re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("._-")
        return normalized or "default"

    def _failure_message(self, default: str) -> str:
        if not self._last_login_issue:
            return default
        return f"{default}: {self._last_login_issue}"

    def _resolve_target_date(self) -> date:
        today = now_in_tz(self.config.runtime.timezone).date()
        target_date_text = self.target_date_override or self.config.target.target_date
        if target_date_text:
            target = date.fromisoformat(target_date_text)
            if target < today:
                raise ValueError(
                    f"target.target_date={target.isoformat()} is in the past; today={today.isoformat()}"
                )
            return target

        if self.config.target.date_strategy == "next_week_same_weekday":
            return today + timedelta(days=7)
        if self.config.target.date_strategy == "offset_days":
            return today + timedelta(days=self.config.target.date_offset_days)
        raise ValueError(f"Unsupported date strategy: {self.config.target.date_strategy}")

    def _date_offset_by_strategy(self) -> int:
        if self._target_date is None:
            return 0
        today = now_in_tz(self.config.runtime.timezone).date()
        delta = (self._target_date - today).days
        return max(0, delta)

    def _recognize_captcha(self, page: Page) -> str | None:
        image = self._first_valid_captcha_image(page)
        if image is None:
            return None
        try:
            image_bytes = image.screenshot(type="png")
            raw = self.ocr.classification(image_bytes)
            code = re.sub(r"[^A-Za-z0-9]", "", raw or "").strip()
            if len(code) < 4:
                return None
            return code[:6]
        except Exception as exc:
            logger.debug(f"captcha OCR failed: {exc}")
            return None

    def _refresh_captcha(self, page: Page) -> None:
        image = self._first_valid_captcha_image(page)
        if image is None:
            return
        try:
            image.click()
            page.wait_for_timeout(400)
        except Error:
            return

    def _open_target_venue(self, page: Page) -> bool:
        candidate_urls = [
            self.config.runtime.base_url,
            "https://sports.sjtu.edu.cn/pc/#/venueList",
            "https://sports.sjtu.edu.cn/pc/#/Venue/0",
            "https://sports.sjtu.edu.cn/pc/#/Venue/1",
        ]
        last_state: dict[str, Any] = {}

        for url in candidate_urls:
            page.goto(url, wait_until="domcontentloaded")
            page.wait_for_timeout(1000)
            self._click_text(page, "首页")
            page.wait_for_timeout(400)
            if self._open_target_venue_from_current_page(page):
                self._snapshot(page, "target_venue_ready")
                return True
            last_state = self._venue_list_state(page, self.config.target.venue_name)

        self.notifier.error(
            "failed to reach target venue page",
            {"venue": self.config.target.venue_name, "current_url": page.url, "venue_list_state": last_state},
        )
        return False

    def _open_target_venue_from_current_page(self, page: Page) -> bool:
        for _ in range(3):
            self._fill_search_input(page, self.config.target.venue_name)
            page.wait_for_timeout(400)
            self._wait_for_venue_list_ready(page, self.config.target.venue_name, timeout_ms=4200)

            clicked = self._click_venue_card(page, self.config.target.venue_name)
            if not clicked:
                clicked = self._click_text(page, self.config.target.venue_name)
            if not clicked:
                continue

            page.wait_for_timeout(900)
            self._wait_for_loading_idle(page, timeout_ms=3200)
            self._select_field_type(page)
            self._select_target_date(page)
            self._wait_for_loading_idle(page, timeout_ms=2500)
            if self._wait_until_target_booking_page(page, timeout_ms=3200):
                return True
        return False

    def _is_target_booking_page(self, page: Page) -> bool:
        url = page.url.lower()
        if "newequipmentwarranty" in url or "equipmentwarranty" in url:
            return False

        body = self._body_text(page)
        if "场馆列表" in body and "地址：" in body:
            return False
        if self.config.target.field_type in body and self._contains_any_target_slot_text(body):
            return True
        if (
            self.config.target.field_type in body
            and "预约次数" in body
            and ("场馆设施" in body or "场馆介绍" in body)
        ):
            return True
        if "/venue/" in url and self.config.target.field_type in body and "场馆列表" not in body:
            return True
        return False

    def _contains_any_target_slot_text(self, body_text: str) -> bool:
        normalized_body = (
            body_text.replace(" ", "")
            .replace("~", "-")
            .replace("至", "-")
            .replace("—", "-")
            .replace("–", "-")
        )
        for slot in self.config.target.slot_priority:
            normalized_slot = (
                slot.replace(" ", "")
                .replace("~", "-")
                .replace("至", "-")
                .replace("—", "-")
                .replace("–", "-")
            )
            if normalized_slot in normalized_body:
                return True
        return False

    def _slot_text_candidates(self, slot: str) -> list[str]:
        normalized = (
            slot.replace(" ", "")
            .replace("—", "-")
            .replace("–", "-")
            .replace("~", "-")
            .replace("至", "-")
        )
        candidates = [slot, normalized]
        if "-" in normalized:
            start, end = normalized.split("-", 1)
            start = start.strip()
            end = end.strip()
            candidates.extend(
                [
                    f"{start}-{end}",
                    f"{start} - {end}",
                    f"{start}~{end}",
                    f"{start}至{end}",
                ]
            )

        deduped: list[str] = []
        for item in candidates:
            if item and item not in deduped:
                deduped.append(item)
        return deduped

    def _click_venue_card(self, page: Page, venue_name: str) -> bool:
        selectors = [
            "ul.cardUl li",
            ".cardUl li",
            ".el-card.iscard",
        ]
        for selector in selectors:
            try:
                loc = page.locator(selector, has_text=venue_name)
                if loc.count() <= 0:
                    continue
                item = loc.first
                if item.is_visible():
                    item.click()
                    return True
            except Error:
                continue
        return False

    def _fill_search_input(self, page: Page, text: str) -> bool:
        for selector in SEARCH_INPUT_SELECTORS:
            try:
                loc = page.locator(selector).first
                if loc.count() > 0 and loc.is_visible():
                    loc.fill("")
                    loc.fill(text)
                    page.keyboard.press("Enter")
                    return True
            except Error:
                continue
        return False

    def _select_field_type(self, page: Page) -> bool:
        selected = self._click_text(page, self.config.target.field_type)
        if selected:
            page.wait_for_timeout(500)
        return selected

    def _select_target_date(self, page: Page) -> bool:
        if self._target_date is None:
            return self._select_date_offset(page, 0)
        target_str = self._target_date.isoformat()

        try:
            tab = page.locator(f"#tab-{target_str}").first
            if tab.count() > 0 and tab.is_visible():
                tab.click()
                page.wait_for_timeout(450)
                return True
        except Error:
            pass

        clicked = self._click_by_date_text(page, target_str)
        if clicked and self._is_target_date_active(page):
            page.wait_for_timeout(450)
            return True

        fallback_offset = self._date_offset_by_strategy()
        self.notifier.info(
            "target date tab not found, fallback by offset",
            {"target_date": target_str, "fallback_offset": fallback_offset},
        )
        selected = self._select_date_offset(page, fallback_offset)
        if not selected:
            return False

        active_date = self._active_booking_tab_date(page)
        if active_date == target_str:
            return True

        self.notifier.info(
            "target date fallback selected unexpected tab",
            {"target_date": target_str, "active_date": active_date},
        )
        return False

    def _click_by_date_text(self, page: Page, target_date: str) -> bool:
        month_day = target_date[5:]
        month_day_cn = f"{int(target_date[5:7]):02d}月{int(target_date[8:10]):02d}日"
        for text in [target_date, month_day, month_day_cn]:
            if self._click_text(page, text):
                return True
        return False

    def _select_date_offset(self, page: Page, offset: int) -> bool:
        if offset <= 0:
            return True
        script = """
        (offset) => {
          const tabs = Array.from(document.querySelectorAll('.el-tabs__item[id^="tab-"]'))
            .filter((el) => {
              const style = window.getComputedStyle(el);
              return style.display !== 'none' && style.visibility !== 'hidden';
            });
          if (tabs.length > offset) {
            const el = tabs[offset];
            el.click();
            return (el.id || '').replace('tab-', '');
          }

          const nodes = Array.from(document.querySelectorAll('li,button,span,div')).filter((el) => {
            const text = (el.textContent || '').trim();
            if (!text || text.length > 24) return false;
            if (!(/周|星期|\\d{2}-\\d{2}|\\d{4}-\\d{2}-\\d{2}|\\d{2}月\\d{2}日/.test(text))) return false;
            const style = window.getComputedStyle(el);
            return style.display !== 'none' && style.visibility !== 'hidden';
          });
          const unique = [];
          for (const n of nodes) if (!unique.includes(n)) unique.push(n);
          if (offset >= unique.length) return null;
          const el = unique[offset];
          el.click();
          return (el.textContent || '').trim();
        }
        """
        try:
            clicked_text = page.evaluate(script, offset)
            page.wait_for_timeout(500)
            return bool(clicked_text)
        except Error:
            return False

    def _active_booking_tab_date(self, page: Page) -> str | None:
        script = """
        () => {
          const tabs = Array.from(document.querySelectorAll('.el-tabs__item.is-active[id^="tab-"]'));
          for (const tab of tabs) {
            const id = String(tab.id || '');
            const match = id.match(/^tab-(\\d{4}-\\d{2}-\\d{2})$/);
            if (match) return match[1];
          }
          return null;
        }
        """
        try:
            value = page.evaluate(script)
            if isinstance(value, str) and value:
                return value
            return None
        except Error:
            return None

    def _is_target_date_active(self, page: Page) -> bool:
        if self._target_date is None:
            return True
        return self._active_booking_tab_date(page) == self._target_date.isoformat()

    def _ensure_target_date_ready(self, page: Page) -> bool:
        if self._target_date is None:
            return True
        if self._is_target_date_active(page):
            return True
        if not self._select_target_date(page):
            return False
        self._wait_for_loading_idle(page, timeout_ms=1800)
        return self._is_target_date_active(page)

    def _collect_slot_state(self, page: Page) -> dict[str, dict[str, Any]]:
        state: dict[str, dict[str, Any]] = {}
        for slot in self.config.target.slot_priority:
            present, clickable = self._slot_present_and_clickable(page, slot)
            state[slot] = {"present": present, "clickable": clickable, "target_date": self._target_date_iso()}
        self.notifier.info("slot_state", state)
        return state

    def _booking_loop(
        self,
        page: Page,
        max_attempts: int | None | object = USE_CONFIG_MAX_ATTEMPTS,
        deadline: datetime | None = None,
    ) -> RunResult:
        attempt_limit = self.config.strategy.max_attempts if max_attempts is USE_CONFIG_MAX_ATTEMPTS else max_attempts
        attempt = 1
        target_date_wait_cycles = 0
        while attempt_limit is None or attempt <= attempt_limit:
            timeout_result = self._booking_timeout_result(deadline)
            if timeout_result is not None:
                return timeout_result
            if not self._ensure_target_date_ready(page):
                target_date_wait_cycles += 1
                active_date = self._active_booking_tab_date(page)
                self.notifier.info(
                    "target date not ready yet, waiting",
                    {
                        "target_date": self._target_date_iso(),
                        "active_date": active_date,
                        "wait_cycle": target_date_wait_cycles,
                    },
                )
                if target_date_wait_cycles >= MAX_TARGET_DATE_WAIT_CYCLES:
                    return RunResult(
                        mode=self.mode,
                        success=False,
                        message="target date not available yet",
                        details={
                            "target_date": self._target_date_iso(),
                            "active_date": active_date,
                            "wait_cycles": target_date_wait_cycles,
                            "ui_hints_recent": self._recent_ui_hints[-10:],
                        },
                    )
                self._refresh_for_next_attempt(page)
                self._sleep_before_next_attempt(deadline)
                continue
            target_date_wait_cycles = 0
            self.notifier.info(
                "booking attempt",
                {
                    "attempt": attempt,
                    "slot_priority": self.config.target.slot_priority,
                    "fallback_any_slot": self.config.target.fallback_any_slot,
                    **self._booking_window_meta(deadline),
                },
            )
            if not self._is_target_booking_page(page):
                if not self._recover_booking_ready_session(page, attempt):
                    self.notifier.error("failed to reopen target page before booking", {"attempt": attempt})
                    self._snapshot(page, f"attempt_{attempt}_target_page_unavailable")
                    if self._should_continue_booking(attempt, attempt_limit, deadline):
                        self._sleep_before_next_attempt(deadline)
                        attempt += 1
                    continue

            for slot in self.config.target.slot_priority:
                clicked, slot_click_detail = self._click_slot_if_available(page, slot)
                if not clicked:
                    continue

                self.notifier.info("slot clicked", {"slot": slot, "attempt": attempt, "slot_click": slot_click_detail})
                result = self._attempt_booking_after_slot_click(
                    page=page,
                    attempt=attempt,
                    slot=slot,
                    slot_click_detail=slot_click_detail,
                    source="priority",
                )
                if result is not None:
                    return result
                self._recover_after_unsuccessful_slot_attempt(page, attempt=attempt, slot=slot, source="priority")

            if self.config.target.fallback_any_slot:
                clicked, fallback_slot, fallback_detail = self._click_any_available_slot(
                    page=page,
                    excluded_slots=set(self.config.target.slot_priority),
                )
                if clicked and fallback_slot:
                    self.notifier.info(
                        "fallback slot clicked",
                        {"slot": fallback_slot, "attempt": attempt, "slot_click": fallback_detail},
                    )
                    result = self._attempt_booking_after_slot_click(
                        page=page,
                        attempt=attempt,
                        slot=fallback_slot,
                        slot_click_detail=fallback_detail,
                        source="fallback_any_slot",
                    )
                    if result is not None:
                        return result
                    self._recover_after_unsuccessful_slot_attempt(
                        page,
                        attempt=attempt,
                        slot=fallback_slot,
                        source="fallback_any_slot",
                    )
                else:
                    self.notifier.info(
                        "fallback slot not available",
                        {"attempt": attempt, "detail": fallback_detail},
                    )

            self._snapshot(page, f"attempt_{attempt}_no_success")
            if self._should_continue_booking(attempt, attempt_limit, deadline):
                self._refresh_for_next_attempt(page)
                self._sleep_before_next_attempt(deadline)
                attempt += 1
                continue
            break

        timeout_result = self._booking_timeout_result(deadline)
        if timeout_result is not None:
            return timeout_result
        return self._booking_attempts_exhausted_result()

    def _recover_booking_ready_session(self, page: Page, attempt: int) -> bool:
        if not self._is_logged_in(page):
            self.notifier.info("session lost during booking, relogin", {"attempt": attempt})
            return self._ensure_ready_session(page)
        return self._open_target_venue(page)

    def _should_continue_booking(self, attempt: int, attempt_limit: int | None, deadline: datetime | None) -> bool:
        if attempt_limit is not None and attempt >= attempt_limit:
            return False
        if deadline is None:
            return True
        return self._seconds_until_deadline(deadline) > 0

    def _sleep_before_next_attempt(self, deadline: datetime | None) -> None:
        interval = self._sleep_interval_seconds()
        if deadline is None:
            time.sleep(interval)
            return

        remaining = self._seconds_until_deadline(deadline)
        if remaining <= 0:
            return
        time.sleep(min(interval, remaining))

    def _seconds_until_deadline(self, deadline: datetime) -> float:
        return max(0.0, (deadline - now_in_tz(self.config.runtime.timezone)).total_seconds())

    def _booking_window_meta(self, deadline: datetime | None) -> dict[str, Any]:
        if deadline is None:
            return {}
        return {"deadline": deadline.isoformat(), "seconds_remaining": int(self._seconds_until_deadline(deadline))}

    def _booking_timeout_result(self, deadline: datetime | None) -> RunResult | None:
        if deadline is None or self._seconds_until_deadline(deadline) > 0:
            return None
        timeout_minutes = self._until_success_timeout_minutes()
        return RunResult(
            mode=self.mode,
            success=False,
            message=f"run-until-success timeout after {timeout_minutes} minutes",
            details={
                "target_date": self._target_date_iso(),
                "slot_priority": self.config.target.slot_priority,
                "fallback_any_slot": self.config.target.fallback_any_slot,
                "successful_slots": [],
                "failed_slots": list(self.config.target.slot_priority),
                "ui_hints_recent": self._recent_ui_hints[-10:],
                "timeout_minutes": timeout_minutes,
                "deadline": deadline.isoformat(),
            },
        )

    def _booking_attempts_exhausted_result(self) -> RunResult:
        return RunResult(
            mode=self.mode,
            success=False,
            message="booking attempts exhausted",
            details={
                "target_date": self._target_date_iso(),
                "slot_priority": self.config.target.slot_priority,
                "fallback_any_slot": self.config.target.fallback_any_slot,
                "successful_slots": [],
                "failed_slots": list(self.config.target.slot_priority),
                "ui_hints_recent": self._recent_ui_hints[-10:],
            },
        )

    def _until_success_timeout_minutes(self) -> int:
        if self.until_success_timeout_minutes_override is not None:
            value = self.until_success_timeout_minutes_override
            if not (1 <= value <= 1440):
                raise ValueError("until_success timeout_minutes must be between 1 and 1440")
            return value
        return self.config.strategy.until_success_timeout_minutes

    def _until_success_deadline(self) -> datetime:
        return now_in_tz(self.config.runtime.timezone) + timedelta(minutes=self._until_success_timeout_minutes())

    def _slot_present_and_clickable(self, page: Page, slot: str) -> tuple[bool, bool]:
        grid_state = self._grid_slot_state(page, slot, click=False)
        if grid_state.get("supported"):
            return bool(grid_state.get("present")), bool(grid_state.get("clickable"))

        seen_present = False
        for text_candidate in self._slot_text_candidates(slot):
            try:
                loc = page.get_by_text(text_candidate, exact=False)
                count = loc.count()
                if count == 0:
                    continue
                for idx in range(min(count, 8)):
                    item = loc.nth(idx)
                    if not item.is_visible():
                        continue
                    seen_present = True
                    class_name = item.evaluate("el => String(el.className || '')")
                    disabled = bool(re.search(r"disabled|forbid|gray|ban|stop", class_name, re.I))
                    if not disabled:
                        return True, True
                if seen_present:
                    return True, False
            except Error:
                continue
        return seen_present, False

    def _attempt_booking_after_slot_click(
        self,
        page: Page,
        attempt: int,
        slot: str,
        slot_click_detail: dict[str, Any],
        source: str,
    ) -> RunResult | None:
        baseline_orders = self._fetch_personal_orders(page)
        baseline_order_ids = {self._extract_order_ref_from_record(rec) for rec in baseline_orders}
        baseline_order_ids.discard(None)

        event_cursor = len(self._network_events)
        submit_detail = self._submit_order(page, event_cursor, baseline_order_ids)
        ui_hints_after_submit = self._collect_ui_hints(page)
        self._remember_ui_hints(ui_hints_after_submit)
        page_state = self._page_state_snapshot(page)
        if not submit_detail.get("submitted"):
            failure_reason = {
                "slot": slot,
                "attempt": attempt,
                "source": source,
                "reason": "submit_not_triggered",
                "slot_click": slot_click_detail,
                "submit_detail": submit_detail,
                "ui_hints": ui_hints_after_submit,
                "page_state": page_state,
            }
            self.notifier.info("booking step failed", failure_reason)
            self.artifacts.write_json(f"attempt_{attempt}_{slot}_{source}_submit_failed", failure_reason)
            return None

        verify = self._verify_new_order(page, slot, baseline_order_ids, event_cursor)
        verify_hints = self._collect_ui_hints(page)
        self._remember_ui_hints(verify_hints)
        verify["ui_hints"] = verify_hints
        self.notifier.info("booking verification", {"slot": slot, "attempt": attempt, "source": source, **verify})

        if verify.get("success"):
            order_ref = verify.get("order_ref")
            self._snapshot(page, "booking_success")
            self.notifier.success(
                "booking success",
                {
                    "slot": slot,
                    "order_ref": order_ref,
                    "source": source,
                    "evidence": verify.get("evidence"),
                },
            )
            return RunResult(
                mode=self.mode,
                success=True,
                message=f"booking success with slot={slot}",
                order_ref=order_ref,
                details={
                    "slot": slot,
                    "successful_slots": [slot],
                    "failed_slots": [],
                    "source": source,
                    "target_date": self._target_date_iso(),
                    "evidence": verify.get("evidence"),
                    "verification": verify,
                },
            )

        failure_reason = {
            "slot": slot,
            "attempt": attempt,
            "source": source,
            "reason": "order_not_confirmed",
            "slot_click": slot_click_detail,
            "submit_detail": submit_detail,
            "ui_hints_after_submit": ui_hints_after_submit,
            "page_state": page_state,
            "verification": verify,
        }
        self.notifier.info("booking not confirmed", failure_reason)
        self.artifacts.write_json(f"attempt_{attempt}_{slot}_{source}_not_confirmed", failure_reason)
        return None

    def _collect_ui_hints(self, page: Page) -> list[str]:
        script = """
        () => {
          const selectors = [
            '.el-message__content',
            '.el-notification__content',
            '.el-alert__content',
            '.el-dialog__body',
          ];
          const keywords = ['失败', '错误', '上限', '限制', '冲突', '不可', '不能', '已预约', '重复', '黑名单', '超时', '支付'];
          const out = [];
          const seen = new Set();
          const normalize = (t) => String(t || '').replace(/\\s+/g, ' ').trim();

          for (const selector of selectors) {
            const nodes = Array.from(document.querySelectorAll(selector));
            for (const node of nodes) {
              const text = normalize(node.textContent || '');
              if (!text || text.length > 140) continue;
              const style = window.getComputedStyle(node);
              if (style.display === 'none' || style.visibility === 'hidden') continue;
              if (!keywords.some((k) => text.includes(k))) continue;
              if (seen.has(text)) continue;
              seen.add(text);
              out.push(text);
            }
          }
          return out.slice(0, 10);
        }
        """
        try:
            value = page.evaluate(script)
            if not isinstance(value, list):
                return []
            return [str(item).strip() for item in value if str(item).strip()]
        except Exception:
            return []

    def _remember_ui_hints(self, hints: list[str]) -> None:
        for item in hints:
            text = str(item).strip()
            if not text or text in self._recent_ui_hints:
                continue
            self._recent_ui_hints.append(text)
        if len(self._recent_ui_hints) > 30:
            self._recent_ui_hints = self._recent_ui_hints[-30:]

    def _click_any_available_slot(
        self,
        page: Page,
        excluded_slots: set[str],
    ) -> tuple[bool, str | None, dict[str, Any]]:
        headers = self._time_headers(page)
        if len(headers) < 2:
            return False, None, {"reason": "time_headers_not_found"}

        candidate_slots = []
        for idx in range(len(headers) - 1):
            slot = f"{headers[idx]}-{headers[idx + 1]}"
            if slot in excluded_slots:
                continue
            candidate_slots.append(slot)

        candidate_slots = sorted(candidate_slots, key=self._slot_order_key)

        for slot in candidate_slots:
            clicked, detail = self._click_slot_if_available(page, slot)
            if clicked:
                detail = {**detail, "mode": "fallback_any_slot"}
                return True, slot, detail
        return False, None, {"reason": "no_fallback_slot_clickable", "candidates": candidate_slots}

    def _time_headers(self, page: Page) -> list[str]:
        script = """
        () => Array.from(document.querySelectorAll('ul.leftUl li'))
          .map((el) => (el.textContent || '').trim())
          .filter((text) => /^\\d{2}:\\d{2}$/.test(text))
        """
        try:
            headers = page.evaluate(script)
        except Error:
            return []
        return [str(item) for item in headers if str(item)]

    def _click_slot_if_available(self, page: Page, slot: str) -> tuple[bool, dict[str, Any]]:
        grid_click = self._grid_slot_state(page, slot, click=True)
        if grid_click.get("supported"):
            if grid_click.get("clicked") or grid_click.get("already_selected"):
                page.wait_for_timeout(300)
                return True, grid_click
            return False, grid_click

        for text_candidate in self._slot_text_candidates(slot):
            try:
                loc = page.get_by_text(text_candidate, exact=False)
                count = loc.count()
                if count == 0:
                    continue
                for idx in range(min(count, 8)):
                    item = loc.nth(idx)
                    if not item.is_visible():
                        continue
                    class_name = item.evaluate("el => String(el.className || '')")
                    if re.search(r"disabled|forbid|gray|ban|stop", class_name, re.I):
                        continue
                    try:
                        item.click()
                        page.wait_for_timeout(400)
                        return True, {"mode": "text_fallback", "matched_text": text_candidate}
                    except Error:
                        continue
            except Error:
                continue
        return False, {"mode": "text_fallback", "reason": "no_clickable_match"}

    def _grid_slot_state(self, page: Page, slot: str, click: bool) -> dict[str, Any]:
        start_time = self._slot_start_time(slot)
        if start_time is None:
            return {"supported": False, "reason": "slot_parse_failed"}

        script = """
        ([startTime, shouldClick]) => {
          const headers = Array.from(document.querySelectorAll('ul.leftUl li'))
            .map((el) => (el.textContent || '').trim());
          const headerIndex = headers.indexOf(startTime);
          const wrappers = Array.from(document.querySelectorAll('.inner-seat-wrapper'));
          if (headerIndex < 0 || wrappers.length === 0) {
            return {
              supported: false,
              present: false,
              clickable: false,
              clicked: false,
              headerIndex,
              headers,
              wrapperCount: wrappers.length,
              reason: 'header_or_wrapper_missing',
            };
          }

          const result = {
            supported: true,
            present: false,
            clickable: false,
            clicked: false,
            already_selected: false,
            headerIndex,
            headersCount: headers.length,
            rows: [],
          };

          for (const wrapper of wrappers) {
            const seats = Array.from(wrapper.querySelectorAll('.seat .inner-seat'));
            if (!seats.length) continue;
            const candidateIdx = [];
            if (headerIndex >= 0 && headerIndex < seats.length) candidateIdx.push(headerIndex);
            if (headerIndex - 1 >= 0 && headerIndex - 1 < seats.length) candidateIdx.push(headerIndex - 1);

            const dedupIdx = [];
            for (const idx of candidateIdx) if (!dedupIdx.includes(idx)) dedupIdx.push(idx);
            if (!dedupIdx.length) continue;

            for (const idx of dedupIdx) {
              const seat = seats[idx];
              if (!seat) continue;
              const cls = String(seat.className || '').toLowerCase();
              const disabled = /disabled|forbid|gray|ban|stop|bought/.test(cls);
              const selected = /selected-seat/.test(cls) && !/unselected-seat/.test(cls);
              const unselected = /unselected-seat/.test(cls);
              const canClick = !disabled && unselected;

              result.present = true;
              result.clickable = result.clickable || canClick || selected;
              result.rows.push({idx, cls, canClick, selected});

              if (!shouldClick) continue;
              if (selected) {
                result.already_selected = true;
                return result;
              }
              if (!canClick) continue;

              seat.click();
              result.clicked = true;
              result.clicked_idx = idx;
              return result;
            }
          }
          return result;
        }
        """
        try:
            data = page.evaluate(script, [start_time, click])
            return data if isinstance(data, dict) else {"supported": False, "reason": "invalid_eval_result"}
        except Error:
            return {"supported": False, "reason": "playwright_eval_error"}

    def _submit_order(self, page: Page, event_cursor: int, known_order_ids: set[str]) -> dict[str, Any]:
        detail: dict[str, Any] = {
            "immediate_clicked": False,
            "agreement_clicked": False,
            "submit_clicked": False,
            "direct_submit_detected": False,
            "submitted": False,
        }

        immediate_clicked, immediate_text = self._click_first_text(page, IMMEDIATE_ORDER_BUTTON_TEXTS)
        detail["immediate_clicked"] = immediate_clicked
        detail["immediate_button"] = immediate_text
        if not immediate_clicked:
            return detail
        page.wait_for_timeout(450)

        detail["agreement_clicked"] = self._ensure_agreement_checked(page)
        page.wait_for_timeout(250)

        submit_clicked, submit_text = self._click_first_text(page, SUBMIT_ORDER_BUTTON_TEXTS)
        detail["submit_clicked"] = submit_clicked
        detail["submit_button"] = submit_text
        if submit_clicked:
            page.wait_for_timeout(650)
            detail["submitted"] = True
            return detail

        page.wait_for_timeout(1200)
        refs_after = self._order_refs_from_events(event_cursor)
        new_refs = [ref for ref in refs_after if ref not in known_order_ids]
        page_ref = self._extract_order_ref(page)
        direct_page_ref = bool(page_ref and page_ref not in known_order_ids and self._is_order_detail_url(page.url))
        if new_refs or direct_page_ref:
            detail["direct_submit_detected"] = True
            detail["submitted"] = True
            detail["direct_submit_refs"] = new_refs
            detail["direct_submit_page_ref"] = page_ref
        return detail

    def _click_first_text(self, page: Page, texts: list[str]) -> tuple[bool, str | None]:
        for text in texts:
            if self._click_text(page, text):
                return True, text
        return False, None

    def _ensure_agreement_checked(self, page: Page) -> bool:
        for text in AGREEMENT_TEXTS:
            if self._click_text(page, text):
                page.wait_for_timeout(150)
                return True
        script = """
        () => {
          const boxes = Array.from(document.querySelectorAll('input[type="checkbox"]'));
          for (const box of boxes) {
            const style = window.getComputedStyle(box);
            if (style.display === 'none' || style.visibility === 'hidden') continue;
            if (box.disabled) continue;
            if (!box.checked) {
              box.click();
              return true;
            }
          }
          return false;
        }
        """
        try:
            return bool(page.evaluate(script))
        except Error:
            return False

    def _verify_new_order(
        self,
        page: Page,
        slot: str,
        baseline_order_ids: set[str],
        event_cursor: int,
    ) -> dict[str, Any]:
        event_refs = self._order_refs_from_events(event_cursor)
        event_new_refs = [ref for ref in event_refs if ref not in baseline_order_ids]
        page_ref = self._extract_order_ref(page)
        page_ref_is_new = page_ref is not None and page_ref not in baseline_order_ids
        url_state = page.url

        matched_order = self._poll_new_order_match(page, slot, baseline_order_ids, event_new_refs)
        if matched_order is not None:
            order_ref = self._extract_order_ref_from_record(matched_order)
            return {
                "success": True,
                "order_ref": order_ref,
                "evidence": "order_list_match",
                "url_state": url_state,
                "order_list_match": matched_order,
                "event_refs": event_refs,
                "page_ref": page_ref,
            }

        if event_new_refs and self._is_order_detail_url(page.url):
            return {
                "success": True,
                "order_ref": event_new_refs[0],
                "evidence": "response_order_ref_and_detail_url",
                "url_state": url_state,
                "event_refs": event_refs,
                "page_ref": page_ref,
            }

        if page_ref_is_new and self._is_order_detail_url(page.url):
            return {
                "success": True,
                "order_ref": page_ref,
                "evidence": "detail_url_with_new_page_ref",
                "url_state": url_state,
                "event_refs": event_refs,
                "page_ref": page_ref,
            }

        return {
            "success": False,
            "order_ref": None,
            "evidence": "not_confirmed",
            "url_state": url_state,
            "event_refs": event_refs,
            "page_ref": page_ref,
            "event_new_refs": event_new_refs,
        }

    def _fetch_personal_orders(self, page: Page) -> list[dict[str, Any]]:
        script = """
        async () => {
          const r = await fetch('/venue/personal/personalOrderlist?pageNo=1&pageSize=20', {credentials: 'include'});
          const text = await r.text();
          return {status: r.status, text};
        }
        """
        try:
            data = page.evaluate(script)
        except Exception:
            return []

        status = data.get("status")
        raw = data.get("text", "")
        if status != 200 or not raw:
            return []

        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return []

        records = parsed.get("records")
        if isinstance(records, list):
            return [rec for rec in records if isinstance(rec, dict)]
        data_block = parsed.get("data")
        if isinstance(data_block, dict):
            for key in ("records", "list", "rows", "result"):
                value = data_block.get(key)
                if isinstance(value, list):
                    return [rec for rec in value if isinstance(rec, dict)]
        if isinstance(data_block, list):
            return [rec for rec in data_block if isinstance(rec, dict)]
        return []

    def _poll_new_order_match(
        self,
        page: Page,
        slot: str,
        baseline_order_ids: set[str],
        event_new_refs: list[str],
    ) -> dict[str, Any] | None:
        deadline = time.time() + 9.0
        while time.time() < deadline:
            orders = self._fetch_personal_orders(page)
            for rec in orders:
                order_id = self._extract_order_ref_from_record(rec)
                if order_id in baseline_order_ids:
                    continue
                if self._record_matches_target(rec, slot):
                    return rec
                if order_id and order_id in event_new_refs:
                    return rec
            page.wait_for_timeout(900)
        return None

    def _record_matches_target(self, record: dict[str, Any], slot: str) -> bool:
        venue = str(record.get("venuename") or "")
        sc_date = str(record.get("scDate") or "")
        space_info = str(record.get("spaceInfo") or "")
        target_date = self._target_date_iso()

        venue_match = self._normalize_text(self.config.target.venue_name) in self._normalize_text(venue)
        date_match = target_date == sc_date
        slot_match = self._normalize_text(slot) in self._normalize_text(space_info)
        return venue_match and date_match and slot_match

    def _extract_order_ref_from_record(self, record: dict[str, Any]) -> str | None:
        for key in ("pOrderid", "orderId", "id"):
            value = record.get(key)
            if value is None:
                continue
            text = str(value).strip()
            if text:
                return text
        return None

    def _is_order_detail_url(self, url: str) -> bool:
        lowered = url.lower()
        return any(key in lowered for key in ORDER_DETAIL_URL_KEYWORDS)

    def _extract_order_ref(self, page: Page) -> str | None:
        try:
            order_ref = page.evaluate(
                """
                () => sessionStorage.getItem('newOrderDetailsId')
                   || sessionStorage.getItem('orderId')
                   || sessionStorage.getItem('pOrderid')
                   || sessionStorage.getItem('porderId')
                   || null
                """
            )
            if order_ref:
                return str(order_ref)
        except Exception:
            pass

        match = re.search(r"(?:orderId|订单号)[:： ]*([A-Za-z0-9-]{6,})", self._body_text(page))
        if match:
            return match.group(1)

        url_match = re.search(r"(?:orderId|pOrderid|porderId)[=/]([A-Za-z0-9-]{6,})", page.url, re.I)
        if url_match:
            return url_match.group(1)
        return None

    def _refresh_for_next_attempt(self, page: Page) -> None:
        try:
            page.reload(wait_until="domcontentloaded")
            page.wait_for_timeout(1000)
            self._wait_for_loading_idle(page, timeout_ms=2500)
            self._select_field_type(page)
            self._select_target_date(page)
            self._wait_for_loading_idle(page, timeout_ms=1800)
        except Error:
            self._open_target_venue(page)

    def _recover_after_unsuccessful_slot_attempt(self, page: Page, attempt: int, slot: str, source: str) -> None:
        self.notifier.info(
            "recovering page after unsuccessful slot attempt",
            {
                "attempt": attempt,
                "slot": slot,
                "source": source,
                "page_state": self._page_state_snapshot(page),
            },
        )
        self._refresh_for_next_attempt(page)

    def _wait_for_loading_idle(self, page: Page, timeout_ms: int = 4000) -> bool:
        deadline = time.time() + timeout_ms / 1000.0
        while time.time() < deadline:
            try:
                loading_visible = page.evaluate(
                    """
                    () => {
                      const isVisible = (el) => {
                        if (!el) return false;
                        const style = window.getComputedStyle(el);
                        if (style.display === 'none' || style.visibility === 'hidden') return false;
                        const rect = el.getBoundingClientRect();
                        return rect.width > 0 && rect.height > 0;
                      };
                      return Array.from(document.querySelectorAll('.el-loading-mask')).some(isVisible);
                    }
                    """
                )
            except Error:
                return False
            if not bool(loading_visible):
                return True
            page.wait_for_timeout(200)
        return False

    def _wait_for_venue_list_ready(self, page: Page, venue_name: str, timeout_ms: int = 4000) -> dict[str, Any]:
        deadline = time.time() + timeout_ms / 1000.0
        last_state: dict[str, Any] = {}
        while time.time() < deadline:
            last_state = self._venue_list_state(page, venue_name)
            if last_state.get("matching") and not last_state.get("loading_visible"):
                return last_state
            page.wait_for_timeout(250)
        return last_state

    def _wait_until_target_booking_page(self, page: Page, timeout_ms: int = 4000) -> bool:
        deadline = time.time() + timeout_ms / 1000.0
        while time.time() < deadline:
            if self._is_target_booking_page(page):
                return True
            page.wait_for_timeout(250)
        return self._is_target_booking_page(page)

    def _page_state_snapshot(self, page: Page) -> dict[str, Any]:
        try:
            value = page.evaluate(
                """
                () => {
                  const isVisible = (el) => {
                    if (!el) return false;
                    const style = window.getComputedStyle(el);
                    if (style.display === 'none' || style.visibility === 'hidden') return false;
                    const rect = el.getBoundingClientRect();
                    return rect.width > 0 && rect.height > 0;
                  };
                  const clean = (text) => String(text || '').replace(/\\s+/g, ' ').trim();

                  const dialogTitles = Array.from(document.querySelectorAll('.el-dialog__wrapper .el-dialog__title'))
                    .filter(isVisible)
                    .map((el) => clean(el.textContent))
                    .filter(Boolean)
                    .slice(0, 6);
                  const summarySlots = Array.from(document.querySelectorAll('.textrow .el-col-15'))
                    .map((el) => clean(el.textContent))
                    .filter((text) => /\\d{2}:\\d{2}-\\d{2}:\\d{2}/.test(text))
                    .slice(0, 8);
                  const selectedSeats = Array.from(document.querySelectorAll('.inner-seat.selected-seat'))
                    .filter(isVisible)
                    .length;
                  const loadingVisible = Array.from(document.querySelectorAll('.el-loading-mask')).some(isVisible);
                  const verifyVisible = Array.from(document.querySelectorAll('.verifybox, .verify-bar-area'))
                    .some(isVisible);
                  return {
                    dialog_titles: dialogTitles,
                    summary_slots: summarySlots,
                    selected_seat_count: selectedSeats,
                    loading_visible: loadingVisible,
                    verify_visible: verifyVisible,
                    url: window.location.href,
                  };
                }
                """
            )
            return value if isinstance(value, dict) else {}
        except Exception:
            return {}

    def _venue_list_state(self, page: Page, venue_name: str) -> dict[str, Any]:
        try:
            value = page.evaluate(
                """
                (venueName) => {
                  const isVisible = (el) => {
                    if (!el) return false;
                    const style = window.getComputedStyle(el);
                    if (style.display === 'none' || style.visibility === 'hidden') return false;
                    const rect = el.getBoundingClientRect();
                    return rect.width > 0 && rect.height > 0;
                  };
                  const clean = (text) => String(text || '').replace(/\\s+/g, ' ').trim();
                  const normalize = (text) => clean(text).replace(/\\s+/g, '').toLowerCase();

                  const cards = Array.from(document.querySelectorAll('ul.cardUl li, .cardUl li, .el-card.iscard'))
                    .filter(isVisible);
                  const titles = cards
                    .map((el) => clean((el.querySelector('h3') || el).textContent))
                    .filter(Boolean)
                    .slice(0, 8);
                  const loadingVisible = Array.from(document.querySelectorAll('.el-loading-mask')).some(isVisible);
                  const verifyVisible = Array.from(document.querySelectorAll('.verifybox, .verify-bar-area'))
                    .some(isVisible);
                  const searchInput = document.querySelector(
                    "input[placeholder*='场馆'], input[placeholder*='名称'], input[placeholder*='搜索']"
                  );
                  const wanted = normalize(venueName);
                  return {
                    loading_visible: loadingVisible,
                    verify_visible: verifyVisible,
                    card_count: cards.length,
                    titles,
                    matching: wanted ? titles.some((text) => normalize(text).includes(wanted)) : titles.length > 0,
                    search_value: searchInput ? clean(searchInput.value) : "",
                  };
                }
                """,
                venue_name,
            )
            return value if isinstance(value, dict) else {}
        except Exception:
            return {}

    def _target_date_iso(self) -> str:
        if self._target_date is None:
            self._target_date = self._resolve_target_date()
        return self._target_date.isoformat()

    def _slot_order_key(self, slot: str) -> tuple[int, int]:
        start_time = self._slot_start_time(slot)
        if start_time is None:
            return (99, 99)
        hour, minute = start_time.split(":")
        return int(hour), int(minute)

    def _slot_start_time(self, slot: str) -> str | None:
        normalized = slot.replace(" ", "").replace("~", "-").replace("至", "-").replace("—", "-").replace("–", "-")
        match = re.match(r"^(\d{1,2}:\d{2})-\d{1,2}:\d{2}$", normalized)
        if not match:
            return None
        hour, minute = match.group(1).split(":")
        return f"{int(hour):02d}:{minute}"

    def _normalize_text(self, text: str) -> str:
        return (
            text.replace(" ", "")
            .replace("~", "-")
            .replace("至", "-")
            .replace("—", "-")
            .replace("–", "-")
            .lower()
        )

    def _on_response(self, response: Any) -> None:
        try:
            url = str(response.url)
            lowered = url.lower()
            if not any(key in lowered for key in ORDER_RELATED_URL_KEYWORDS):
                return
            status = int(response.status)
            text = response.text()
            refs = self._extract_order_refs_from_text_and_url(text, url)
            event = {
                "ts": time.time(),
                "url": url,
                "status": status,
                "order_refs": sorted(refs),
            }
            if len(self._network_events) >= 400:
                self._network_events = self._network_events[-250:]
            self._network_events.append(event)
        except Exception:
            return

    def _extract_order_refs_from_text_and_url(self, text: str, url: str) -> set[str]:
        refs: set[str] = set()
        text_matches = re.findall(r"(?:orderId|pOrderid|porderId|订单号)\"?[:=： ]+\"?([A-Za-z0-9-]{8,})", text, re.I)
        refs.update(text_matches)

        try:
            payload = json.loads(text)
            refs.update(self._extract_order_refs_from_obj(payload))
        except Exception:
            pass

        url_matches = re.findall(r"(?:orderId|pOrderid|porderId)[=/]([A-Za-z0-9-]{8,})", url, re.I)
        refs.update(url_matches)
        return {ref for ref in refs if ref}

    def _extract_order_refs_from_obj(self, obj: Any) -> set[str]:
        refs: set[str] = set()
        if isinstance(obj, dict):
            for key, value in obj.items():
                lower_key = str(key).lower()
                if isinstance(value, (dict, list)):
                    refs.update(self._extract_order_refs_from_obj(value))
                    continue
                if any(token in lower_key for token in ("orderid", "porderid")):
                    text = str(value).strip()
                    if re.fullmatch(r"[A-Za-z0-9-]{8,}", text):
                        refs.add(text)
        elif isinstance(obj, list):
            for item in obj:
                refs.update(self._extract_order_refs_from_obj(item))
        return refs

    def _order_refs_from_events(self, start_idx: int) -> list[str]:
        refs: list[str] = []
        seen: set[str] = set()
        for event in self._network_events[start_idx:]:
            for ref in event.get("order_refs", []):
                if ref in seen:
                    continue
                seen.add(ref)
                refs.append(ref)
        return refs

    def _notify_terminal_result(self, result: RunResult) -> None:
        if self.mode not in {"run", "scheduled-run", "run-until-success"}:
            return

        should_send = (
            self.config.notify.send_on_success if result.success else self.config.notify.send_on_terminal_failure
        )
        if not should_send:
            return

        successful_slots = result.details.get("successful_slots", [])
        failed_slots = result.details.get("failed_slots", [])
        ui_hints_recent = result.details.get("ui_hints_recent", self._recent_ui_hints[-10:])
        if not isinstance(successful_slots, list):
            successful_slots = []
        if not isinstance(failed_slots, list):
            failed_slots = []
        if not isinstance(ui_hints_recent, list):
            ui_hints_recent = []
        slot = str(result.details.get("slot", ""))
        slot_display = ", ".join(str(item) for item in successful_slots) if successful_slots else slot
        target_date = self._target_date_iso() if self._target_date else "unknown"
        slot_priority = result.details.get("slot_priority", self.config.target.slot_priority)
        if not isinstance(slot_priority, list):
            slot_priority = self.config.target.slot_priority
        payload = {
            "mode": self.mode,
            "run_id": self.run_id,
            "user_id": self.user_id,
            "success": result.success,
            "message": result.message,
            "order_ref": result.order_ref,
            "venue_name": self.config.target.venue_name,
            "target_date": target_date,
            "slot": slot_display,
            "successful_slots": successful_slots,
            "failed_slots": failed_slots,
            "ui_hints_recent": ui_hints_recent,
            "artifacts_dir": str(self.artifacts.run_dir),
        }

        if result.success:
            self.notifier.success("terminal success", payload)
            subject = f"[GymBot][SUCCESS] {self.user_id or self.config.auth.username} {self.config.target.venue_name} {target_date}"
        else:
            self.notifier.error("terminal failure", payload)
            subject = f"[GymBot][FAILED] {self.user_id or self.config.auth.username} {self.config.target.venue_name} {target_date}"

        status_text = "SUCCESS" if result.success else "FAILED"
        body_lines = [
            "Gym Bot Terminal Report",
            "",
            f"Status: {status_text}",
            f"Message: {result.message}",
            "",
            "Run Context",
            f"- mode: {self.mode}",
            f"- run_id: {self.run_id}",
            f"- user_id: {self.user_id}",
            f"- username: {self.config.auth.username}",
            "",
            "Booking Target",
            f"- venue: {self.config.target.venue_name}",
            f"- field_type: {self.config.target.field_type}",
            f"- target_date: {target_date}",
            f"- slot_priority: {', '.join(str(item) for item in slot_priority)}",
            f"- fallback_any_slot: {self.config.target.fallback_any_slot}",
            "",
            "Strategy",
            f"- trigger_time: {self.config.strategy.trigger_time}",
            f"- max_attempts: {self.config.strategy.max_attempts}",
            f"- interval_ms: {self.config.strategy.interval_ms}",
            f"- jitter_ms: {self.config.strategy.jitter_ms}",
            "",
            "Result",
            f"- success: {result.success}",
            f"- order_ref: {result.order_ref}",
            f"- selected_slot: {slot_display}",
            f"- successful_slots: {', '.join(str(item) for item in successful_slots) if successful_slots else '(none)'}",
            f"- failed_slots: {', '.join(str(item) for item in failed_slots) if failed_slots else '(none)'}",
        ]
        if ui_hints_recent:
            body_lines.append("- ui_hints_recent: " + " | ".join(str(item) for item in ui_hints_recent))
        body_lines.extend(
            [
                "",
                "Artifacts",
                f"- artifacts_dir: {self.artifacts.run_dir}",
            ]
        )
        body = "\n".join(body_lines)
        self.notifier.send_email(subject, body)

    def _sleep_interval_seconds(self) -> float:
        base = self.config.strategy.interval_ms / 1000.0
        jitter = self.config.strategy.jitter_ms / 1000.0
        if jitter <= 0:
            return base
        return base + random.uniform(0, jitter)

    def _click_text(self, page: Page, text: str) -> bool:
        try:
            loc = page.get_by_text(text, exact=False).first
            if loc.count() > 0 and loc.is_visible():
                loc.click()
                return True
        except Error:
            return False
        return False

    def _fill_if_exists(self, page: Page, selectors: list[str], value: str) -> bool:
        for selector in selectors:
            try:
                loc = page.locator(selector).first
                if loc.count() > 0 and loc.is_visible():
                    loc.fill("")
                    loc.fill(value)
                    return True
            except Error:
                continue
        return False

    def _click_if_exists(self, page: Page, selectors: list[str]) -> bool:
        for selector in selectors:
            try:
                loc = page.locator(selector).first
                if loc.count() > 0 and loc.is_visible():
                    loc.click()
                    return True
            except Error:
                continue
        return False

    def _first_visible_locator(self, page: Page, selectors: list[str]) -> Locator | None:
        for selector in selectors:
            try:
                loc = page.locator(selector).first
                if loc.count() > 0 and loc.is_visible():
                    return loc
            except Error:
                continue
        return None

    def _first_valid_captcha_image(self, page: Page) -> Locator | None:
        for selector in CAPTCHA_IMAGE_SELECTORS:
            try:
                loc = page.locator(selector)
                total = loc.count()
                if total <= 0:
                    continue
                for idx in range(min(total, 6)):
                    item = loc.nth(idx)
                    if not item.is_visible():
                        continue
                    src = (item.get_attribute("src") or "").lower()
                    if "captcha" not in src:
                        continue
                    if "image/captcha.png" in src:
                        # This is the SMS icon, not the captcha challenge image.
                        continue
                    return item
            except Error:
                continue
        return None

    def _body_text(self, page: Page) -> str:
        try:
            return page.locator("body").inner_text(timeout=1000)
        except Error:
            return ""

    def _snapshot(self, page: Page, name: str) -> None:
        try:
            screenshot_path = self.artifacts.screenshot(page, name)
            html_path = self.artifacts.html(page, name)
            self.artifacts.write_json(
                f"{name}_meta",
                {
                    "url": page.url,
                    "name": name,
                    "screenshot": str(screenshot_path),
                    "html": str(html_path),
                },
            )
        except Exception as exc:
            logger.warning(f"snapshot failed: {exc}")
