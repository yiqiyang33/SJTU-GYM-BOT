from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="SJTU Gym auto booking bot")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logs")
    subparsers = parser.add_subparsers(dest="command", required=True)

    for command in ("login-test", "dry-run", "run", "scheduled-run"):
        sub = subparsers.add_parser(command, help=f"{command} mode")
        sub.add_argument("--config", required=True, type=Path, help="Path to YAML config file")

    config_ui = subparsers.add_parser("config-ui", help="Launch local config web console")
    config_ui.add_argument("--config", required=True, type=Path, help="Path to YAML config file")
    config_ui.add_argument("--host", default="127.0.0.1", help="Host to bind, default 127.0.0.1")
    config_ui.add_argument("--port", default=8787, type=int, help="Port to bind, default 8787")

    keyring_set = subparsers.add_parser("keyring-set", help="Store password into system keyring")
    keyring_set.add_argument("--service", required=True, help="Keyring service name")
    keyring_set.add_argument("--username", required=True, help="Keyring username")

    return parser


def main() -> int:
    parser = build_parser()
    try:
        args = parser.parse_args()
    except SystemExit as exc:
        return int(exc.code)

    try:
        from gym_bot.logging_utils import setup_logger
    except ModuleNotFoundError as exc:
        print(f"Dependency error: {exc}. Please install from environment.yml", file=sys.stderr)
        return 2
    setup_logger(verbose=args.verbose)

    if args.command == "keyring-set":
        try:
            import keyring
        except ModuleNotFoundError as exc:
            print(f"Dependency error: {exc}. Please install from environment.yml", file=sys.stderr)
            return 2
        password = getpass.getpass("Password to store in keyring: ")
        if not password:
            print("Empty password, aborted.", file=sys.stderr)
            return 2
        keyring.set_password(args.service, args.username, password)
        print(json.dumps({"success": True, "service": args.service, "username": args.username}, ensure_ascii=False))
        return 0

    if args.command == "config-ui":
        try:
            import uvicorn
            from gym_bot.config_ui import create_app
        except ModuleNotFoundError as exc:
            print(f"Dependency error: {exc}. Please install from environment.yml", file=sys.stderr)
            return 2
        app = create_app(args.config)
        uvicorn.run(app, host=args.host, port=args.port)
        return 0

    try:
        from pydantic import ValidationError
        from gym_bot.config import load_config
        from gym_bot.credentials import CredentialError, resolve_credentials
        config = resolve_credentials(load_config(args.config))
    except (FileNotFoundError, ValidationError, ValueError) as exc:
        print(f"Config error: {exc}", file=sys.stderr)
        return 2
    except CredentialError as exc:
        print(f"Credential error: {exc}", file=sys.stderr)
        return 2
    except ModuleNotFoundError as exc:
        print(f"Dependency error: {exc}. Please install from environment.yml", file=sys.stderr)
        return 2

    try:
        from gym_bot.bot import GymBookingBot
    except ModuleNotFoundError as exc:
        print(f"Dependency error: {exc}. Please install from environment.yml", file=sys.stderr)
        return 2

    bot = GymBookingBot(config=config, mode=args.command)
    result = bot.execute()
    print(
        json.dumps(
            {
                "mode": result.mode,
                "success": result.success,
                "message": result.message,
                "order_ref": result.order_ref,
                "details": result.details,
            },
            ensure_ascii=False,
        )
    )
    return 0 if result.success else 1


if __name__ == "__main__":
    raise SystemExit(main())
