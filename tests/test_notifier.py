from __future__ import annotations

import ssl
from types import SimpleNamespace

import pytest

from gym_bot.notifier import Notifier


class DummySMTP:
    sent = False
    logged_in = False
    starttls_called = False

    def __init__(self, *args, **kwargs) -> None:
        self.args = args
        self.kwargs = kwargs

    def __enter__(self) -> "DummySMTP":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def ehlo(self) -> None:
        return None

    def starttls(self, context=None) -> None:
        DummySMTP.starttls_called = True

    def login(self, user: str, password: str) -> None:
        DummySMTP.logged_in = True

    def send_message(self, msg) -> None:
        DummySMTP.sent = True


def test_send_email_disabled_returns_false() -> None:
    notifier = Notifier(webhook_url=None, enable_console=False, email_config={"enabled": False})
    assert notifier.send_email("s", "b") is False


def test_send_email_with_tls(monkeypatch: pytest.MonkeyPatch) -> None:
    DummySMTP.sent = False
    DummySMTP.logged_in = False
    DummySMTP.starttls_called = False
    monkeypatch.setattr("gym_bot.notifier.smtplib.SMTP_SSL", DummySMTP)
    cfg = {
        "enabled": True,
        "smtp_host": "mail.example.com",
        "smtp_port": 465,
        "smtp_user": "u",
        "smtp_password": "p",
        "from_addr": "u@example.com",
        "to_addrs": ["a@example.com"],
        "use_tls": True,
    }
    notifier = Notifier(webhook_url=None, enable_console=False, email_config=cfg)
    assert notifier.send_email("subject", "body") is True
    assert DummySMTP.sent is True
    assert DummySMTP.logged_in is True
    assert DummySMTP.starttls_called is False


def test_send_email_without_tls(monkeypatch: pytest.MonkeyPatch) -> None:
    DummySMTP.sent = False
    DummySMTP.logged_in = False
    DummySMTP.starttls_called = False
    monkeypatch.setattr("gym_bot.notifier.smtplib.SMTP", DummySMTP)
    cfg = {
        "enabled": True,
        "smtp_host": "mail.example.com",
        "smtp_port": 25,
        "smtp_user": "u",
        "smtp_password": "p",
        "from_addr": "u@example.com",
        "to_addrs": ["a@example.com"],
        "use_tls": False,
    }
    notifier = Notifier(webhook_url=None, enable_console=False, email_config=cfg)
    assert notifier.send_email("subject", "body") is True
    assert DummySMTP.sent is True
    assert DummySMTP.starttls_called is False


def test_send_email_falls_back_to_starttls_when_ssl_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    class FailingSMTPSSL:
        attempts = 0

        def __init__(self, *args, **kwargs) -> None:
            return None

        def __enter__(self):
            FailingSMTPSSL.attempts += 1
            raise ssl.SSLError("EOF occurred in violation of protocol")

        def __exit__(self, exc_type, exc, tb) -> None:
            return None

    DummySMTP.sent = False
    DummySMTP.logged_in = False
    DummySMTP.starttls_called = False
    monkeypatch.setattr("gym_bot.notifier.smtplib.SMTP_SSL", FailingSMTPSSL)
    monkeypatch.setattr("gym_bot.notifier.smtplib.SMTP", DummySMTP)
    cfg = {
        "enabled": True,
        "smtp_host": "mail.example.com",
        "smtp_port": 465,
        "smtp_user": "u",
        "smtp_password": "p",
        "from_addr": "u@example.com",
        "to_addrs": ["a@example.com"],
        "use_tls": True,
    }

    notifier = Notifier(webhook_url=None, enable_console=False, email_config=cfg)
    assert notifier.send_email("subject", "body") is True
    assert FailingSMTPSSL.attempts == 1
    assert DummySMTP.starttls_called is True
    assert DummySMTP.sent is True


def test_send_email_incomplete_config_returns_false() -> None:
    cfg = {"enabled": True, "smtp_host": "", "to_addrs": []}
    notifier = Notifier(webhook_url=None, enable_console=False, email_config=cfg)
    assert notifier.send_email("subject", "body") is False


def test_emit_sends_webhook_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[dict[str, object]] = []
    notifier = Notifier(webhook_url="https://example.com", enable_console=False, email_config={})
    monkeypatch.setattr(notifier, "_send_webhook", lambda payload: captured.append(payload))
    notifier.success("ok", {"k": "v"})
    assert captured
    assert captured[0]["level"] == "success"
    assert captured[0]["message"] == "ok"
