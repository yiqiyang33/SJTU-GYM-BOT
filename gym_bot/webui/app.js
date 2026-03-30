let slotTemplates = [];
let users = [];
let currentUserIndex = 0;
let venueList = [];

const defaultRuntime = {
  parallel_users: 2,
  scheduler: {
    enabled: false,
    daily_time: "11:55",
  },
};

const defaultEmail = {
  enabled: false,
  smtp_host: "",
  smtp_port: 465,
  smtp_user: "",
  smtp_password: "",
  from_addr: "",
  use_tls: true,
};

const globalConfig = {
  runtime: { ...defaultRuntime },
  email: { ...defaultEmail },
};

const userListEl = document.getElementById("userList");
const statusEl = document.getElementById("status");
const venueSelectEl = document.getElementById("venueSelect");
const fallbackAnySlotEl = document.getElementById("fallbackAnySlot");
const schedulerStatusEl = document.getElementById("schedulerStatus");
const schedulerCommandEl = document.getElementById("schedulerCommand");

function setStatus(msg, type = "") {
  statusEl.className = "status" + (type ? ` ${type}` : "");
  statusEl.textContent = msg || "";
}

function setSchedulerStatus(msg, type = "") {
  schedulerStatusEl.className = "muted" + (type ? ` ${type}` : "");
  schedulerStatusEl.textContent = msg || "";
}

function parseAddrs(text) {
  return String(text || "")
    .split(/[\n,;]/)
    .map((s) => s.trim())
    .filter(Boolean);
}

function parseErrorText(text, fallback) {
  if (!text) return fallback;
  try {
    const data = JSON.parse(text);
    if (data && typeof data.detail === "string" && data.detail) {
      return data.detail;
    }
  } catch (_) {
    // ignore json parsing issue
  }
  return text;
}

function fillVenueSelect(currentVenue) {
  venueSelectEl.innerHTML = "";
  for (const venue of venueList) {
    const opt = document.createElement("option");
    opt.value = venue;
    opt.textContent = venue;
    venueSelectEl.appendChild(opt);
  }
  if (currentVenue && venueList.includes(currentVenue)) {
    venueSelectEl.value = currentVenue;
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

  const selected = Array.isArray(user.target.slot_priority) ? user.target.slot_priority : [];
  user.target.slot_priority = selected;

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

  document.getElementById("triggerTime").value = user.strategy.trigger_time || "11:59:58";
  document.getElementById("prewarmMinutes").value = user.strategy.prewarm_minutes ?? 5;
  document.getElementById("keepaliveSec").value = user.strategy.keepalive_interval_sec ?? 30;
  document.getElementById("maxAttempts").value = user.strategy.max_attempts ?? 120;
  document.getElementById("intervalMs").value = user.strategy.interval_ms ?? 700;
  document.getElementById("untilSuccessTimeoutMinutes").value =
    user.strategy.until_success_timeout_minutes ?? 120;

  document.getElementById("toAddrs").value = (user.notify.to_addrs || []).join("\n");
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

  const scheduler = globalConfig.runtime.scheduler || defaultRuntime.scheduler;
  document.getElementById("schedulerEnabled").checked = !!scheduler.enabled;
  document.getElementById("schedulerDailyTime").value = scheduler.daily_time || "11:55";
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
      until_success_timeout_minutes: 120,
    },
    notify: {
      to_addrs: [],
    },
  };
}

function mergeUserWithDefault(rawUser) {
  const base = defaultUser(rawUser.id || "default");
  return {
    ...base,
    ...rawUser,
    auth: {
      ...base.auth,
      ...(rawUser.auth || {}),
    },
    target: {
      ...base.target,
      ...(rawUser.target || {}),
      slot_priority: [...(rawUser.target?.slot_priority || base.target.slot_priority)],
    },
    strategy: {
      ...base.strategy,
      ...(rawUser.strategy || {}),
    },
    notify: {
      ...base.notify,
      ...(rawUser.notify || {}),
      to_addrs: [...(rawUser.notify?.to_addrs || base.notify.to_addrs)],
    },
  };
}

function saveUserDraft() {
  const user = currentUser();
  if (!user) return;

  user.id = document.getElementById("userId").value.trim();
  user.enabled = !!document.getElementById("userEnabled").checked;

  user.auth.username = document.getElementById("username").value.trim();
  user.auth.password = document.getElementById("password").value;
  user.auth.password_keyring_service =
    document.getElementById("keyringService").value.trim() || null;
  user.auth.password_keyring_username =
    document.getElementById("keyringUsername").value.trim() || null;
  user.auth.max_login_rounds = Number(user.auth.max_login_rounds || 5);
  user.auth.max_captcha_retries_per_round = Number(user.auth.max_captcha_retries_per_round || 8);

  const venueManual = document.getElementById("venueManual").value.trim();
  const venueSelectValue = venueSelectEl.value || "";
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
  user.strategy.until_success_timeout_minutes = Number(
    document.getElementById("untilSuccessTimeoutMinutes").value || 120
  );
  user.strategy.jitter_ms = Number(user.strategy.jitter_ms || 200);

  user.notify.to_addrs = parseAddrs(document.getElementById("toAddrs").value);
}

function saveGlobalDraft() {
  globalConfig.runtime.parallel_users = Number(document.getElementById("parallelUsers").value || 2);
  globalConfig.runtime.scheduler = {
    enabled: !!document.getElementById("schedulerEnabled").checked,
    daily_time: (document.getElementById("schedulerDailyTime").value || "11:55").trim(),
  };

  globalConfig.email.enabled = !!document.getElementById("emailEnabled").checked;
  globalConfig.email.smtp_host = document.getElementById("smtpHost").value.trim();
  globalConfig.email.smtp_port = Number(document.getElementById("smtpPort").value || 465);
  globalConfig.email.smtp_user = document.getElementById("smtpUser").value.trim();
  globalConfig.email.smtp_password = document.getElementById("smtpPassword").value;
  globalConfig.email.from_addr = document.getElementById("fromAddr").value.trim();
  globalConfig.email.use_tls = !!document.getElementById("useTls").checked;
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
    if (
      !Number.isFinite(user.strategy.until_success_timeout_minutes) ||
      user.strategy.until_success_timeout_minutes < 1 ||
      user.strategy.until_success_timeout_minutes > 1440
    ) {
      return `账号 ${user.id} 的 until_success_timeout_minutes 必须在 1 到 1440 之间`;
    }
  }

  const timeValue = globalConfig.runtime.scheduler?.daily_time || "";
  if (timeValue && !/^([01]\d|2[0-3]):([0-5]\d)$/.test(timeValue)) {
    return `daily_time 格式错误: ${timeValue}`;
  }

  return "";
}

async function loadConfig() {
  const resp = await fetch("/api/config");
  if (!resp.ok) {
    throw new Error("读取配置失败");
  }

  const data = await resp.json();
  slotTemplates = data.slot_templates || [];
  users = (data.users || []).map((u) => mergeUserWithDefault(u));
  if (!users.length) users = [defaultUser("default")];

  globalConfig.runtime = {
    ...defaultRuntime,
    ...(data.runtime || {}),
    scheduler: {
      ...defaultRuntime.scheduler,
      ...((data.runtime && data.runtime.scheduler) || {}),
    },
  };
  globalConfig.email = {
    ...defaultEmail,
    ...(data.email || {}),
  };

  currentUserIndex = 0;
  renderAll();
}

function renderSchedulerStatus(data) {
  const lines = [];
  lines.push(`安装状态: ${data.installed ? "已安装" : "未安装"}`);
  lines.push(`匹配期望: ${data.matches_expected ? "是" : "否"}`);
  lines.push(`托管条目数: ${data.managed_entry_count}`);
  if (data.installed_line) lines.push(`当前任务: ${data.installed_line}`);
  if (data.error) lines.push(`错误: ${data.error}`);
  setSchedulerStatus(lines.join("\n"), data.error ? "err" : "");
  schedulerCommandEl.value = data.scheduled_command || "";
}

async function refreshSchedulerStatus() {
  saveGlobalDraft();
  const resp = await fetch("/api/scheduler/status");
  if (!resp.ok) {
    const text = await resp.text();
    setSchedulerStatus(parseErrorText(text, "读取任务状态失败"), "err");
    return;
  }

  const data = await resp.json();
  renderSchedulerStatus(data);
}

async function applyScheduler() {
  saveGlobalDraft();
  const saveResp = await fetch("/api/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      runtime: globalConfig.runtime,
      email: globalConfig.email,
      users,
    }),
  });

  if (!saveResp.ok) {
    const text = await saveResp.text();
    setStatus(`保存配置失败：${parseErrorText(text, "unknown")}`, "err");
    return;
  }

  const resp = await fetch("/api/scheduler/apply", { method: "POST" });
  if (!resp.ok) {
    const text = await resp.text();
    setSchedulerStatus(parseErrorText(text, "应用系统任务失败"), "err");
    return;
  }

  const data = await resp.json();
  renderSchedulerStatus(data);
  setStatus("已应用到系统任务（crontab）。", "ok");
}

async function removeScheduler() {
  const resp = await fetch("/api/scheduler/remove", { method: "POST" });
  if (!resp.ok) {
    const text = await resp.text();
    setSchedulerStatus(parseErrorText(text, "移除系统任务失败"), "err");
    return;
  }

  const data = await resp.json();
  renderSchedulerStatus(data);
  setStatus("已移除系统任务（crontab）。", "ok");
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
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });

  if (!resp.ok) {
    const text = await resp.text();
    setStatus(`保存失败：${parseErrorText(text, "unknown")}`, "err");
    return;
  }

  setStatus("保存成功，config.yaml 已更新。", "ok");
  await refreshSchedulerStatus();
}

function bindEvents() {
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
  document.getElementById("refreshSchedulerBtn").onclick = refreshSchedulerStatus;
  document.getElementById("applySchedulerBtn").onclick = applyScheduler;
  document.getElementById("removeSchedulerBtn").onclick = removeScheduler;
}

(async () => {
  bindEvents();
  try {
    await loadConfig();
    await Promise.all([refreshVenues(), refreshSchedulerStatus()]);
  } catch (e) {
    const msg = e && e.message ? e.message : String(e);
    setStatus(`初始化失败：${msg}`, "err");
  }
})();
