from __future__ import annotations

import argparse
import concurrent.futures
import getpass
import json
import sys
from pathlib import Path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="SJTU Gym auto booking bot")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logs")
    subparsers = parser.add_subparsers(dest="command", required=True)

    for command in ("login-test", "dry-run", "run", "scheduled-run", "run-until-success"):
        sub = subparsers.add_parser(command, help=f"{command} mode")
        sub.add_argument("--config", required=True, type=Path, help="Path to YAML config file")
        sub.add_argument("--user-id", help="Run only one user id from users[]")
        if command == "run-until-success":
            sub.add_argument("--target-date", help="Override target date as YYYY-MM-DD for this run only")
            sub.add_argument(
                "--timeout-minutes",
                type=int,
                help="Override until-success timeout in minutes for this run only",
            )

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
        from gym_bot.config import (
            build_runtime_config_for_user,
            effective_users,
            load_config,
        )
        from gym_bot.credentials import CredentialError, resolve_credentials
        config = load_config(args.config)
    except (FileNotFoundError, ValidationError, ValueError) as exc:
        print(f"Config error: {exc}", file=sys.stderr)
        return 2
    except ModuleNotFoundError as exc:
        print(f"Dependency error: {exc}. Please install from environment.yml", file=sys.stderr)
        return 2

    try:
        from gym_bot.bot import GymBookingBot
    except ModuleNotFoundError as exc:
        print(f"Dependency error: {exc}. Please install from environment.yml", file=sys.stderr)
        return 2

    users = [user for user in effective_users(config) if user.enabled]
    if args.user_id:
        users = [user for user in users if user.id == args.user_id]
    if not users:
        user_hint = f" for user_id={args.user_id}" if args.user_id else ""
        print(f"Config error: no enabled users{user_hint}", file=sys.stderr)
        return 2

    max_workers = min(config.runtime.parallel_users, len(users))
    user_results: list[dict[str, object] | None] = [None] * len(users)

    def run_user(index: int) -> tuple[int, dict[str, object]]:
        user = users[index]
        try:
            user_config = build_runtime_config_for_user(config, user)
            user_config = resolve_credentials(user_config)
            target_date_override = args.target_date if args.command == "run-until-success" else None
            timeout_override = args.timeout_minutes if args.command == "run-until-success" else None
            bot = GymBookingBot(
                config=user_config,
                mode=args.command,
                user_id=user.id,
                target_date_override=target_date_override,
                until_success_timeout_minutes_override=timeout_override,
            )
            result = bot.execute()
            return (
                index,
                {
                    "user_id": user.id,
                    "run_id": bot.run_id,
                    "success": result.success,
                    "message": result.message,
                    "order_ref": result.order_ref,
                    "details": result.details,
                },
            )
        except (CredentialError, ValueError) as exc:
            return (
                index,
                {
                    "user_id": user.id,
                    "run_id": None,
                    "success": False,
                    "message": f"config/credential error: {exc}",
                    "order_ref": None,
                    "details": {},
                },
            )
        except Exception as exc:
            return (
                index,
                {
                    "user_id": user.id,
                    "run_id": None,
                    "success": False,
                    "message": f"runtime error: {exc}",
                    "order_ref": None,
                    "details": {},
                },
            )

    if max_workers == 1:
        for idx in range(len(users)):
            i, r = run_user(idx)
            user_results[i] = r
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(run_user, idx) for idx in range(len(users))]
            for future in concurrent.futures.as_completed(futures):
                i, r = future.result()
                user_results[i] = r

    normalized_results = [result for result in user_results if result is not None]
    overall_success = all(bool(item["success"]) for item in normalized_results)
    success_count = sum(1 for item in normalized_results if item["success"])
    failure_count = len(normalized_results) - success_count
    first_order_ref = next((str(item["order_ref"]) for item in normalized_results if item.get("order_ref")), None)
    message = f"users completed: success={success_count}, failure={failure_count}"
    print(
        json.dumps(
            {
                "mode": args.command,
                "success": overall_success,
                "message": message,
                "order_ref": first_order_ref,
                "details": {"success_count": success_count, "failure_count": failure_count},
                "users": normalized_results,
            },
            ensure_ascii=False,
        )
    )
    return 0 if overall_success else 1


if __name__ == "__main__":
    raise SystemExit(main())
