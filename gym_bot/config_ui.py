from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field, field_validator
from playwright.sync_api import sync_playwright

from gym_bot.bot import GymBookingBot
from gym_bot.config import (
    AppConfig,
    AuthConfig,
    StrategyConfig,
    TargetConfig,
    UserConfig,
    build_runtime_config_for_user,
    effective_users,
    load_config,
)
from gym_bot.credentials import CredentialError, resolve_credentials


SLOT_TEMPLATES = [f"{hour:02d}:00-{hour + 1:02d}:00" for hour in range(7, 22)]
SLOT_PATTERN = re.compile(r"^\d{2}:\d{2}-\d{2}:\d{2}$")


class RuntimeUpdate(BaseModel):
    parallel_users: int = Field(default=2, ge=1, le=20)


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
            if user.enabled and not user.target.slot_priority:
                raise ValueError(f"enabled user {user.id} must have at least one slot")
        return value


def create_app(config_path: str | Path) -> FastAPI:
    cfg_path = Path(config_path).expanduser().resolve()
    app = FastAPI(title="Gym Config UI", version="2.0.0")

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return _index_html()

    @app.get("/api/config")
    def get_config() -> dict[str, Any]:
        cfg = load_config(cfg_path)
        users = effective_users(cfg)
        return {
            "slot_templates": SLOT_TEMPLATES,
            "runtime": {
                "parallel_users": cfg.runtime.parallel_users,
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

        notify = raw.setdefault("notify", {})
        if not isinstance(notify, dict):
            raise HTTPException(status_code=400, detail="invalid notify config shape")
        email = notify.setdefault("email", {})
        if not isinstance(email, dict):
            raise HTTPException(status_code=400, detail="invalid notify.email config shape")
        email.update(payload.email.model_dump())
        raw.pop("auth", None)
        raw.pop("target", None)
        raw.pop("strategy", None)

        _atomic_save_yaml(cfg_path, raw)
        return {"success": True}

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


def _index_html() -> str:
    return """<!doctype html>
<html lang=\"zh-CN\">
<head>
  <meta charset=\"UTF-8\" />
  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\" />
  <title>Gym Config UI</title>
  <style>
    :root {
      --bg: #f3f6f8;
      --card: #ffffff;
      --primary: #0e6ba8;
      --text: #1a1d21;
      --muted: #66717a;
      --ok: #147d35;
      --err: #b42318;
      --border: #d5dde3;
    }
    body { margin: 0; font-family: \"PingFang SC\", \"Noto Sans CJK SC\", sans-serif; background: linear-gradient(180deg, #f8fbfd 0%, #eef3f6 100%); color: var(--text); }
    .wrap { max-width: 1200px; margin: 20px auto; padding: 0 16px; }
    .layout { display: grid; grid-template-columns: 280px 1fr; gap: 16px; }
    .card { background: var(--card); border: 1px solid var(--border); border-radius: 14px; padding: 16px; box-shadow: 0 8px 20px rgba(14,107,168,0.08); }
    h1 { margin: 0 0 10px; font-size: 24px; }
    h2 { margin: 0 0 10px; font-size: 18px; }
    .muted { color: var(--muted); font-size: 13px; }
    .row { margin-top: 12px; }
    label { display: block; margin-bottom: 6px; font-weight: 600; font-size: 13px; }
    input[type=text], input[type=password], input[type=number], select, textarea {
      width: 100%; border: 1px solid var(--border); border-radius: 10px; padding: 8px 10px; font-size: 13px; box-sizing: border-box;
    }
    textarea { min-height: 68px; resize: vertical; }
    .btns { display: flex; gap: 8px; margin-top: 10px; flex-wrap: wrap; }
    button { border: 0; border-radius: 10px; padding: 9px 12px; cursor: pointer; font-weight: 600; font-size: 13px; }
    .primary { background: var(--primary); color: #fff; }
    .ghost { background: #e7eef4; color: #10344b; }
    .danger { background: #fce8e8; color: #8d1d1d; }
    .slot-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(120px, 1fr)); gap: 8px; margin-top: 8px; }
    .slot { background: #e8f1f7; color: #0d2f45; border: 1px solid #c7dae8; border-radius: 10px; padding: 7px 8px; font-size: 12px; }
    .slot.active { background: #0e6ba8; color: #fff; border-color: #0e6ba8; }
    .status { margin-top: 10px; font-size: 13px; white-space: pre-wrap; }
    .status.ok { color: var(--ok); }
    .status.err { color: var(--err); }
    .user-list { display: flex; flex-direction: column; gap: 8px; margin-top: 10px; }
    .user-item { border: 1px solid var(--border); border-radius: 10px; padding: 8px 10px; cursor: pointer; display: flex; justify-content: space-between; align-items: center; }
    .user-item.active { border-color: var(--primary); background: #edf6fc; }
    .pill { font-size: 11px; padding: 2px 6px; border-radius: 999px; background: #e6eef5; color: #24435a; }
    .pill.off { background: #f4e7e7; color: #7d2d2d; }
    .two-col { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
    .three-col { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 10px; }
    .checkline { display: flex; align-items: center; gap: 8px; font-size: 13px; }
    @media (max-width: 960px) {
      .layout { grid-template-columns: 1fr; }
      .two-col, .three-col { grid-template-columns: 1fr; }
    }
  </style>
</head>
<body>
  <div class=\"wrap\">
    <h1>Gym 多账号配置控制台</h1>
    <div class=\"muted\">支持多账号、按优先级抢位 + 任意时段兜底、账号级收件人。保存后会直接覆盖 config.yaml。</div>

    <div class=\"layout\" style=\"margin-top:12px;\">
      <div class=\"card\">
        <h2>账号列表</h2>
        <div class=\"btns\">
          <button id=\"addUserBtn\" class=\"ghost\" type=\"button\">新增账号</button>
          <button id=\"removeUserBtn\" class=\"danger\" type=\"button\">删除当前</button>
        </div>
        <div id=\"userList\" class=\"user-list\"></div>
      </div>

      <div class=\"card\">
        <h2>账号配置</h2>
        <div class=\"row two-col\">
          <div>
            <label>账号 ID</label>
            <input id=\"userId\" type=\"text\" />
          </div>
          <div>
            <label class=\"checkline\">
              <input id=\"userEnabled\" type=\"checkbox\" />
              启用该账号
            </label>
          </div>
        </div>

        <div class=\"row two-col\">
          <div>
            <label>jAccount 用户名</label>
            <input id=\"username\" type=\"text\" />
          </div>
          <div>
            <label>密码（可留空走 keyring）</label>
            <input id=\"password\" type=\"password\" />
          </div>
        </div>

        <div class=\"row two-col\">
          <div>
            <label>Keyring Service</label>
            <input id=\"keyringService\" type=\"text\" />
          </div>
          <div>
            <label>Keyring Username</label>
            <input id=\"keyringUsername\" type=\"text\" />
          </div>
        </div>

        <div class=\"row two-col\">
          <div>
            <label>场馆（实时拉取）</label>
            <select id=\"venueSelect\"></select>
          </div>
          <div>
            <label>手动输入场馆</label>
            <input id=\"venueManual\" type=\"text\" placeholder=\"拉取失败时填写\" />
          </div>
        </div>

        <div class=\"btns\">
          <button id=\"refreshVenue\" class=\"ghost\" type=\"button\">刷新场馆列表</button>
        </div>

        <div class=\"row\">
          <label>时段（点击顺序即优先级）</label>
          <div id=\"slotGrid\" class=\"slot-grid\"></div>
          <div id=\"slotOrder\" class=\"muted\" style=\"margin-top:6px;\"></div>
        </div>

        <div class=\"row\">
          <label class=\"checkline\">
            <input id=\"fallbackAnySlot\" type=\"checkbox\" />
            优先时段都失败后，兜底抢当天任意可用时段（最早优先）
          </label>
        </div>

        <div class=\"row three-col\">
          <div>
            <label>日期策略</label>
            <select id=\"dateStrategy\">
              <option value=\"next_week_same_weekday\">next_week_same_weekday</option>
              <option value=\"offset_days\">offset_days</option>
            </select>
          </div>
          <div>
            <label>target_date (YYYY-MM-DD)</label>
            <input id=\"targetDate\" type=\"text\" />
          </div>
          <div>
            <label>date_offset_days</label>
            <input id=\"dateOffset\" type=\"number\" min=\"0\" max=\"14\" />
          </div>
        </div>

        <div class=\"row three-col\">
          <div>
            <label>trigger_time</label>
            <input id=\"triggerTime\" type=\"text\" placeholder=\"11:59:58\" />
          </div>
          <div>
            <label>prewarm_minutes</label>
            <input id=\"prewarmMinutes\" type=\"number\" min=\"0\" max=\"120\" />
          </div>
          <div>
            <label>keepalive_interval_sec</label>
            <input id=\"keepaliveSec\" type=\"number\" min=\"5\" max=\"3600\" />
          </div>
        </div>

        <div class=\"row two-col\">
          <div>
            <label>max_attempts</label>
            <input id=\"maxAttempts\" type=\"number\" min=\"1\" max=\"5000\" />
          </div>
          <div>
            <label>interval_ms</label>
            <input id=\"intervalMs\" type=\"number\" min=\"50\" max=\"30000\" />
          </div>
        </div>

        <div class=\"row\">
          <label>账号收件人（逗号或换行分隔）</label>
          <textarea id=\"toAddrs\"></textarea>
        </div>

        <hr style=\"margin:16px 0;border:none;border-top:1px solid var(--border);\" />
        <h2>全局配置</h2>
        <div class=\"row three-col\">
          <div>
            <label>并发账号数 parallel_users</label>
            <input id=\"parallelUsers\" type=\"number\" min=\"1\" max=\"20\" />
          </div>
          <div>
            <label>SMTP Host</label>
            <input id=\"smtpHost\" type=\"text\" />
          </div>
          <div>
            <label>SMTP Port</label>
            <input id=\"smtpPort\" type=\"number\" min=\"1\" max=\"65535\" />
          </div>
        </div>

        <div class=\"row three-col\">
          <div>
            <label>SMTP User</label>
            <input id=\"smtpUser\" type=\"text\" />
          </div>
          <div>
            <label>SMTP Password</label>
            <input id=\"smtpPassword\" type=\"password\" />
          </div>
          <div>
            <label>From</label>
            <input id=\"fromAddr\" type=\"text\" />
          </div>
        </div>

        <div class=\"row two-col\">
          <label class=\"checkline\"><input id=\"emailEnabled\" type=\"checkbox\" />启用邮件通知</label>
          <label class=\"checkline\"><input id=\"useTls\" type=\"checkbox\" />SMTP TLS</label>
        </div>

        <div class=\"btns\">
          <button id=\"saveBtn\" class=\"primary\" type=\"button\">保存到 config.yaml</button>
        </div>
        <div id=\"status\" class=\"status\"></div>
      </div>
    </div>
  </div>

  <script>
    let slotTemplates = [];
    let users = [];
    let currentUserIndex = 0;
    let venueList = [];
    let globalConfig = {
      runtime: { parallel_users: 2 },
      email: {
        enabled: false,
        smtp_host: "",
        smtp_port: 465,
        smtp_user: "",
        smtp_password: "",
        from_addr: "",
        use_tls: true,
      },
    };

    const userListEl = document.getElementById("userList");
    const statusEl = document.getElementById("status");
    const venueSelect = document.getElementById("venueSelect");
    const fallbackAnySlotEl = document.getElementById("fallbackAnySlot");

    function setStatus(msg, type="") {
      statusEl.className = "status" + (type ? " " + type : "");
      statusEl.textContent = msg || "";
    }

    function parseAddrs(text) {
      return String(text || "")
        .split(/[\\n,;]/)
        .map((s) => s.trim())
        .filter(Boolean);
    }

    function fillVenueSelect(currentVenue) {
      venueSelect.innerHTML = "";
      for (const venue of venueList) {
        const opt = document.createElement("option");
        opt.value = venue;
        opt.textContent = venue;
        venueSelect.appendChild(opt);
      }
      if (currentVenue && venueList.includes(currentVenue)) {
        venueSelect.value = currentVenue;
      }
    }

    function currentUser() {
      return users[currentUserIndex];
    }

    function renderUserList() {
      userListEl.innerHTML = "";
      users.forEach((user, idx) => {
        const item = document.createElement("div");
        item.className = "user-item" + (idx === currentUserIndex ? " active" : "");
        item.onclick = () => {
          saveUserDraft();
          currentUserIndex = idx;
          renderAll();
        };
        const left = document.createElement("div");
        left.textContent = user.id || `user_${idx + 1}`;
        const pill = document.createElement("span");
        pill.className = "pill" + (user.enabled ? "" : " off");
        pill.textContent = user.enabled ? "ON" : "OFF";
        item.appendChild(left);
        item.appendChild(pill);
        userListEl.appendChild(item);
      });
    }

    function renderSlots() {
      const user = currentUser();
      const grid = document.getElementById("slotGrid");
      const orderEl = document.getElementById("slotOrder");
      grid.innerHTML = "";
      const selected = user.target.slot_priority || [];
      slotTemplates.forEach((slot) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "slot" + (selected.includes(slot) ? " active" : "");
        btn.textContent = slot;
        btn.onclick = () => {
          const idx = selected.indexOf(slot);
          if (idx >= 0) selected.splice(idx, 1);
          else selected.push(slot);
          renderSlots();
        };
        grid.appendChild(btn);
      });
      orderEl.textContent = selected.length
        ? "当前顺序：" + selected.map((s, i) => `${i + 1}.${s}`).join("  ")
        : "尚未选择时段";
    }

    function renderUserForm() {
      const user = currentUser();
      if (!user) return;
      document.getElementById("userId").value = user.id || "";
      document.getElementById("userEnabled").checked = !!user.enabled;
      document.getElementById("username").value = user.auth.username || "";
      document.getElementById("password").value = user.auth.password || "";
      document.getElementById("keyringService").value = user.auth.password_keyring_service || "";
      document.getElementById("keyringUsername").value = user.auth.password_keyring_username || "";
      document.getElementById("venueManual").value = user.target.venue_name || "";
      fillVenueSelect(user.target.venue_name || "");
      document.getElementById("dateStrategy").value = user.target.date_strategy || "next_week_same_weekday";
      document.getElementById("targetDate").value = user.target.target_date || "";
      document.getElementById("dateOffset").value = user.target.date_offset_days ?? 0;
      fallbackAnySlotEl.checked = user.target.fallback_any_slot !== false;
      document.getElementById("triggerTime").value = user.strategy.trigger_time || "";
      document.getElementById("prewarmMinutes").value = user.strategy.prewarm_minutes ?? 5;
      document.getElementById("keepaliveSec").value = user.strategy.keepalive_interval_sec ?? 30;
      document.getElementById("maxAttempts").value = user.strategy.max_attempts ?? 120;
      document.getElementById("intervalMs").value = user.strategy.interval_ms ?? 700;
      document.getElementById("toAddrs").value = (user.notify.to_addrs || []).join("\\n");
      renderSlots();
    }

    function renderGlobalForm() {
      document.getElementById("parallelUsers").value = globalConfig.runtime.parallel_users ?? 2;
      document.getElementById("emailEnabled").checked = !!globalConfig.email.enabled;
      document.getElementById("smtpHost").value = globalConfig.email.smtp_host || "";
      document.getElementById("smtpPort").value = globalConfig.email.smtp_port ?? 465;
      document.getElementById("smtpUser").value = globalConfig.email.smtp_user || "";
      document.getElementById("smtpPassword").value = globalConfig.email.smtp_password || "";
      document.getElementById("fromAddr").value = globalConfig.email.from_addr || "";
      document.getElementById("useTls").checked = !!globalConfig.email.use_tls;
    }

    function saveUserDraft() {
      const user = currentUser();
      if (!user) return;
      user.id = document.getElementById("userId").value.trim();
      user.enabled = !!document.getElementById("userEnabled").checked;
      user.auth.username = document.getElementById("username").value.trim();
      user.auth.password = document.getElementById("password").value;
      user.auth.password_keyring_service = document.getElementById("keyringService").value.trim() || null;
      user.auth.password_keyring_username = document.getElementById("keyringUsername").value.trim() || null;
      user.auth.max_login_rounds = Number(user.auth.max_login_rounds || 5);
      user.auth.max_captcha_retries_per_round = Number(user.auth.max_captcha_retries_per_round || 8);

      const venueManual = document.getElementById("venueManual").value.trim();
      const venueSelectValue = venueSelect.value || "";
      user.target.venue_name = venueManual || venueSelectValue;
      user.target.field_type = user.target.field_type || "健身房";
      user.target.date_strategy = document.getElementById("dateStrategy").value;
      user.target.target_date = document.getElementById("targetDate").value.trim() || null;
      user.target.date_offset_days = Number(document.getElementById("dateOffset").value || 0);
      user.target.fallback_any_slot = !!fallbackAnySlotEl.checked;

      user.strategy.trigger_time = document.getElementById("triggerTime").value.trim();
      user.strategy.prewarm_minutes = Number(document.getElementById("prewarmMinutes").value || 5);
      user.strategy.keepalive_interval_sec = Number(document.getElementById("keepaliveSec").value || 30);
      user.strategy.max_attempts = Number(document.getElementById("maxAttempts").value || 120);
      user.strategy.interval_ms = Number(document.getElementById("intervalMs").value || 700);
      user.strategy.jitter_ms = Number(user.strategy.jitter_ms || 200);

      user.notify.to_addrs = parseAddrs(document.getElementById("toAddrs").value);
    }

    function saveGlobalDraft() {
      globalConfig.runtime.parallel_users = Number(document.getElementById("parallelUsers").value || 2);
      globalConfig.email.enabled = !!document.getElementById("emailEnabled").checked;
      globalConfig.email.smtp_host = document.getElementById("smtpHost").value.trim();
      globalConfig.email.smtp_port = Number(document.getElementById("smtpPort").value || 465);
      globalConfig.email.smtp_user = document.getElementById("smtpUser").value.trim();
      globalConfig.email.smtp_password = document.getElementById("smtpPassword").value;
      globalConfig.email.from_addr = document.getElementById("fromAddr").value.trim();
      globalConfig.email.use_tls = !!document.getElementById("useTls").checked;
    }

    function renderAll() {
      if (!users.length) return;
      renderUserList();
      renderUserForm();
      renderGlobalForm();
    }

    function defaultUser(id) {
      return {
        id,
        enabled: true,
        auth: {
          username: "",
          password: "",
          password_keyring_service: "sjtu-gym-bot",
          password_keyring_username: null,
          max_login_rounds: 5,
          max_captcha_retries_per_round: 8,
        },
        target: {
          venue_name: "学生中心",
          field_type: "健身房",
          date_strategy: "next_week_same_weekday",
          target_date: null,
          fallback_any_slot: true,
          date_offset_days: 0,
          slot_priority: [],
        },
        strategy: {
          trigger_time: "11:59:58",
          prewarm_minutes: 5,
          keepalive_interval_sec: 30,
          max_attempts: 120,
          interval_ms: 700,
          jitter_ms: 200,
        },
        notify: {
          to_addrs: [],
        },
      };
    }

    async function loadConfig() {
      const resp = await fetch("/api/config");
      if (!resp.ok) throw new Error("读取配置失败");
      const data = await resp.json();
      slotTemplates = data.slot_templates || [];
      users = (data.users || []).map((u) => ({...defaultUser(u.id), ...u}));
      if (!users.length) users = [defaultUser("default")];
      globalConfig.runtime = data.runtime || { parallel_users: 2 };
      globalConfig.email = data.email || globalConfig.email;
      currentUserIndex = 0;
      renderAll();
    }

    async function refreshVenues() {
      const user = currentUser();
      if (!user) return;
      saveUserDraft();
      setStatus("正在拉取场馆列表...");
      const resp = await fetch(`/api/venues?user_id=${encodeURIComponent(user.id || "")}`);
      if (!resp.ok) {
        setStatus("拉取场馆失败，请手填场馆。", "err");
        return;
      }
      const data = await resp.json();
      venueList = data.venues || [];
      fillVenueSelect(user.target.venue_name || "");
      if (!venueList.length) {
        setStatus(data.error || "未获取到场馆，已切换手填。", "err");
      } else {
        setStatus("场馆列表已更新。", "ok");
      }
    }

    function validateBeforeSave() {
      if (!users.length) return "至少需要一个账号";
      const ids = new Set();
      for (const user of users) {
        if (!user.id) return "账号 ID 不能为空";
        if (ids.has(user.id)) return `账号 ID 重复: ${user.id}`;
        ids.add(user.id);
        if (user.enabled && !(user.target.slot_priority || []).length) {
          return `启用账号 ${user.id} 至少选择一个时段`;
        }
      }
      return "";
    }

    async function saveConfig() {
      saveUserDraft();
      saveGlobalDraft();
      const err = validateBeforeSave();
      if (err) {
        setStatus(err, "err");
        return;
      }

      const payload = {
        runtime: globalConfig.runtime,
        email: globalConfig.email,
        users,
      };

      const resp = await fetch("/api/config", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(payload),
      });
      if (!resp.ok) {
        const text = await resp.text();
        setStatus("保存失败：" + text, "err");
        return;
      }
      setStatus("保存成功，config.yaml 已更新。", "ok");
    }

    document.getElementById("addUserBtn").onclick = () => {
      saveUserDraft();
      const id = `user_${users.length + 1}`;
      users.push(defaultUser(id));
      currentUserIndex = users.length - 1;
      renderAll();
    };

    document.getElementById("removeUserBtn").onclick = () => {
      if (users.length <= 1) {
        setStatus("至少保留一个账号。", "err");
        return;
      }
      users.splice(currentUserIndex, 1);
      currentUserIndex = Math.max(0, Math.min(currentUserIndex, users.length - 1));
      renderAll();
    };

    document.getElementById("refreshVenue").onclick = refreshVenues;
    document.getElementById("saveBtn").onclick = saveConfig;

    (async () => {
      try {
        await loadConfig();
        await refreshVenues();
      } catch (e) {
        setStatus("初始化失败：" + (e.message || e), "err");
      }
    })();
  </script>
</body>
</html>
"""
