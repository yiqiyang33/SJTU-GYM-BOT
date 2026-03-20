from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, field_validator
from playwright.sync_api import sync_playwright

from gym_bot.bot import GymBookingBot
from gym_bot.config import AppConfig, load_config
from gym_bot.credentials import CredentialError, resolve_credentials


SLOT_TEMPLATES = [f"{hour:02d}:00-{hour + 1:02d}:00" for hour in range(7, 22)]
SLOT_PATTERN = re.compile(r"^\d{2}:\d{2}-\d{2}:\d{2}$")


class ConfigUpdateRequest(BaseModel):
    venue_name: str
    slot_priority: list[str]
    fallback_any_slot: bool = True

    @field_validator("venue_name")
    @classmethod
    def validate_venue_name(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("venue_name cannot be empty")
        return text

    @field_validator("slot_priority")
    @classmethod
    def validate_slot_priority(cls, value: list[str]) -> list[str]:
        cleaned = []
        seen = set()
        for item in value:
            slot = str(item).strip()
            if not slot:
                continue
            if not SLOT_PATTERN.fullmatch(slot):
                raise ValueError(f"invalid slot format: {slot}")
            if slot in seen:
                continue
            seen.add(slot)
            cleaned.append(slot)
        if not cleaned:
            raise ValueError("slot_priority cannot be empty")
        return cleaned


def create_app(config_path: str | Path) -> FastAPI:
    cfg_path = Path(config_path).expanduser().resolve()
    app = FastAPI(title="Gym Config UI", version="1.0.0")

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return _index_html()

    @app.get("/api/config")
    def get_config() -> dict[str, Any]:
        cfg = load_config(cfg_path)
        return {
            "target": {
                "venue_name": cfg.target.venue_name,
                "slot_priority": cfg.target.slot_priority,
                "fallback_any_slot": cfg.target.fallback_any_slot,
            },
            "slot_templates": SLOT_TEMPLATES,
        }

    @app.get("/api/venues")
    def get_venues() -> dict[str, Any]:
        try:
            cfg = resolve_credentials(load_config(cfg_path))
        except (FileNotFoundError, CredentialError, ValueError) as exc:
            return {
                "venues": [],
                "manual_input_allowed": True,
                "error": f"配置/凭据错误：{exc}",
            }

        try:
            venues = _fetch_venues(cfg)
        except Exception as exc:
            return {
                "venues": [],
                "manual_input_allowed": True,
                "error": f"实时拉取场馆失败：{exc}",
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
        target = raw.setdefault("target", {})
        if not isinstance(target, dict):
            raise HTTPException(status_code=400, detail="invalid target config shape")

        target["venue_name"] = payload.venue_name
        target["slot_priority"] = payload.slot_priority
        target["fallback_any_slot"] = payload.fallback_any_slot
        _atomic_save_yaml(cfg_path, raw)
        return {"success": True}

    return app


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
    script = """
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
        .replace(/\\s+/g, ' ')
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
          .split(/[\\n\\r]/)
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
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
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
    body { margin: 0; font-family: "PingFang SC", "Noto Sans CJK SC", sans-serif; background: linear-gradient(180deg, #f8fbfd 0%, #eef3f6 100%); color: var(--text); }
    .wrap { max-width: 900px; margin: 28px auto; padding: 0 16px; }
    .card { background: var(--card); border: 1px solid var(--border); border-radius: 14px; padding: 18px; box-shadow: 0 8px 20px rgba(14,107,168,0.08); }
    h1 { margin: 0 0 12px; font-size: 24px; }
    .muted { color: var(--muted); font-size: 14px; }
    .row { margin-top: 16px; }
    label { display: block; margin-bottom: 8px; font-weight: 600; }
    select, input[type=text] { width: 100%; border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; font-size: 14px; box-sizing: border-box; }
    .btns { display: flex; gap: 10px; margin-top: 12px; flex-wrap: wrap; }
    button { border: 0; border-radius: 10px; padding: 10px 14px; cursor: pointer; font-weight: 600; }
    .primary { background: var(--primary); color: #fff; }
    .ghost { background: #e7eef4; color: #10344b; }
    .slot-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(130px, 1fr)); gap: 8px; margin-top: 10px; }
    .slot { background: #e8f1f7; color: #0d2f45; border: 1px solid #c7dae8; border-radius: 10px; padding: 8px 10px; font-size: 13px; }
    .slot.active { background: #0e6ba8; color: #fff; border-color: #0e6ba8; }
    .selected { margin-top: 10px; min-height: 26px; font-size: 13px; color: var(--muted); }
    .status { margin-top: 10px; font-size: 13px; white-space: pre-wrap; }
    .status.ok { color: var(--ok); }
    .status.err { color: var(--err); }
    .checkline { display: flex; align-items: center; gap: 8px; font-size: 14px; }
    .hidden { display: none; }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="card">
      <h1>Gym 配置控制台</h1>
      <div class="muted">本页仅编辑：场馆、slot 优先级（按点击顺序）、任意时段兜底开关。</div>

      <div class="row">
        <label>场馆（实时拉取）</label>
        <select id="venueSelect"></select>
        <div class="btns">
          <button id="refreshVenue" class="ghost" type="button">刷新场馆列表</button>
          <button id="useManual" class="ghost" type="button">手动输入场馆</button>
        </div>
        <input id="venueManual" class="hidden" type="text" placeholder="例如：学生中心" />
      </div>

      <div class="row">
        <label>时段选择（点击顺序即抢位优先级）</label>
        <div id="slotGrid" class="slot-grid"></div>
        <div id="selectedSlots" class="selected"></div>
      </div>

      <div class="row">
        <label class="checkline">
          <input id="fallbackAnySlot" type="checkbox" />
          选中 slots 失败后，自动抢当天任意可用时段（最早优先）
        </label>
      </div>

      <div class="row">
        <button id="saveBtn" class="primary" type="button">保存到 config.yaml</button>
        <div id="status" class="status"></div>
      </div>
    </div>
  </div>

  <script>
    let slotTemplates = [];
    let selectedSlots = [];
    let manualMode = false;

    const venueSelect = document.getElementById("venueSelect");
    const venueManual = document.getElementById("venueManual");
    const selectedSlotsEl = document.getElementById("selectedSlots");
    const slotGrid = document.getElementById("slotGrid");
    const fallbackAnySlot = document.getElementById("fallbackAnySlot");
    const statusEl = document.getElementById("status");

    function setStatus(msg, type="") {
      statusEl.className = "status" + (type ? " " + type : "");
      statusEl.textContent = msg || "";
    }

    function toggleManualMode(enabled) {
      manualMode = enabled;
      venueManual.classList.toggle("hidden", !enabled);
      venueSelect.disabled = enabled;
    }

    function renderSlots() {
      slotGrid.innerHTML = "";
      for (const slot of slotTemplates) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "slot" + (selectedSlots.includes(slot) ? " active" : "");
        btn.textContent = slot;
        btn.onclick = () => {
          const idx = selectedSlots.indexOf(slot);
          if (idx >= 0) selectedSlots.splice(idx, 1);
          else selectedSlots.push(slot);
          renderSlots();
        };
        slotGrid.appendChild(btn);
      }
      selectedSlotsEl.textContent = selectedSlots.length
        ? "当前优先级：" + selectedSlots.map((s, i) => `${i + 1}.${s}`).join("  ")
        : "尚未选择时段";
    }

    function setVenueOptions(venues, currentVenue) {
      venueSelect.innerHTML = "";
      for (const venue of venues) {
        const opt = document.createElement("option");
        opt.value = venue;
        opt.textContent = venue;
        venueSelect.appendChild(opt);
      }
      if (currentVenue && venues.includes(currentVenue)) {
        venueSelect.value = currentVenue;
      } else if (currentVenue) {
        venueManual.value = currentVenue;
      }
    }

    async function loadConfig() {
      const resp = await fetch("/api/config");
      if (!resp.ok) throw new Error("读取配置失败");
      const data = await resp.json();
      slotTemplates = data.slot_templates || [];
      selectedSlots = [...(data.target.slot_priority || [])];
      fallbackAnySlot.checked = !!data.target.fallback_any_slot;
      venueManual.value = data.target.venue_name || "";
      renderSlots();
      return data.target.venue_name || "";
    }

    async function refreshVenues(currentVenue) {
      setStatus("正在拉取场馆列表...");
      const resp = await fetch("/api/venues");
      if (!resp.ok) {
        toggleManualMode(true);
        setStatus("拉取场馆失败，请手动输入。", "err");
        return;
      }
      const data = await resp.json();
      const venues = data.venues || [];
      if (!venues.length) {
        toggleManualMode(true);
        setStatus(data.error || "未获取到场馆，已切换为手动输入。", "err");
        return;
      }
      setVenueOptions(venues, currentVenue);
      toggleManualMode(false);
      setStatus("场馆列表已更新。", "ok");
    }

    async function saveConfig() {
      setStatus("");
      const venueName = (manualMode ? venueManual.value : venueSelect.value || venueManual.value).trim();
      if (!venueName) {
        setStatus("场馆名不能为空。", "err");
        return;
      }
      if (!selectedSlots.length) {
        setStatus("请至少选择一个时段。", "err");
        return;
      }

      const payload = {
        venue_name: venueName,
        slot_priority: selectedSlots,
        fallback_any_slot: fallbackAnySlot.checked,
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

    document.getElementById("refreshVenue").onclick = async () => {
      await refreshVenues((manualMode ? venueManual.value : venueSelect.value).trim());
    };
    document.getElementById("useManual").onclick = () => toggleManualMode(true);
    document.getElementById("saveBtn").onclick = saveConfig;

    (async () => {
      try {
        const currentVenue = await loadConfig();
        await refreshVenues(currentVenue);
      } catch (e) {
        toggleManualMode(true);
        setStatus("初始化失败：" + (e.message || e), "err");
      }
    })();
  </script>
</body>
</html>
"""
