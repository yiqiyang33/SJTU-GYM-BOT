from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
import yaml

from gym_bot import config_ui
from gym_bot.credentials import CredentialError
from gym_bot.scheduler_service import SchedulerStatus


def _make_status() -> SchedulerStatus:
    return SchedulerStatus(
        enabled=True,
        daily_time="11:55",
        marker="# SJTU_GYM_BOT_DAILY",
        scheduled_command="cmd",
        expected_cron_line="line",
        installed=True,
        installed_line="line",
        matches_expected=True,
        managed_entry_count=1,
        error=None,
        changed=False,
    )


def test_get_and_post_config_scheduler_fields(sample_config_file: Path) -> None:
    app = config_ui.create_app(sample_config_file)
    client = TestClient(app)

    get_resp = client.get("/api/config")
    assert get_resp.status_code == 200
    data = get_resp.json()
    assert data["runtime"]["scheduler"]["daily_time"] == "11:55"
    assert data["users"][0]["strategy"]["until_success_timeout_minutes"] == 120

    payload = data
    payload["runtime"]["scheduler"]["enabled"] = False
    payload["runtime"]["scheduler"]["daily_time"] = "12:01"
    payload["users"][0]["strategy"]["until_success_timeout_minutes"] = 90
    post_resp = client.post("/api/config", json=payload)
    assert post_resp.status_code == 200
    saved = yaml.safe_load(sample_config_file.read_text(encoding="utf-8"))
    assert saved["runtime"]["scheduler"]["enabled"] is False
    assert saved["runtime"]["scheduler"]["daily_time"] == "12:01"
    assert saved["users"][0]["strategy"]["until_success_timeout_minutes"] == 90


def test_index_and_static_assets(sample_config_file: Path) -> None:
    app = config_ui.create_app(sample_config_file)
    client = TestClient(app)

    index_resp = client.get("/")
    assert index_resp.status_code == 200
    assert "Gym 多账号配置控制台" in index_resp.text
    assert "/webui/app.js" in index_resp.text

    js_resp = client.get("/webui/app.js")
    assert js_resp.status_code == 200
    assert "async function loadConfig()" in js_resp.text

    css_resp = client.get("/webui/styles.css")
    assert css_resp.status_code == 200
    assert ".layout" in css_resp.text


def test_scheduler_endpoints(sample_config_file: Path, monkeypatch) -> None:
    app = config_ui.create_app(sample_config_file)
    client = TestClient(app)

    monkeypatch.setattr(config_ui, "get_scheduler_status", lambda **kwargs: _make_status())
    monkeypatch.setattr(config_ui, "apply_scheduler", lambda **kwargs: _make_status())
    monkeypatch.setattr(config_ui, "remove_scheduler", lambda **kwargs: _make_status())

    status_resp = client.get("/api/scheduler/status")
    assert status_resp.status_code == 200
    assert status_resp.json()["installed"] is True

    apply_resp = client.post("/api/scheduler/apply")
    assert apply_resp.status_code == 200
    assert apply_resp.json()["matches_expected"] is True

    remove_resp = client.post("/api/scheduler/remove")
    assert remove_resp.status_code == 200
    assert remove_resp.json()["marker"] == "# SJTU_GYM_BOT_DAILY"


def test_get_venues_success(sample_config_file: Path, monkeypatch) -> None:
    app = config_ui.create_app(sample_config_file)
    client = TestClient(app)

    monkeypatch.setattr(config_ui, "resolve_credentials", lambda cfg: cfg)
    monkeypatch.setattr(config_ui, "_fetch_venues", lambda cfg: ["学生中心", "南洋北苑健身房"])

    resp = client.get("/api/venues?user_id=default")
    assert resp.status_code == 200
    data = resp.json()
    assert "学生中心" in data["venues"]
    assert data["manual_input_allowed"] is False


def test_get_venues_credential_error(sample_config_file: Path, monkeypatch) -> None:
    app = config_ui.create_app(sample_config_file)
    client = TestClient(app)

    def fail_credentials(cfg):
        raise CredentialError("bad creds")

    monkeypatch.setattr(config_ui, "resolve_credentials", fail_credentials)
    resp = client.get("/api/venues?user_id=default")
    assert resp.status_code == 200
    data = resp.json()
    assert data["manual_input_allowed"] is True
    assert "凭据错误" in data["error"]
