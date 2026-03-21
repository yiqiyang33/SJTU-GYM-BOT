from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from playwright.sync_api import sync_playwright

from gym_bot.bot import GymBookingBot
from gym_bot.config import (
    AppConfig,
    AuthConfig,
    RuntimeSchedulerConfig,
    StrategyConfig,
    TargetConfig,
    UserConfig,
    build_runtime_config_for_user,
    effective_users,
    load_config,
)
from gym_bot.credentials import CredentialError, resolve_credentials
from gym_bot.scheduler_service import (
    SchedulerServiceError,
    apply_scheduler,
    get_scheduler_status,
    remove_scheduler,
)


SLOT_TEMPLATES = [f"{hour:02d}:00-{hour + 1:02d}:00" for hour in range(7, 22)]
SLOT_PATTERN = re.compile(r"^\d{2}:\d{2}-\d{2}:\d{2}$")


class RuntimeUpdate(BaseModel):
    parallel_users: int = Field(default=2, ge=1, le=20)
    scheduler: RuntimeSchedulerConfig = Field(default_factory=RuntimeSchedulerConfig)


class EmailUpdate(BaseModel):
    enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = Field(default=465, ge=1, le=65535)
    smtp_user: str = ""
    smtp_password: str = ""
    from_addr: str = ""
    use_tls: bool = True


class UserNotifyUpdate(BaseModel):
    to_addrs: list[str] = Field(default_factory=list)

    @field_validator("to_addrs")
    @classmethod
    def normalize_to_addrs(cls, value: list[str]) -> list[str]:
        return [str(item).strip() for item in value if str(item).strip()]


class UserUpdate(BaseModel):
    id: str
    enabled: bool = True
    auth: AuthConfig
    target: TargetConfig
    strategy: StrategyConfig
    notify: UserNotifyUpdate = Field(default_factory=UserNotifyUpdate)

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("user.id cannot be empty")
        return text


class ConfigUpdateRequest(BaseModel):
    runtime: RuntimeUpdate
    email: EmailUpdate
    users: list[UserUpdate]

    @field_validator("users")
    @classmethod
    def validate_users(cls, value: list[UserUpdate]) -> list[UserUpdate]:
        if not value:
            raise ValueError("users cannot be empty")

        seen: set[str] = set()
        for user in value:
            if user.id in seen:
                raise ValueError(f"duplicate user.id: {user.id}")
            seen.add(user.id)

            slots = user.target.slot_priority or []
            if user.enabled and not slots:
                raise ValueError(f"enabled user {user.id} must have at least one slot")
            for slot in slots:
                if not SLOT_PATTERN.fullmatch(slot):
                    raise ValueError(f"invalid slot format for user {user.id}: {slot}")
        return value


def create_app(config_path: str | Path) -> FastAPI:
    cfg_path = Path(config_path).expanduser().resolve()
    webui_dir = Path(__file__).resolve().parent / "webui"
    app = FastAPI(title="Gym Config UI", version="3.0.0")

    app.mount("/webui", StaticFiles(directory=str(webui_dir)), name="webui")

    @app.get("/")
    def index() -> FileResponse:
        index_path = webui_dir / "index.html"
        if not index_path.exists():
            raise HTTPException(status_code=500, detail="web ui assets missing: index.html")
        return FileResponse(index_path)

    @app.get("/api/config")
    def get_config() -> dict[str, Any]:
        cfg = load_config(cfg_path)
        users = effective_users(cfg)
        return {
            "slot_templates": SLOT_TEMPLATES,
            "runtime": {
                "parallel_users": cfg.runtime.parallel_users,
                "scheduler": cfg.runtime.scheduler.model_dump(),
            },
            "email": {
                "enabled": cfg.notify.email.enabled,
                "smtp_host": cfg.notify.email.smtp_host,
                "smtp_port": cfg.notify.email.smtp_port,
                "smtp_user": cfg.notify.email.smtp_user,
                "smtp_password": cfg.notify.email.smtp_password,
                "from_addr": cfg.notify.email.from_addr,
                "use_tls": cfg.notify.email.use_tls,
            },
            "users": [_user_to_dict(user) for user in users],
        }

    @app.get("/api/scheduler/status")
    def scheduler_status() -> dict[str, Any]:
        try:
            cfg = load_config(cfg_path)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=f"config error: {exc}") from exc

        status = get_scheduler_status(
            config_path=cfg_path,
            enabled=cfg.runtime.scheduler.enabled,
            daily_time=cfg.runtime.scheduler.daily_time,
        )
        return status.to_dict()

    @app.get("/api/venues")
    def get_venues(user_id: str | None = Query(default=None)) -> dict[str, Any]:
        try:
            cfg = load_config(cfg_path)
        except (FileNotFoundError, ValueError) as exc:
            return {
                "venues": [],
                "manual_input_allowed": True,
                "error": f"配置读取失败：{exc}",
            }

        users = effective_users(cfg)
        selected = None
        if user_id:
            for user in users:
                if user.id == user_id:
                    selected = user
                    break
        if selected is None:
            selected = next((u for u in users if u.enabled), users[0])

        try:
            user_cfg = build_runtime_config_for_user(cfg, selected)
            user_cfg = resolve_credentials(user_cfg)
        except (CredentialError, ValueError) as exc:
            return {
                "venues": [],
                "manual_input_allowed": True,
                "error": f"凭据错误（{selected.id}）：{exc}",
            }

        try:
            venues = _fetch_venues(user_cfg)
        except Exception as exc:
            return {
                "venues": [],
                "manual_input_allowed": True,
                "error": f"实时拉取场馆失败（{selected.id}）：{exc}",
            }

        if not venues:
            return {
                "venues": [],
                "manual_input_allowed": True,
                "error": "未拉取到场馆列表，请手动输入场馆名",
            }
        return {"venues": venues, "manual_input_allowed": False, "error": None}

    @app.post("/api/config")
    def update_config(payload: ConfigUpdateRequest) -> dict[str, Any]:
        raw = _load_raw_yaml(cfg_path)

        users_obj = []
        for user in payload.users:
            users_obj.append(
                {
                    "id": user.id,
                    "enabled": user.enabled,
                    "auth": user.auth.model_dump(),
                    "target": user.target.model_dump(),
                    "strategy": user.strategy.model_dump(),
                    "notify": {"to_addrs": user.notify.to_addrs},
                }
            )

        raw["users"] = users_obj

        runtime = raw.setdefault("runtime", {})
        if not isinstance(runtime, dict):
            raise HTTPException(status_code=400, detail="invalid runtime config shape")
        runtime["parallel_users"] = payload.runtime.parallel_users
        runtime["scheduler"] = payload.runtime.scheduler.model_dump()

        notify = raw.setdefault("notify", {})
        if not isinstance(notify, dict):
            raise HTTPException(status_code=400, detail="invalid notify config shape")
        email = notify.setdefault("email", {})
        if not isinstance(email, dict):
            raise HTTPException(status_code=400, detail="invalid notify.email config shape")
        email.update(payload.email.model_dump())

        # legacy top-level keys are dropped in UI-managed mode
        raw.pop("auth", None)
        raw.pop("target", None)
        raw.pop("strategy", None)

        _atomic_save_yaml(cfg_path, raw)
        return {"success": True}

    @app.post("/api/scheduler/apply")
    def apply_scheduler_task() -> dict[str, Any]:
        try:
            cfg = load_config(cfg_path)
            status = apply_scheduler(
                config_path=cfg_path,
                enabled=cfg.runtime.scheduler.enabled,
                daily_time=cfg.runtime.scheduler.daily_time,
            )
        except (FileNotFoundError, ValueError, SchedulerServiceError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return status.to_dict()

    @app.post("/api/scheduler/remove")
    def remove_scheduler_task() -> dict[str, Any]:
        try:
            cfg = load_config(cfg_path)
            status = remove_scheduler(
                config_path=cfg_path,
                daily_time=cfg.runtime.scheduler.daily_time,
            )
        except (FileNotFoundError, ValueError, SchedulerServiceError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return status.to_dict()

    return app


def _user_to_dict(user: UserConfig) -> dict[str, Any]:
    return {
        "id": user.id,
        "enabled": user.enabled,
        "auth": user.auth.model_dump(),
        "target": user.target.model_dump(),
        "strategy": user.strategy.model_dump(),
        "notify": {"to_addrs": user.notify.to_addrs},
    }


def _load_raw_yaml(config_path: Path) -> dict[str, Any]:
    if not config_path.exists():
        raise HTTPException(status_code=404, detail=f"config not found: {config_path}")
    with config_path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="config root must be object")
    return data


def _atomic_save_yaml(config_path: Path, data: dict[str, Any]) -> None:
    temp = config_path.with_suffix(config_path.suffix + ".tmp")
    text = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    temp.write_text(text, encoding="utf-8")
    temp.replace(config_path)


def _fetch_venues(config: AppConfig) -> list[str]:
    names: list[str] = []
    bot = GymBookingBot(config=config, mode="dry-run")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=config.runtime.headless,
            slow_mo=config.runtime.slow_mo_ms,
        )
        context = browser.new_context(locale="zh-CN")
        page = context.new_page()
        page.set_default_timeout(config.runtime.action_timeout_ms)
        page.set_default_navigation_timeout(config.runtime.navigation_timeout_ms)
        try:
            if not bot._login(page):
                raise RuntimeError("login failed")
            names = _fetch_venues_via_api(page)
            if not names:
                names = _fetch_venues_via_dom(page)
        finally:
            context.close()
            browser.close()

    deduped: list[str] = []
    seen = set()
    for item in names:
        text = item.strip()
        if not text or text in seen:
            continue
        seen.add(text)
        deduped.append(text)
    return deduped


def _fetch_venues_via_api(page: Any) -> list[str]:
    script = """
    async () => {
      const candidates = [
        '/manage/venue/listOrderCount',
        '/manage/venue/list',
        '/venue/list',
      ];
      for (const url of candidates) {
        try {
          const r = await fetch(url, {credentials: 'include'});
          if (!r.ok) continue;
          const text = await r.text();
          if (!text) continue;
          return {url, text};
        } catch (e) {
          continue;
        }
      }
      return {url: null, text: null};
    }
    """
    data = page.evaluate(script)
    raw_text = data.get("text")
    if not raw_text:
        return []

    try:
        parsed = json.loads(raw_text)
    except Exception:
        return []
    return _extract_venue_names(parsed)


def _extract_venue_names(obj: Any) -> list[str]:
    names: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if isinstance(value, (dict, list)):
                    walk(value)
                    continue
                key_lower = str(key).lower()
                if key_lower in {"venuename", "venuenameen", "venuenamecn"}:
                    text = str(value).strip()
                    if _looks_like_venue(text):
                        names.append(text)
            return
        if isinstance(node, list):
            for item in node:
                walk(item)

    walk(obj)
    return names


def _looks_like_venue(name: str) -> bool:
    if len(name) < 2 or len(name) > 40:
        return False
    return any(token in name for token in ("馆", "中心", "房", "球", "场"))


def _fetch_venues_via_dom(page: Any) -> list[str]:
    page.goto("https://sports.sjtu.edu.cn/pc/#/venueList", wait_until="domcontentloaded")
    page.wait_for_timeout(1200)
    script = r"""
    () => {
      const selectors = [
        'ul.cardUl li .name',
        'ul.cardUl li .title',
        '.cardUl li',
        'ul.cardUl li',
        '.el-card.iscard',
      ];
      const out = [];
      const seen = new Set();
      const badTokens = ['地址', '开放', '剩余', '余位', '可约', '预约', '点击', '时间', '上海市', '街道'];

      const normalize = (text) => String(text || '')
        .replace(/\s+/g, ' ')
        .replace(/[：:]/g, ':')
        .trim();

      const keep = (text) => {
        if (!text || text.length < 2 || text.length > 30) return false;
        if (!(/[馆中心房球场]/.test(text))) return false;
        if (badTokens.some((t) => text.includes(t))) return false;
        if (/[0-9]{2,}号/.test(text)) return false;
        return true;
      };

      const extractName = (text) => {
        const raw = String(text || '');
        const lines = raw
          .split(/[\n\r]/)
          .map((line) => normalize(line))
          .filter(Boolean);
        for (const line of lines) {
          if (keep(line)) return line;
        }
        const merged = normalize(raw);
        if (!merged) return null;
        const prefix = normalize(merged.split('地址')[0]);
        if (keep(prefix)) return prefix;
        if (keep(merged)) return merged;
        return null;
      };

      for (const selector of selectors) {
        const nodes = Array.from(document.querySelectorAll(selector));
        for (const node of nodes) {
          const name = extractName(node.textContent || '');
          if (!name || seen.has(name)) continue;
          seen.add(name);
          out.push(name);
        }
      }
      return out;
    }
    """
    names = page.evaluate(script) or []
    return [str(item).strip() for item in names if str(item).strip()]
