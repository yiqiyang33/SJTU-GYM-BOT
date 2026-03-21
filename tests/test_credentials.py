from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from gym_bot.config import load_config
from gym_bot.credentials import CredentialError, resolve_credentials


def test_resolve_credentials_uses_plaintext_password(sample_config_file: Path) -> None:
    cfg = load_config(sample_config_file)
    resolved = resolve_credentials(cfg)
    assert resolved.auth.password == "secret"


def test_resolve_credentials_requires_keyring_when_password_empty(
    sample_config_file: Path,
) -> None:
    cfg = load_config(sample_config_file)
    cfg.auth.password = ""
    cfg.auth.password_keyring_service = None
    with pytest.raises(CredentialError):
        resolve_credentials(cfg)


def test_resolve_credentials_from_keyring(
    sample_config_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = load_config(sample_config_file)
    cfg.auth.password = ""
    cfg.auth.password_keyring_service = "svc"
    cfg.auth.password_keyring_username = "alice"

    fake_keyring = SimpleNamespace(get_password=lambda service, username: "from_keyring")
    monkeypatch.setitem(__import__("sys").modules, "keyring", fake_keyring)

    resolved = resolve_credentials(cfg)
    assert resolved.auth.password == "from_keyring"


def test_resolve_credentials_keyring_missing_value(
    sample_config_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = load_config(sample_config_file)
    cfg.auth.password = ""
    cfg.auth.password_keyring_service = "svc"
    cfg.auth.password_keyring_username = "alice"

    fake_keyring = SimpleNamespace(get_password=lambda service, username: "")
    monkeypatch.setitem(__import__("sys").modules, "keyring", fake_keyring)

    with pytest.raises(CredentialError):
        resolve_credentials(cfg)
