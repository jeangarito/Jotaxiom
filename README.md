# Jotaxiom

**Research on Solana memecoin launches (pump.fun → PumpSwap), and pay-per-call launch data for AI agents.**

Everything runs in **paper mode**: no real money and no wallet connected. The goal is to measure ideas with real on-chain data before risking anything.

---

## New: Narrative Alerts (Dec 11, 2026)

pump.fun tokens rated by their **narrative** (Claude reads the X post, images and who is involved, plus views, likes, reposts and replies),
after anti-rug, anti-scam and anti-fake-volume checks. Five color tiers (🟣 very high, 🔵 high, ⚪ regular, 🟡 low, 🔴 very bad), alerts
on the phone (installable web app with push) and on Telegram. Alerts only, no trading. See [`narrative_alerts/`](narrative_alerts/README.md).

---

## New: Launch Survival (built from Dec 1, 2026, for the CoinGecko × Superteam "Long Tail" hackathon)

**Live:** <https://5.222.6.238.sslip.io/survival> · JSON: <https://5.222.6.238.sslip.io/v1/survival> · both free.

> **Launches sniped 15%+ in block 0 survive 4–5x less often after migrating to PumpSwap.**
> Dec 4: 1.8% still traded $1,000+ on day 7, vs 7.8% of launches with less or no block-0 buying (4.3x). Dec 2: 1.7% vs 8.0% (4.7x, 7,350 SOL-curve tokens old enough to have a day 7).
> The live page recomputes this every day as more tokens reach day 7, so the exact number moves a little. On Dec 2 the picture was the same at every activity level: 4.8x less at $100/day, 4.7x at $1,000, 3.4x at $10,000, each far beyond chance (two-proportion z test, |z| = 7 to 20).

Many pump.fun launches are "sniped": in the same Solana block the token is created (block 0), wallets other than the creator buy a large share of the supply. Our earlier research showed that heavily sniped launches reach higher market caps far more often in their first 20 minutes. **Launch Survival asks what happens after**: once those tokens migrate to a PumpSwap pool, does anyone still trade them a day, a week, a month later?

It joins two sources nobody has put together:
- **Solana, from our own recorder:** every creation, trade and migration of the pump.fun program, so we know exactly who bought in block 0 and how much.
- **CoinGecko onchain API:** each token's PumpSwap pool and its daily USD volume, day by day after migration.

| Headline and chart | Chart and table | Phone (dark mode) |
|---|---|---|
| ![Headline](docs/survival_headline.png) | ![Chart and table](docs/survival_chart_table.png) | ![Phone](docs/survival_phone_dark.png) |

### What was built since Dec 1
All of this is new; nothing below existed before the hackathon:

| File | What it does |
|---|---|
| [`launch_data/launch_risk/survival.py`](launch_data/launch_risk/survival.py) | The study: `scan` (recorder backup → migrated tokens + block-0 bucket), `enrich` (CoinGecko pools + daily OHLCV, resumable, call budget, retries), `report` (survival tables) |
| [`launch_data/launch_risk/survival_page.py`](launch_data/launch_risk/survival_page.py) | The page: plain-language finding with a significance test, chart, table, examples linked to GeckoTerminal, method notes. Also renders a static HTML file |
| [`launch_data/launch_risk/sample.py`](launch_data/launch_risk/sample.py) | Makes a small reproducible sample of the recorder data so anyone can run the study |
| [`launch_data/launch_risk/paid_api.py`](launch_data/launch_risk/paid_api.py) | Two **free** routes added: `/survival` (page) and `/v1/survival` (JSON) |
| [`launch_data/deploy/survival_daily.sh`](launch_data/deploy/survival_daily.sh) | Daily update job (cron 06:41 UTC): new migrations and new milestones only |
| [`launch_data/launch_risk/shift.py`](launch_data/launch_risk/shift.py) | **Block Shift Watch** (Dec 4): block 0 vs blocks 1-2 vs 3-5, counted from the exact creation slot, per day (see below) |
| `launch_data/tests/test_survival.py`, `test_sample.py`, `test_shift.py` | 23 new tests (no network, no keys) |

Already existing before Dec 1 and reused: the pump.fun recorder, the event decoder, the block-0 rule from Block 0 Watch, and the x402 API server.

### Also new: Block Shift Watch (did sniping move to block 1?)
pump.fun's block-0 fee went live on Dec 4, 2026 at 21:09 UTC (time of pump.fun's post) at 1%, and rises every couple of days. pump.fun itself expects no impact
until the fee ramps up, and says the final fee may be much higher or reach the following blocks. The obvious worry: snipers simply buy one block later.
Block 0 Watch takes the slot of the *first trade* as block 0, which would hide that move, so `shift.py` counts from the **exact creation slot** of the
CreateEvent: block 0, blocks 1-2 (~0.4-0.8 s later) and blocks 3-5. For each UTC day: the share of SOL-curve launches where other wallets bought 15%+
of the supply in each window. It is on the live page, section "After the fee: did sniping move to block 1?".

The fee exempts the creator's own buys, so a second way around it is to snipe through the dev wallet. The **Dev B0** column watches that:
the share of launches where the creator itself bought 15%+ in block 0. If B0 goes down while Dev B0 goes up, sniping changed wallets, not habits.
Fee steps are kept in `survival.py` (`FEE_STEPS`) and shown on the page. Dec 4 is a mixed day (the fee started at 21:09 UTC); Dec 5 is the first full day with it.

Baseline from our recorder, before the fee:

| Created (UTC) | SOL launches | 15%+ in block 0 | in blocks 1-2 | in blocks 3-5 | in blocks 0-5 | Block 0 empty, bought in 1-2 |
|---|---|---|---|---|---|---|
| Nov 29 | 11,337 | 17.6% | 0.7% | 0.9% | 22.3% | 11.4% |
| Nov 30 | 11,668 | 17.1% | 0.8% | 0.8% | 21.2% | 10.9% |
| Dec 1 | 12,735 | 15.6% | 0.7% | 0.8% | 19.9% | 10.7% |
| Dec 2 | 13,129 | 16.0% | 0.7% | 0.8% | 20.5% | 10.2% |
| Dec 3 | 14,190 | 14.5% | 0.8% | 0.9% | 18.9% | 10.2% |

Two things to keep in mind when reading the days after the fee: heavy block-0 buying was **already drifting down** before it (19-21% in late November),
so not every later drop is the fee's doing; and about 10% of launches have always had their first outside buy in blocks 1-2 (small amounts), so that
column needs a jump, not just a non-zero value, to show a move. Our own data only; no CoinGecko data in this table.

### How the CoinGecko API is used
CoinGecko data is the core of the survival measure: without it we can see a token migrate, but not whether anyone trades it afterwards (our recorder only sees the pump.fun program, not the PumpSwap pools).

| Endpoint (onchain, network `solana`) | Used for |
|---|---|
| `GET /onchain/networks/solana/tokens/{mint}/pools` | Find the token's PumpSwap pool (dex id `pumpswap`; if several, the one with the most liquidity) |
| `GET /onchain/networks/solana/pools/{pool}/ohlcv/day?limit=60` | Daily USD volume of that pool. A day with no candle counts as 0 volume |

- **Alive on day N** = the pool traded at least $1,000 (also shown: $100 and $10,000) during the UTC day *migration day + N*, for N = 1, 3, 7, 14, 30.
- **Why volume and not liquidity:** after migration the liquidity is locked, so dead pools keep showing ~$1–2k of liquidity with zero trades. Volume shows real activity.
- **Economical with calls:** a token is fetched once it is 2 days old, and re-fetched only when it reaches a new milestone (day 3, 7, 14, 30). The full first run used ~36k calls; the daily job is capped at 15k. Rate is paced (200/min by default) with retries on 408/429/5xx. No workarounds of the rate limits.
- **Attribution:** "Data provided by CoinGecko" with a link sits next to the chart and at the bottom of the page, and in the JSON (`attribution` field).
- CoinGecko data is shown **only on the free page and JSON**. The paid `/v1/token` endpoint does not use or resell it.
- Works with a paid key (`COINGECKO_PLAN=pro`, default) or a free Demo key (`COINGECKO_PLAN=demo`, keep `--per-minute 25`).

### How Solana is used
- **Data source:** a recorder subscribes to the **pump.fun program on Solana mainnet** (websocket `logsSubscribe`) and decodes its Create, Trade and Complete (migration) events: mint, creator, wallet, amounts, slot, bonding-curve reserves. 35M+ trades recorded.
- **Exact slots:** Block Shift Watch counts block 0 and blocks 1-5 from the creation slot in the CreateEvent, so a move of snipers to block 1 after pump.fun's block-0 fee can be seen.
- **Block 0:** the share of supply bought **in the creation slot** by wallets other than the creator. Buckets: none / 0–5% / 5–15% / 15%+ (the same rule as our live Block 0 Watch at [`/stats`](https://5.222.6.238.sslip.io/stats)).
- **Migration:** the Complete event tells us when a token left the bonding curve for its **PumpSwap** pool (a Solana AMM), which is where CoinGecko measures its trading.
- **SOL curves as the main view:** curves priced in another token behave differently (almost never sniped, and most die), so mixing them would blur the comparison. "All curves" is one click away.
- **Payments (existing product):** the paid `/v1/token` endpoint charges USDC on Solana through **x402** (devnet for now).

### Run it yourself
Python 3.10+. Launch Survival itself needs only the standard library.
```bash
git clone https://github.com/jeangarito/Jotaxiom.git
cd Jotaxiom/launch_data
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt            # only needed for the HTTP API and its tests
python -m unittest discover -s tests       # 43 tests, no network, no keys
```

**1. The study on a sample of our recorder data** (100 tokens picked at random with a fixed seed among all tokens that migrated on 2026-11-20; only public on-chain facts, no CoinGecko data):
```bash
cp .env.example .env                       # put your own CoinGecko key in .env (never commit it)
set -a; . ./.env; set +a
python -m launch_risk.survival all --backup sample_data --out survival_out --per-minute 25
python -m launch_risk.survival_page --data survival_out --html survival.html     # prints the finding, writes the page
```
About 200 CoinGecko calls (2 per token), a few minutes at 25 calls/minute.

**What to expect from the sample:** it is for checking that the pipeline runs end to end, not for reproducing the finding. Of its 100 tokens, 39 are SOL curves (32 heavily sniped, only 7 others) and 22 have an unknown block 0 (created before the sample window, or no trades in 20 minutes), so the page will honestly say **"Not enough data yet for a fair comparison"** (it needs 100+ tokens on each side). The finding comes from all 22,042 migrations in our backup; its numbers are live at [`/v1/survival`](https://5.222.6.238.sslip.io/v1/survival).
To make your own sample from a full recorder backup: `python -m launch_risk.sample --backup <dir> --day 2026-11-20 --n 100 --seed 1 --out sample_data`.

**2. The page in a server** (same data folder):
```bash
SURVIVAL_DIR=survival_out uvicorn launch_risk.paid_api:create_app --factory --port 8080
# open http://127.0.0.1:8080/survival and http://127.0.0.1:8080/v1/survival
```

### Honest notes
- **Correlations, not causes.** Sniped tokens may differ in other ways (who launches them, how fast they migrate). The page never claims sniping *causes* the drop.
- The headline is only called a difference when a two-proportion z test says it is unlikely to be chance (95%), and only with 100+ tokens on each side.
- Day 30 has few tokens outside the 15%+ bucket so far; the chart draws those points dashed and labels them "few tokens".
- About 2,500 migrated tokens have no PumpSwap pool on CoinGecko and are counted apart, not mixed in (exact number on the page). 16 hourly recorder files were damaged and are skipped (listed on the page), plus single unreadable lines (counted in `shift.json`).
- pump.fun's block-0 fee went live on 2026-12-04 at 21:09 UTC (1%). "Created after the fee" uses that exact time; the page has that view and it fills in day by day.
- The survival buckets use the Block 0 Watch rule (block 0 = slot of the first trade), so after the fee a launch sniped only in block 1 still counts as sniped there. Block Shift Watch is the view that separates the blocks.

---

## The rest of the project (before Dec 1)

### On-chain recorder
A small always-on service listens to the pump.fun program on Solana and saves every event: token creations, every buy and sell with wallet, size and curve reserves, migrations to PumpSwap, and social links from metadata. So far: **35M+ trades** and **300k+ tokens**.

### Paper-trading bot
A bot watches new coins in real time, applies entry filters and simulates buys and sells with realistic fees and slippage. Every new idea is tested first in **shadow mode**, and is only switched on once it holds up in both halves of the data. The bot is paused while we look for an edge that holds.

### What the data has taught so far
- **Exit tuning does not fix bad entries.** Stops from 5% to 70%, take-profit at 2x, trailing exits and a moonbag all failed to turn losing entries into winners.
- **Copying "smart wallets" does not work** once survivorship bias is removed.
- **Speed is the edge.** On 43,254 tokens (Nov 22–25), simulated buys with a 0.5 s reaction lost money at every entry level; the gains go to wallets that buy in the very first block.
- **Block 0 matters, both ways.** Tokens where others bought 15%+ in block 0 reached ~$14k market cap about 15x more often in their first 20 minutes, but after migrating they stop trading far sooner (Launch Survival, above).

### Launch Data API for agents (x402)
Facts about any new pump.fun token (creator and track record, block-0 buying, holders, activity, migration, data quality) that an AI agent can buy per call with USDC through **x402**, with no account or API key. Free: `/health`, `/v1/recent`, `/v1/stats` + `/stats` (Block 0 Watch), `/v1/survival` + `/survival`. See [`launch_data/`](launch_data/).

## Status
- Paper trading only (bot paused).
- API public on devnet: <https://5.222.6.238.sslip.io> (HTTPS; the same API also answers on plain `http://5.222.6.238:8080`).
- Built and operated by one person, with an AI assistant.

---
Author: [@Jinox51](https://x.com/Jinox51)
