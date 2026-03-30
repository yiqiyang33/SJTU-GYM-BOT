# SJTU Gym Auto Booking Bot

Python + Playwright automation script for SJTU sports platform booking flow.

## 1) Environment (Conda)

```bash
conda env create -f environment.yml
conda activate sjtu-gym-bot
playwright install chromium
```

## 2) Configure

Create your local config from template, then edit it:

```bash
cp config.example.yaml config.yaml
```

Key fields:

- `users[]`: multi-account config (`id/enabled/auth/target/strategy/notify.to_addrs`)
- `runtime.parallel_users`: concurrent users, default `2`
- `runtime.scheduler`: cron scheduler config (`enabled`, `daily_time`)
- `notify.email`: global SMTP sender config (shared by all users)
- `users[].notify.to_addrs`: per-user recipients
- `users[].strategy.until_success_timeout_minutes`: timeout for `run-until-success`, default `120`
- Recommended: keep config in `users[]` only (no duplicate top-level `auth/target/strategy`)
- Backward compatible: if `users[]` is missing, top-level `auth/target/strategy` is treated as one implicit user (`id=default`)

Booking behavior:

- In each attempt, slots are tried in `slot_priority` order.
- Once any slot is truly booked, this account stops immediately for the day.
- If all preferred slots fail and `fallback_any_slot=true`, bot tries any available slot (earliest first).
- If `fallback_any_slot=false`, bot only retries configured priority slots until `max_attempts`.

## 3) Run

```bash
python -m gym_bot login-test --config config.yaml
python -m gym_bot dry-run --config config.yaml
python -m gym_bot run --config config.yaml
python -m gym_bot scheduled-run --config config.yaml
python -m gym_bot run-until-success --config config.yaml --target-date 2026-03-31
python -m gym_bot run --config config.yaml --user-id user_a
python -m gym_bot scheduled-run --config config.yaml --user-id user_a
python -m gym_bot run-until-success --config config.yaml --user-id user_a --target-date 2026-03-31 --timeout-minutes 120
python -m gym_bot config-ui --config config.yaml --host 127.0.0.1 --port 8787
```

Output JSON includes aggregated `users[]` per-account result.

### `run.sh`

```bash
bash run.sh
bash run.sh --verbose
```

Cron example (daily 11:55, direct conda):

```bash
55 11 * * * /bin/bash -lc 'cd /Users/yiqiyang/Documents/code/gym && /opt/anaconda3/bin/conda run --live-stream -n sjtu-gym-bot python -m gym_bot scheduled-run --config config.yaml' >> /Users/yiqiyang/Documents/code/gym/cron.log 2>&1
```

If using keyring:

```bash
python -m gym_bot keyring-set --service sjtu-gym-bot --username <your_jaccount_username>
```

## 4) Config UI

Start local web console:

```bash
python -m gym_bot config-ui --config config.yaml --host 127.0.0.1 --port 8787
```

Open `http://127.0.0.1:8787`.

UI supports:

- Multi-user management: add/remove/switch/enable users
- Per-user edit: jaccount, venue, slots, date/trigger strategy, recipients
- Global edit: SMTP + `parallel_users`
- Scheduler edit: daily cron time (`runtime.scheduler.daily_time`) and enable switch
- Scheduler ops: check status / apply to crontab / remove from crontab
- Save directly to `config.yaml`
- Frontend/backend separation: backend APIs in `gym_bot/config_ui.py`, frontend assets in `gym_bot/webui/` (`index.html`, `app.js`, `styles.css`)

## 5) Modes

- `login-test`: validate automated login with captcha OCR + retries
- `dry-run`: login + locate venue/type/date/slot state, no order submission
- `run`: start booking immediately
- `scheduled-run`: prewarm + keepalive, start booking at trigger time
- `run-until-success`: login once, then retry booking until success or timeout
- `config-ui`: local web console

## 6) Artifacts

Failure snapshots are under `artifacts/<run_id>/`.

- screenshot (`*.png`)
- page source (`*.html`)
- metadata (`*.json`)

Auto-cleanup config:

- `runtime.artifacts_cleanup_enabled` default `true`
- `runtime.artifacts_retention_days` default `7`
- `runtime.artifacts_max_runs` default `120`

## 7) Notes

- This project does not automate external payment flow.
- For `next_week_same_weekday`, availability is usually released after `12:00` local time.
- Please use it responsibly and comply with platform rules.
