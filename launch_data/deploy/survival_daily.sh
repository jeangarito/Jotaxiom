#!/bin/bash
# Daily Launch Survival update (cron, user axiom). Reads the recorder backup, asks CoinGecko only for what is new or has
# reached a new day (1/3/7/14/30), rewrites ~/survival-data/survival.json. The API re-reads it by itself; no restart.
# The CoinGecko key is loaded from ~/launch-api/coingecko.env and is never printed.
set -u
exec 9>/tmp/survival_daily.lock
flock -n 9 || { echo "$(date -u +%FT%TZ) already running, skipped"; exit 0; }
cd "$HOME/launch-api" || exit 1
export PYTHONUNBUFFERED=1
OUT="$HOME/survival-data"
echo "== $(date -u +%FT%TZ) start"
nice -n 19 ionice -c3 python3 -m launch_risk.survival scan --out "$OUT" || { echo "scan failed"; exit 1; }
( set -a; . "$HOME/launch-api/coingecko.env"; set +a
  nice -n 19 python3 -m launch_risk.survival enrich --out "$OUT" --max-calls 15000 )
nice -n 19 ionice -c3 python3 -m launch_risk.shift --out "$OUT" || echo "shift failed (report continues)"   # block 0 vs blocks 1-5, own data only
python3 -m launch_risk.survival report --out "$OUT"
# Webacy Benchmark (optional): only if ~/launch-api/webacy.env holds WEBACY_API_KEY. Small daily budget (Demo plan: 500 calls/month).
if [ -f "$HOME/launch-api/webacy.env" ]; then
  ( set -a; . "$HOME/launch-api/webacy.env"; set +a
    python3 -m launch_risk.webacy_bench all --data "$OUT" --max-calls "${WEBACY_DAILY_CALLS:-15}" ) || echo "webacy benchmark failed (survival unaffected)"
fi
echo "== $(date -u +%FT%TZ) end"
