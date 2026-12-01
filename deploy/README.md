# Server deployment

Runs IB Gateway, the trading engine and the web UI with Docker Compose on an
always-on machine (spec §15). For a first test on your own computer, the
simpler setup in `docs/IB_CONNECTION_GUIDE.md` is enough.

## Go-live checklist

Work down the list; each stage runs at least the time shown before the next.

**Before the server**
- [ ] IB market data on the **live** account (the paper account shares it):
      US options (**OPRA**), US equities streaming, and **CBOE indexes** (live
      VIX, SPX/XSP: the spike watch and the VIX regime need them). Without
      option data the scanner finds nothing.
- [ ] IB paper login (Client Portal > Settings > Paper Trading Account).
- [ ] Slack app (section "Slack" below): `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`,
      `SLACK_CHANNEL`, `SLACK_APPROVER_IDS`.
- [ ] Optional: Telegram or email alerts (section "Alerts").
- [ ] Backup alarm in IB Client Portal: Excess Liquidity below your floor,
      sent to your phone (works even if the server is down).

**Stage 1: paper (1-2 weeks)**: `"mode": "paper"`, paper login, `READ_ONLY_API: "no"`.
- [ ] `python scripts/ib_check.py --account DU...` passes: connection,
      account values, margin what-if, option chains with Greeks.
- [ ] Logs show `NLV $... EL $... cushion ...%` every minute; Slack gets the
      10:00 opportunities digest and the 16:15 daily report.
- [ ] Orders fill or step down and cancel; each one is reported (filled /
      unfilled); a restart mid-order doesn't duplicate it.
- [ ] An approval request reaches Slack and the button works.
- [ ] Stop the engine for 5 minutes in market hours: the watchdog alerts.
- [ ] The weekly IB re-login (2FA on your phone) is approved and the bot reconnects.

**Stage 2: shadow on the live account (1 week)**: live login, `"mode": "shadow"`.
- [ ] The bot reads the real account and logs what it would do; nothing is sent.
- [ ] Compare its proposals (Opportunities, Premium timing, the digest) with
      what you would have done.
- [ ] If you hold shares at another broker: `data/config/external_holdings.json`
      (git-ignored) and the "Other broker" page show the calls to sell.

**Stage 3: approve (2+ weeks)**: `"mode": "approve"`, `"live_trading_enabled": true`
in `trading.json` **and** `TRADING_ALLOW_LIVE=yes` in `.env` (both keys).
- [ ] Every opening asks in Slack; rolls at 1 day to expiry and margin
      restoration (wings, emergency closes) go out on their own.

**Stage 4: auto**: `"mode": "auto"`.
- [ ] `auto_open_strategies: ["covered_call"]`: covered calls go out on their
      own; puts and spreads still ask. Add more only once the weekly reports
      and Premium timing hit rates look right.

**What the bot does on its own** (in every sending mode, through the risk gate):
margin restoration below the floor (wings: protective puts that turn naked puts
into spreads, no buy-backs unless in an emergency), rolls before assignment
(winged spreads roll as one 4-leg combo), the spike watch (an immediate scan on
a sharp move or a VIX jump), and the reports (daily, weekly, every fill).

## 1. Server

**Quickest (AWS Lightsail, $12/month):** create a Linux/Unix instance, OS only
**Ubuntu 24.04**, region **Virginia (us-east-1)**, the **2 GB** plan. Under
"Add launch script", paste the contents of `deploy/server-setup.sh`: it installs
Docker, adds swap, downloads and builds the bot. After about 10 minutes
`/home/ubuntu/SETUP_DONE` exists; continue at step 2 (the repository is already
in `~/Options-Analyzer`, the env files already copied). In the instance's
Networking tab, remove the HTTP (80) rule: only SSH (22) is needed.

**Cheaper (Hetzner CX23, about €6/month, Germany, when available):** Ubuntu
24.04, and paste the same script under "Cloud config" / user data, or run it
as root after logging in (it then installs into `/root/Options-Analyzer`).

Any other provider:
- Small Linux VM (2 vCPU, 4 GB RAM), ideally in US-East, close to IB.
- Install Docker and the Compose plugin.
- Install **Tailscale** (or another VPN) so you can reach the web UI privately.
  Don't open ports 5000 or 5900 to the internet.

## 2. Configure
```bash
git clone https://github.com/gRaytan/Options-Analyzer.git && cd Options-Analyzer
cp .env.example .env                              # TRADING_ACCOUNT_ID=DU...
cp deploy/gateway.env.example deploy/gateway.env  # IB paper username/password
chmod 600 .env deploy/gateway.env
```

## 3. Start
```bash
docker compose up -d --build
docker compose logs -f trading-engine     # expect "NLV $... EL $... cushion ...%"
docker compose ps                         # trading-engine should become "healthy"
```

On first login and about weekly afterwards, IB asks for **2FA**: approve it in
the IB Key app on your phone. To watch the Gateway screen, open a VNC client
to `127.0.0.1:5900` through the VPN or an SSH tunnel
(`ssh -L 5900:127.0.0.1:5900 server`).

## 4. Ports and safety
| Port | Where | Purpose |
|---|---|---|
| 4004 / 4003 | compose network only | API relay to Gateway (paper / live) |
| 5000 | 127.0.0.1 on the server | Web UI |
| 5900 | 127.0.0.1 on the server | Gateway VNC screen |

- `READ_ONLY_API: "yes"` makes IB block orders at the source. It stays on through Stage 2 (spec §11).
- The engine also connects read-only, and refuses to trade a live account until mode gating (plan T28).
- Secrets live only in `.env` and `deploy/gateway.env` on the server (both gitignored).

## 5. Switching to live (later, still read-only)
In `deploy/gateway.env`, set `TRADING_MODE=live` and the live username and password. In
`docker-compose.yml`, set `IB_PORT: "4003"` for both services. In `.env`, set the live `U...` account.

## Slack: alerts and Approve / Reject buttons
Every alert goes to one Slack channel, and each approval request (rebuild plan, hedge, trades in `approve` mode) gets **Approve** and **Reject** buttons. The app uses Socket Mode: it connects out to Slack, so no port is opened on the server.

1. Go to api.slack.com/apps → **Create New App** → From scratch, in your workspace.
2. **Socket Mode:** turn it on and create an app-level token with the `connections:write` scope. That's `SLACK_APP_TOKEN` (`xapp-...`).
3. **Interactivity & Shortcuts:** turn it on. No URL is needed with Socket Mode.
4. **OAuth & Permissions:** add the bot scope `chat:write`, install the app to the workspace, and copy the Bot User OAuth Token. That's `SLACK_BOT_TOKEN` (`xoxb-...`).
5. Create a private channel (e.g. `#options-bot`), invite the app (`/invite @YourApp`), and copy the channel ID (channel name → About). That's `SLACK_CHANNEL`.
6. Your member ID: click your profile → ⋮ → **Copy member ID**. That's `SLACK_APPROVER_IDS`. Only these users can press the buttons.
7. Put the four values in `.env`, then run `docker compose up -d`.

An approved order still goes through the bot's risk gate (margin, crash test) before it reaches IB.

## Watchdog and backups
The `watchdog` service runs on its own, so it keeps working if the engine crashes:

- **Engine down:** no heartbeat for 3 minutes in market hours (09:00-16:30 ET) sends a **critical** alert, repeated every 15 minutes until it's back. Outside hours the limit is 30 minutes.
- **IB disconnected:** the engine is running but has had no IB connection for 10 minutes in market hours. That's usually the weekly IB Key re-login: approve it on your phone.
- **Nightly backup** at 02:00 ET: the journal (a consistent SQLite copy) and `data/config` go to `data/backups/YYYY-MM-DD/`, and the last 14 days are kept. **Also copy `data/backups` off the server**, for example with rclone to cloud storage or a synced folder.

**Independent backup alarm (do this once):** in IB Client Portal, set an account alert on Excess Liquidity, for example below $120,000, sent to your phone. It works even if the server, the bot and the watchdog are all down.

To restore a backup: stop the engine, copy `data/backups/<day>/journal.db` to `data/trading/journal.db`, and start the engine again. It reconciles with IB on start.

## Updating the Gateway image
The image tag is pinned. To update it, choose a newer tag from
`ghcr.io/gnzsnz/ib-gateway` that's at least two weeks old, change it in
`docker-compose.yml`, and redeploy outside market hours.

## Alerts (email and phone)
Add any of these to `.env` on the server (see `.env.example`), then run `docker compose up -d`:

- **Telegram (push to your phone, free):** message @BotFather in Telegram and create a bot to get a token. Then send your bot any message, and open `https://api.telegram.org/bot<TOKEN>/getUpdates` to find your chat ID. Set `ALERT_TELEGRAM_TOKEN` and `ALERT_TELEGRAM_CHAT_ID`.
- **Email (SMTP):** set `ALERT_SMTP_HOST`, `ALERT_SMTP_PORT`, `ALERT_SMTP_USER`, `ALERT_SMTP_PASSWORD`, `ALERT_EMAIL_FROM` and `ALERT_EMAIL_TO`. For Gmail, use an app password, not your account password.

What you'll get: the **daily report** after the close (always delivered); **critical** alerts for margin breach or emergency, for any halt, and when the watchdog finds the engine down; **warnings** for margin warning, IB unreachable (often the weekly 2FA) and risk budget exceeded. By default info alerts go to the log only; set `alerts.min_level` in `data/config/trading.json` to change that. The same alert repeats at most every 15 minutes unless it gets worse.
