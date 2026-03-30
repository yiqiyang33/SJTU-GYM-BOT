from __future__ import annotations

from pathlib import Path

from gym_bot.__main__ import build_parser


def test_parser_includes_expected_commands() -> None:
    parser = build_parser()
    args = parser.parse_args(["run", "--config", "config.yaml"])
    assert args.command == "run"
    assert args.config == Path("config.yaml")

    args2 = parser.parse_args(["scheduled-run", "--config", "config.yaml", "--user-id", "u1"])
    assert args2.command == "scheduled-run"
    assert args2.user_id == "u1"

    args3 = parser.parse_args(["config-ui", "--config", "config.yaml"])
    assert args3.command == "config-ui"

    args4 = parser.parse_args(
        [
            "run-until-success",
            "--config",
            "config.yaml",
            "--user-id",
            "u1",
            "--target-date",
            "2026-03-31",
            "--timeout-minutes",
            "90",
        ]
    )
    assert args4.command == "run-until-success"
    assert args4.user_id == "u1"
    assert args4.target_date == "2026-03-31"
    assert args4.timeout_minutes == 90
