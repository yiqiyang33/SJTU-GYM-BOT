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

Edit `config.yaml`:

- `auth.username`, `auth.password`
- Optional keyring mode: keep `auth.password` empty and set:
  - `auth.password_keyring_service`
  - `auth.password_keyring_username` (defaults to `auth.username`)
- `target.venue_name` default `南洋北苑健身房`
- `target.field_type` default `健身房`
- `target.date_strategy` default `next_week_same_weekday`
- `target.target_date` optional (`YYYY-MM-DD`), overrides strategy
- `target.date_offset_days` used when `target.date_strategy=offset_days`
- `target.slot_priority` in descending preference
- `target.fallback_any_slot` default `true` (if selected slots fail, try earliest available slot of that day)
- `strategy.trigger_time` for fixed-time booking trigger
- `strategy.prewarm_minutes` default `5` (prewarm login before trigger)
- `strategy.keepalive_interval_sec` default `30` (session keepalive interval)
- `runtime.artifacts_cleanup_enabled` default `true` (auto clean old run artifacts)
- `runtime.artifacts_retention_days` default `7` (delete runs older than N days)
- `runtime.artifacts_max_runs` default `120` (keep at most N recent run folders)
- `notify.send_on_success`, `notify.send_on_terminal_failure`
- `notify.email.*` for SMTP email notification

## 3) Run

```bash
python -m gym_bot login-test --config config.yaml
python -m gym_bot dry-run --config config.yaml
python -m gym_bot run --config config.yaml
python -m gym_bot scheduled-run --config config.yaml
python -m gym_bot config-ui --config config.yaml --host 127.0.0.1 --port 8787
```

### `run.sh` (recommended with cron)

```bash
bash run.sh
bash run.sh --verbose
```

Cron example (daily 11:50):

```bash
50 11 * * * cd /Users/yiqiyang/Documents/code/gym && bash run.sh >> cron.log 2>&1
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

Open `http://127.0.0.1:8787` in browser.

- Venue list: real-time fetch after login (fallback to manual input if fetch fails)
- Slots: fixed template `07:00-08:00` ~ `21:00-22:00`; click order is booking priority
- Save writes directly to `config.yaml`
- Fallback switch controls `target.fallback_any_slot`

## 5) Modes

- `login-test`: only validates automated login with captcha OCR + retries.
- `dry-run`: login + locate venue/type/date/slot visibility; no order submission.
- `run`: full flow to order creation boundary (no payment automation). Success requires real order evidence.
- `scheduled-run`: wait until prewarm window, login + keep session alive, then start booking at trigger_time.
- `config-ui`: launch local web console for editing venue/slots/fallback.

## 6) Artifacts

Failure snapshots are saved under `artifacts/<run_id>/`:

- screenshot (`*.png`)
- page source (`*.html`)
- metadata (`*.json`)

## 7) Notes

- This project does not automate external payment flow.
- Captcha/login flow can change; update selectors/OCR logic accordingly.
- For `next_week_same_weekday`, platform availability is usually released after `12:00` local time on the current day.
- Please use it responsibly and comply with platform rules.

## 8) Email Notify Example

```yaml
notify:
  enable_console: true
  send_on_success: true
  send_on_terminal_failure: true
  webhook_url: null
  email:
    enabled: true
    smtp_host: "smtp.qq.com"
    smtp_port: 465
    smtp_user: "your_sender@example.com"
    smtp_password: "smtp_auth_code"
    from_addr: "your_sender@example.com"
    to_addrs:
      - "your_receiver@example.com"
    use_tls: true
```
