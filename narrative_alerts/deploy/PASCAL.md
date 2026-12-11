# Deploy brief for the server agent (Pascal)

Goal: run **Narrative Alerts** 24/7 on the Jotaxiom server, behind HTTPS, with Telegram and phone push working,
and retire the old Telegram trading bot so it stops using the same bot token.

Rules: never print, paste or commit secrets (API keys, bot token, VAPID private key, ADMIN_TOKEN). Put them only in `.env`
(mode 600). Report back with the checklist at the end, without secret values.

## 0. Find what is running now (report it, change nothing yet)
```bash
hostname; whoami; python3 --version
systemctl list-units --type=service --state=running | grep -Ei 'bot|axiom|jotax|launch|copy|telegram|recorder|api'
ps aux | grep -Ei 'python|node' | grep -v grep
sudo ss -ltnp | grep -E ':(80|443|3000|3001|8080|8090)\b'
ls /etc/caddy/Caddyfile /etc/nginx/sites-enabled 2>/dev/null
```
- Which service is the old E/F trading bot (the one that writes trades_E / trades_F, bot.log, ia_decisions)? Its folder and unit name?
- Does it use `TELEGRAM_BOT_TOKEN` (grep its `.env` for the variable NAME only, do not show the value)?
- Which reverse proxy serves `5.222.6.238.sslip.io` (Caddy or nginx)?

## 1. Code
```bash
sudo mkdir -p /opt/jotaxiom && sudo chown $USER /opt/jotaxiom
git clone -b claude/sweet-darwin-1kiulz https://github.com/jeangarito/Jotaxiom /opt/jotaxiom   # or git fetch + checkout if it exists
cd /opt/jotaxiom/narrative_alerts
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests -t .      # must print OK (16 tests)
```

## 2. Settings
```bash
cp .env.example .env && chmod 600 .env
.venv/bin/python -m narrative_alerts.vapid               # paste the two lines into .env (do not show them in chat)
```
Fill in `.env`:
- `ANTHROPIC_API_KEY` = the owner's Claude API key
- `TELEGRAM_BOT_TOKEN` = the same token the old bot uses (copy it file to file, do not display it)
- `ADMIN_TOKEN` = a new random value: `openssl rand -hex 16`; give it to the owner privately (needed in the app and for `/start` in Telegram)
- `IPFS_GATEWAYS`: keep the default (ipfs.io stopped serving files; pump.mypinata.cloud first)
- `WS_URL` / `RPC_URL` = the private Solana RPC the recorder already uses, if any (better than the public one)
- `PUBLIC_URL=https://narrative.5.222.6.238.sslip.io`
- leave `PUMP_LINK=https://pump.fun/coin/{mint}` and `PUMP_REF_CODE=jotax5`

## 3. Retire the old bot (only after step 0 is reported and the owner agrees)
```bash
sudo systemctl stop <old-bot-unit> && sudo systemctl disable <old-bot-unit>
```
Keep its folder and data (do not delete anything). If the owner wants to keep it running, set `TELEGRAM_COMMANDS=false` and
`TELEGRAM_CHAT_ID=<owner chat id>` in our `.env` instead, so both can send messages without fighting over commands.

## 4. Service
```bash
sudo cp deploy/narrative-alerts.service /etc/systemd/system/narrative-alerts@.service
sudo systemctl daemon-reload && sudo systemctl enable --now narrative-alerts@$USER
journalctl -u narrative-alerts@$USER -n 30 --no-pager     # expect "connected to wss://..." and later "rated ..." lines
curl -s 127.0.0.1:8090/health
```

## 5. HTTPS (needed for phone notifications)
Caddy: add to `/etc/caddy/Caddyfile` and `sudo systemctl reload caddy`
```
narrative.5.222.6.238.sslip.io {
    reverse_proxy 127.0.0.1:8090
}
```
nginx: a server block for `narrative.5.222.6.238.sslip.io` proxying to `127.0.0.1:8090`, certificate with certbot.
Check: `curl -sI https://narrative.5.222.6.238.sslip.io/ | head -1` → `HTTP/2 200`.

## 6. Report back (no secret values)
- [ ] old bot: unit name, folder, stopped or kept
- [ ] tests OK
- [ ] service active, log shows "connected" and, within ~30 min, at least one `rated` line (or the most common reason tokens were skipped)
- [ ] `https://narrative.5.222.6.238.sslip.io` opens
- [ ] any error lines from `journalctl` (e.g. 409 from Telegram, Claude 401, FxTwitter or IPFS timeouts)
