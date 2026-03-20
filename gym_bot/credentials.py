from __future__ import annotations

from gym_bot.config import AppConfig


class CredentialError(RuntimeError):
    pass


def resolve_credentials(config: AppConfig) -> AppConfig:
    if (config.auth.password or "").strip():
        return config

    keyring_username = config.auth.password_keyring_username or config.auth.username
    keyring_service = config.auth.password_keyring_service
    if not keyring_service:
        raise CredentialError(
            "auth.password is empty and auth.password_keyring_service is disabled. "
            "Set auth.password or enable keyring."
        )

    try:
        import keyring
    except Exception as exc:  # pragma: no cover
        raise CredentialError(
            f"auth.password is empty and keyring import failed: {exc}. "
            "Install dependencies from environment.yml."
        ) from exc

    password_from_keyring = keyring.get_password(keyring_service, keyring_username)
    if not password_from_keyring:
        raise CredentialError(
            "auth.password is empty and keyring has no password. "
            f"Run: python -m gym_bot keyring-set --service {keyring_service} --username {keyring_username}"
        )

    new_config = config.model_copy(deep=True)
    new_config.auth.password = password_from_keyring
    return new_config

