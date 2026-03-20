from __future__ import annotations

import json
import smtplib
import ssl
from email.message import EmailMessage
from typing import Any
from urllib import request

from loguru import logger


class Notifier:
    def __init__(
        self,
        webhook_url: str | None,
        enable_console: bool = True,
        email_config: dict[str, Any] | None = None,
    ) -> None:
        self.webhook_url = webhook_url
        self.enable_console = enable_console
        self.email_config = email_config or {}

    def info(self, message: str, extra: dict[str, Any] | None = None) -> None:
        self._emit("info", message, extra or {})

    def success(self, message: str, extra: dict[str, Any] | None = None) -> None:
        self._emit("success", message, extra or {})

    def error(self, message: str, extra: dict[str, Any] | None = None) -> None:
        self._emit("error", message, extra or {})

    def _emit(self, level: str, message: str, extra: dict[str, Any]) -> None:
        payload = {"level": level, "message": message, "extra": extra}
        if self.enable_console:
            if level == "error":
                logger.error(f"{message} | {extra}")
            elif level == "success":
                logger.success(f"{message} | {extra}")
            else:
                logger.info(f"{message} | {extra}")
        if self.webhook_url:
            self._send_webhook(payload)

    def send_email(self, subject: str, body: str) -> bool:
        cfg = self.email_config
        if not cfg.get("enabled", False):
            return False

        smtp_host = str(cfg.get("smtp_host", "")).strip()
        smtp_port = int(cfg.get("smtp_port", 465))
        smtp_user = str(cfg.get("smtp_user", "")).strip()
        smtp_password = str(cfg.get("smtp_password", ""))
        from_addr = str(cfg.get("from_addr", "")).strip() or smtp_user
        to_addrs_raw = cfg.get("to_addrs", [])
        to_addrs = [str(item).strip() for item in to_addrs_raw if str(item).strip()]
        use_tls = bool(cfg.get("use_tls", True))

        if not smtp_host or not from_addr or not to_addrs:
            logger.warning("email notify skipped due to incomplete smtp config")
            return False

        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = from_addr
        msg["To"] = ", ".join(to_addrs)
        msg.set_content(body)

        try:
            if use_tls:
                context = ssl.create_default_context()
                with smtplib.SMTP_SSL(smtp_host, smtp_port, context=context, timeout=10) as server:
                    if smtp_user:
                        server.login(smtp_user, smtp_password)
                    server.send_message(msg)
            else:
                with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
                    server.ehlo()
                    if smtp_user:
                        server.login(smtp_user, smtp_password)
                    server.send_message(msg)
            logger.info("email notify sent")
            return True
        except Exception as exc:
            logger.warning(f"email notify failed: {exc}")
            return False

    def _send_webhook(self, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = request.Request(
            self.webhook_url,
            data=data,
            method="POST",
            headers={"Content-Type": "application/json; charset=utf-8"},
        )
        try:
            with request.urlopen(req, timeout=8):  # nosec: B310
                return
        except Exception as exc:
            logger.warning(f"webhook send failed: {exc}")
