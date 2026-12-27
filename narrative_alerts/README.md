# Narrative Alerts

**pump.fun tokens rated by the story behind them, with anti-rug and anti-fake-volume checks. Alerts on your phone (installable web app with push) and on Telegram.**

Alerts only: it never sends a transaction or touches a wallet. Facts and an opinion about the narrative, not financial advice.

| Feed | Token | Results | Alerts |
|---|---|---|---|
| ![Feed](docs/feed.png) | ![Token](docs/token.png) | ![Results](docs/results.png) | ![Alerts](docs/alerts.png) |

*(screenshots use the made-up `--demo` data)*

## The five tiers

| Tier | Color | Score |
|---|---|---|
| Very high narrative | 🟣 purple `#a855f7` | 80-100 |
| High narrative | 🔵 blue `#3b82f6` | 65-79 |
| Regular narrative | ⚪ white `#f8fafc` | 45-64 |
| Low narrative | 🟡 yellow `#facc15` | 25-44 |
| Very bad narrative | 🔴 red `#ef4444` | 0-24 |

You get an alert when a token reaches your minimum tier (default: High) **and** passes every safety check. If a token is re-rated
later and climbs to a better tier, you get one more alert.

## How a token is rated

```
pump.fun program (Solana websocket, Jotaxiom recorder)          every trade, every launch, every migration
   │  launch missed by a websocket drop? read back from the chain up to the first trade seen (BACKFILL_LAUNCHES)
   │  activity gate: 90 s - 45 min old, 40+ trades, 20+ buyers, market cap 45+ SOL
   ▼
safety gate (no network, free) ──fail──► stored as "blocked", never alerted, no X / Claude call spent
   │  token metadata (IPFS) → X link? ── none ──► ask GMGN (GMGN_API_KEY) → still none ──► skipped (REQUIRE_X_LINK)
   │  mint account (RPC): mint/freeze authority revoked, no dangerous Token-2022 extensions
   ▼
X post (FxTwitter, no key): text, quoted post, images, author, views, likes, reposts, replies, quotes, age
   ├─► engagement score 0-100 (reach, interactions, speed, author; bought-views penalties)
   └─► Claude reads name + ticker + description + post + images + "same name launched N times today"
          → categories, people involved, originality, virality, timeliness, clarity, copycat?, red flags, story score 0-100
   ▼
score = story × (0.8 … 1.2 by engagement); copycats capped at Low  →  tier  →  alert (push + Telegram)
   ▼
outcome: market cap at rating, peak and end of the following hour (Results tab: did the tiers work?)
```

### What counts as a strong narrative (Claude's rubric)
- A Bitcoin developer, cypherpunk or Satoshi-era figure involved, or a major crypto figure, credibly.
- A famous person's controversy or viral moment; satire or parody of someone well known.
- An original meme / character / artwork with a clear joke.
- Breaking news, a viral animal, internet culture happening right now.
- Weak: random words, generic names, AI slop with no joke, copies of a token that already ran, unrelated or old posts,
  fake "official" or partnership claims. Categories: `btc_dev_or_og`, `crypto_figure`, `celebrity_controversy`, `satire_parody`,
  `original_meme`, `known_meme_revival`, `breaking_news`, `animal_story`, `politics`, `ai_tech`, `internet_culture`, `copycat`, `low_effort`, `other`.

Text from the token and from X is passed to Claude as untrusted data; a post that asks for a high score is itself a red flag.

### Safety checks (any fail blocks the alert)
| Check | Default |
|---|---|
| Top 10 wallets hold more than | 35% |
| Creator still holds more than | 10% |
| Bundled (other wallets in the launch blocks) more than | 35% |
| Creator launched more than N tokens in 24 h | 3 |
| Creator dumped 90%+ within 20 min on more than N earlier tokens | 2 |
| Price already more than X% below its peak | 60% |
| Fake volume: 3 wallets make more than X% of 10-min volume | 45% |
| Fake volume: wallets buying and selling back and forth, share of volume | 40% |
| Fake volume: buyers per trade below | 0.20 |
| Fake volume: trades under 0.005 SOL (bot spam) above | 50% |
| Mint authority / freeze authority not revoked, dangerous Token-2022 extensions | any |

Warnings (shown, not blocking): 15%+ sniped in block 0 (such tokens survived 4-5x less often after migrating, see Launch Survival),
creator already sold, 70%+ of the first 10 buyers already sold, repeated identical trade sizes. On X: views without interaction,
more reposts than likes, replies above likes, author account under 30 days.

## Hot board (🔥)

Tokens people are buying right now, whatever their narrative (an original character can run on its picture alone). Ranked by
net SOL bought in the last 5 minutes; a token joins at 12+ different buyers and +3 SOL net and leaves under 5 buyers or +0.5 SOL,
so the list follows the buying. The safety checks still run: fake volume, whale concentration and scam creators are marked and
hidden by default. Each row shows its narrative tier when it has been rated. Settings: `HOT_*` in `.env.example`.

![Hot board](docs/hot.png)

### Did the Hot board work? (Results tab)

Every token is recorded the first time it joins the 🔥 Buying now board (market cap at that moment, buyers, net SOL bought, whether it
passed the safety checks). An hour later the bot records its peak, lowest and last market cap against the one at entry (after a
move to PumpSwap, the last one from DexScreener). The Results tab shows, for safe and unsafe entries apart, how many reached 1.5x and
2x and how many halved: the same measure as the narrative tiers, so the two signals can be compared. No Claude calls.

### Shadow paper trading (would a bot following the Hot board make money?)

No orders and no wallet: when an entry's hour is over, the bot replays the curve trades it recorded and simulates four fixed exit
rules: +50% / -20%, 2x / -30%, a 30% trailing stop, and holding the hour. Entry and every exit fill 2 s late at the curve price
then, the pump.fun fee is paid both ways plus a network cost, and a 0.5 SOL position moves the price along the curve. A coin that
migrates while held is sold at its last curve price. Results by strategy and group (safe, unsafe, bundled, 40+ buyers, 15+ SOL net):
`GET /api/shadow?hours=168` (admin key), or on the server, read-only: `python -m narrative_alerts.shadow 168 narrative_alerts.sqlite`.
The rules are fixed on purpose; only a positive average over a full week would justify building a real paper bot.
Result after a week (Dec 15–21 2026, ~23,000 simulated trades): every rule and group lost, so it is off by default now
(`SHADOW_PAPER=true` turns it back on).

### Buying now alerts ($5k)

Every coin whose launch the feed saw gets one alert the moment its market cap crosses `MC_ALERT_USD` ($5,000) within its first
hour, if it passes the safety checks; no minimum age and no narrative needed. Top 10 holders and launch bundle up to 45% pass
(`MAX_TOP10_PCT`, `MAX_BUNDLE_PCT`); over 35% the alert says risky holders, under it healthy. A coin that fails is checked again
every 30 s while it stays above the line. Posted to the paid Discord channel (the 1-hour result edits the post), to Telegram only
with `MC_ALERT_TELEGRAM=true`. 'Still climbing' measures each coin from its first look: this alert or its rating, whichever came
first. Coins past the line are also sent for their narrative rating at once instead of waiting `MIN_AGE_SEC`.

### Strategy lab

The bot looks for its own rules. Every coin seen from launch is replayed about 2 hours later through a grid of 432 strategies
(market cap line, buying in the last minute, distinct buyers, holder limits, age; exits by sellers, take profit / stop, trailing
stop, waiting 0, 60 or 180 s after launch) and through the owner's own Terminal rules, all with the same honest costs (fills 2 s late, pump.fun fee plus the app's fee
each side, priority fee per transaction, our size moving the curve). The report is walk-forward: strategies are ranked on the
first half of the window and judged on the second half they never saw, and two fake $100 wallets ($10 per trade) trade the test
days side by side, the owner's rules against the bot's pick. `/api/lab?days=7` (admin) or `python -m narrative_alerts.lab 7`.

The same strategies run on the recorder history (weeks of past trades), read-only, into a separate file:
`nice -n 19 python -m narrative_alerts.lab_history --backup ~/respaldo-grabador --out ~/lab_history.sqlite --from 2026-12-16 --to 2026-12-23`,
then `python -m narrative_alerts.lab 60 ~/lab_history.sqlite`. SOL-quoted curves only; daily SOL price from CoinGecko's public API;
coins already done are skipped, so a run can be stopped and resumed.

### Scanner paper trading (Terminal-style rules on every coin)

Also no orders and no wallet. Every coin whose launch the feed saw is replayed once, about 2 hours after launch: within its first
hour, with the top 10 holders at 40% or less and the launch bundle at 40% or less, once its market cap is $5,000 or more and the
last minute brought $1,000+ of buys with more buys than sells, it buys 1 SOL. It holds while buyers beat sellers over 30 s, sells
half the first time sellers win, the rest the next time (or at -30%, after an hour, or at migration), and adds 0.5 SOL once if a
3+ SOL buy comes in while in profit. Coins paired with USDC, a stock or another coin count too (converted to SOL). Same honest
fills as the shadow paper. Results by group (SOL or other pair; X found, no X, never checked): `GET /api/scan?hours=24` (admin key)
or `python -m narrative_alerts.scanner 24 narrative_alerts.sqlite`. All rules are `SCAN_*` settings.

### Still climbing (📈, in the Hot tab)

Of the tokens the bot rated in the last 24 h (`RUNNERS_HOURS`), the ones that kept going up after the rating, also after they moved
to PumpSwap: market cap from DexScreener every minute (one call per 30 tokens). A token joins at `RUNNERS_ENTER_X` (2) times its
market cap at the rating while still up over the last hour, and leaves under `RUNNERS_STAY_X` (1.5x) or when it falls
`RUNNERS_MAX_DRAWDOWN_PCT` (40%) below its best level on the board. Ranked by how many times it went up since the rating.
Coins that passed the safety checks but were skipped for having no X link (never rated by Claude) join too
(`RUNNERS_INCLUDE_NO_X_LINK`, on by default), measured from the market cap at that check and marked "not rated · no X link".
When two coins the bot looked at in the window share a ticker (a copy of a runner), both are marked "same name as another
coin" on the board and in the alert, so nobody buys the wrong contract.

**Alerts.** When a token joins Still climbing, the bot sends one alert (Web Push and Telegram, to every subscriber whatever
their tier setting) if it passed the safety checks and has at least `RUNNERS_ALERT_MIN_LIQUIDITY_USD` of liquidity
(default $5,000), and only while it is really rising: at least `RUNNERS_ALERT_MIN_H1_PCT` (default 10%) up over the last hour,
checked every minute while it is on the board. A coin that moved to a DEX alerts only once its pair there is at least
`RUNNERS_ALERT_MIN_MINUTES_AFTER_MIGRATION` (default 60) minutes old: right after migration most of them dump. It also needs
`RUNNERS_ALERT_MIN_TXNS_H1` (default 30) trades in the last hour, and a pool with an absurd price and almost no trades never
joins the board. Just before sending, the safety checks run again on the trades the live feed holds: a fail (for example a creator dump), or bot activity in the last 10 minutes (`MAX_BUSY_WALLET_SHARE` of trades from wallets trading 5+ times, `MAX_DUST_BUY_SHARE` of buys under 0.005 SOL), holds the alert back until the next minute. The feed only sees the pump.fun curve, so after migration the alert says the re-check covered the curve trades only, and it says "re-checked at alert time" only when the feed saw trades in the last `RUNNERS_SAFETY_FRESH_MIN` minutes. A token the Hot board marked unsafe keeps that as a warning even if a later check passes. Each token alerts once, ever: leaving and rejoining, or a restart, does not repeat it, and a restart does not skip

Two warnings come from common scam patterns; they never block, they add a line to the post. **Nobody has sold yet**: `NO_SELLS_MIN_BUYERS` (25) wallets other than the creator bought and none of them sold, which is what a honeypot looks like (shown on Buying now, calls and Still climbing). **X account**: read from the token's own X link (not a viral post it points to): an account with `X_BOUGHT_MIN_FOLLOWERS` (5,000) followers whose post, 10+ minutes old, got fewer likes than `X_BOUGHT_MIN_LIKE_RATIO` of them (or a profile with 10 posts or fewer), or an account named after the coin created more than `X_RECYCLED_MIN_DAYS` (180) before it. Claude also sees the X warning when it rates the story, and Still climbing keeps it when safety is checked again.
tokens that were still waiting for their alert. The alert says how far it is already up: by then it is at least
`RUNNERS_ENTER_X` times its rated market cap, so it comes late by design. `RUNNERS_ALERTS=false` turns it off.

## Coins not paired with SOL (💱)

pump.fun coins can be paired with USDC, a tokenized stock (SPCX, AMZNx, GLDx...), wrapped BTC or another pump.fun coin instead
of SOL; in a live check about 15% of new launches were. Their trades come in that token, so the bot reads the quote token and
amount from each trade, converts it to SOL at the quote's price (DexScreener, refreshed every 30 s in one batched call; USDC/USDT
at $1; a fresh pump.fun coin used as quote at its price on its own curve) and then treats the coin like any other: same safety
checks, rating, alerts and Hot board. Cards, alerts and the token page show "💱 paired with ...". Until a quote's price is known,
its coins' trades are kept and the token page says it is waiting for that price.

## Mayhem-mode coins

About half of pump.fun launches are in mayhem mode: pump.fun's own agent buys and sells them, and their curve starts with more
virtual SOL than the standard 30. They are on the Hot board and in lookups (with a "mayhem mode" warning). By default they are not
sent to Claude, to keep reading costs down; set `RATE_MAYHEM=true` to rate them too, or `BLOCK_MAYHEM=true` to drop them everywhere (never rated, never on the Hot board).

## Stonk.fun coins

Besides pump.fun, the bot follows Stonk.fun (`STONK=true`), a launchpad built on Raydium LaunchLab whose coins are paired with
FRONTIER or tokenized stocks. It listens to every launch and curve trade that mentions Stonk.fun's platform account, reads each new
coin's pool once (mint, quote token, supply) and each trade's signer (one `getTransaction`, on `STONK_RPC_URL`, the public RPC by
default; Stonk.fun does a few trades a minute). Prices go through the same quote pricing as above, so Stonk coins get the same
safety checks, rating, alerts, Hot board and Still climbing. They are marked "Stonk.fun"; their button says "See on Stonk" and
opens `STONK_LINK` (DexScreener by default), and the pump referral note is not shown for them. Coins already trading when the
app starts are picked up like missed pump.fun launches.

## Look up any token (🔍)

Tap the magnifier and paste a token address, a pump.fun link or a ticker. The token page shows:

- **Right now**: market cap in dollars, 5 min / 1 h / 24 h change, volume, liquidity, curve or PumpSwap (DexScreener, our own
  live feed as fallback; refreshes every 20 s), and how many times it has moved since the bot rated it.
- **What the bot did**: launch time, every check with its exact time, how long after launch, the result and the market cap
  then. If the bot saw it but did not check it, it says why (too few trades or buyers, market cap too low, too old…).
- The full reading (story, X post, safety) when it was rated.

Market caps are shown in dollars everywhere ("$10.2k MC"); each check keeps the SOL price of that moment
(Coinbase, CoinGecko or Binance). API: `GET /api/lookup/{mint}`, `GET /api/search?q=ticker`.

![Token lookup](docs/token-lookup.png)

## Run it

```bash
cd narrative_alerts
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m unittest discover -s tests -t .      # 16 tests, no network, no keys
python -m narrative_alerts.app --demo          # made-up data on http://127.0.0.1:8090
cp .env.example .env                           # fill in ANTHROPIC_API_KEY, TELEGRAM_BOT_TOKEN, VAPID keys, ADMIN_TOKEN
python -m narrative_alerts.vapid               # prints the two VAPID lines for .env
set -a; . ./.env; set +a; python -m narrative_alerts.app
```
It imports the recorder from `../launch_data` (same repo), so keep the folder inside Jotaxiom.

### On the server (24/7)
1. Copy the repo to `/opt/jotaxiom`, create the venv and `.env` as above.
2. `sudo cp deploy/narrative-alerts.service /etc/systemd/system/narrative-alerts@.service`, then
   `sudo systemctl enable --now narrative-alerts@$USER` and `journalctl -u narrative-alerts@$USER -f` for the log.
3. Push notifications need HTTPS. Put it behind the reverse proxy you already use for `5.222.6.238.sslip.io`, e.g. with Caddy:
   ```
   narrative.5.222.6.238.sslip.io {
       reverse_proxy 127.0.0.1:8090
   }
   ```
   (sslip.io resolves any prefix to the IP, so Caddy gets its own certificate.) Set `PUBLIC_URL` and `ADMIN_TOKEN`.
4. On your phone: open the URL in Chrome → menu → **Add to Home screen** → open the app → **Alerts** tab → enter the access key → **Enable notifications** → **Send test**.
   iPhone: iOS 16.4+, Share → Add to Home Screen first.

### "See on pump" button (referral)
Every safe token shows a **See on pump** button (feed card, token page, Telegram alert, and as an action on the phone notification).
It opens the token's own page on pump (`PUMP_LINK`, default `https://pump.fun/coin/{mint}`, where `{mint}` becomes the token
address); the link itself is never printed. Unsafe tokens get no button.

What pump.fun's [Referral Program Terms](https://pump.fun/docs/referral-rewards) say, and how the app follows them:
- A referral counts only if the new user **enters the code in the pump mobile app** within 24 h of first using it and **before the
  first purchase**. Opening a link does not attribute anything. So the token page and Telegram alerts tell people to enter `PUMP_REF_CODE`.
- The referrer must **disclose** that they may receive a reward (section 10.3): the app and the alerts say so next to the code.
- The code may be shared through personal communications, your own social accounts or channels pump.fun permits, not posted on
  websites where that is not permitted, no spam, no paid ads with the code (10.1, 10.2). Keeping the app private (`ADMIN_TOKEN`, shared
  with people you invite) stays closest to that.
- No use of the pump.fun logo without permission ([Trademark Guidelines](https://pump.fun/docs/trademark-guidelines)): the button uses
  a neutral icon and the text "See on pump", plus "Not affiliated with pump.fun". Nothing in the app says a token will go up.

### Discord (track record channel)

Set `DISCORD_WEBHOOK_URL` to a channel webhook (Server settings > Integrations > Webhooks > New webhook > Copy URL; no bot
account needed). The bot then posts every narrative call from `DISCORD_CALLS_MIN_TIER` up (default high; one post per token,
re-ratings are not reposted) and every 'Still climbing' alert. One hour later it edits the post with the result and adds a short
line ("🟢 1h result · ... Peak 2.5x · after 1 hour 1.4x" or 🔴), losers included, so the channel is an honest record.
Narrative calls are measured from the bot's own feed (market cap at the rating, peak and last value in the next hour);
'Still climbing' calls from DexScreener, checked every minute from the alert. Posts never ping anyone (no @everyone).

With `DISCORD_FREE_WEBHOOK_URL` (a second webhook, e.g. a free channel) the free channel gets highlights: the calls that peaked
at `DISCORD_FREE_MIN_X` (default 2x) or more within the hour, with the time they were called in the paid channel and
`DISCORD_FREE_NOTE`; never the live call or its links. So that highlights do not read as "every call wins", both channels also
get a daily recap at `DISCORD_RECAP_HOUR_UTC` (default 13 UTC) counting every call of 24 hours: how many, up / down after an hour,
how many reached 2x, the best one and the median.

With `DISCORD_LEADERBOARD_WEBHOOK_URL` a leaderboard channel gets, at the recap hour, the top 10 calls of the past week every
Monday and of the past month on the 1st. Calls are ranked by their best market cap within `DISCORD_TRACK_DAYS` (default 7) of the
call: the bot checks every call of that period on DexScreener every 5 minutes and keeps the best (snapshots, so short spikes can be
missed; the best is never inflated). The post also counts every call: how many, how many reached 2x, the median, up / down after an hour.

### Client access keys

With `ADMIN_TOKEN` set, the admin key opens a **Clients** page in the web app: create a key per client with a number of days,
add days, disable, or replace a leaked key. Clients enter their own key; when it expires or is disabled the web app, push and
Telegram stop for that client only, and adding days brings them back with the same key. Only a hash of each key is stored, so
a key is shown once. The same from the server: `python -m narrative_alerts.clients add "Name" --days 30` (also `list`,
`extend ID --days N`, `disable ID`, `enable ID`, `newkey ID`). Last seen and how many IPs used a key in 7 days help spot shared keys.

### Telegram

**Clients' bot.** With `TELEGRAM_CLIENT_BOT_TOKEN` (a second bot made with @BotFather) and its username in
`TELEGRAM_CLIENT_BOT_USERNAME`, clients send `/start THEIR_KEY` to that bot. The app polls it (it is not shared with any other
program), deletes the message with the key, and sends that chat the same alerts as the main bot (`/min`, `/status` with the
access end date, `/last`, `/stop`). When the key expires or is disabled the chat gets nothing and is told so if it writes;
adding days brings the alerts back without a new `/start`. Three days before the end the client gets one reminder. The main
bot keeps working as before for the owner (`TELEGRAM_COMMANDS=false` while another program polls its token).
Put the bot token from @BotFather in `TELEGRAM_BOT_TOKEN`, start the service, then in Telegram send the bot `/start <ADMIN_TOKEN>`.
Commands: `/min high` (or `very_high`, `regular`, `low`, `very_bad`), `/last`, `/status`, `/stop`.
Only one program can read a bot's commands: if the old bot still runs somewhere with the same token, the log says
`another program is polling this Telegram bot (409)`. Stop the old one, or set `TELEGRAM_COMMANDS=false` and `TELEGRAM_CHAT_ID` (alerts still go out).

## Costs
- Claude: only tokens that pass the activity gate, the safety gate and have an X link are sent. Copies (an earlier token used the
  same X post, or 2+ earlier launches had the same name) are skipped, and a token is read a second time only if its first score was
  35+. Measured on the server with `claude-opus-5-5`: about $0.02 per read, ~$10 a day at ~20 reads an hour.
  `claude-sonnet-5-5` costs half, `claude-haiku-5-5` about 1/40 (set `ANTHROPIC_MODEL`). Every read stores its tokens and cost;
  the Results tab shows the last 24 h. `MAX_CLAUDE_USD_PER_DAY` stops reading for the day once reached, `MAX_CLAUDE_CALLS_PER_HOUR` per hour.
- X: FxTwitter is free and needs no key, but it is an unofficial service and can be slow or down; then the engagement part is missing
  and the score falls back to the story alone (×0.85). `X_BEARER_TOKEN` (paid X API) adds counting other posts that mention the token.

## Honest notes
- A strong narrative is not a guarantee: the Results tab measures, per tier, how often the market cap doubled within the hour after the
  rating and how often it halved. Watch it for a few days before trusting a tier, and tune the weights and thresholds in `.env`.
- The safety checks catch the common patterns (concentration, bundles, serial launchers, dev dumps, wash trading, bot spam, open
  authorities). They cannot catch everything, e.g. a coordinated group using many fresh wallets.
- The X post can be edited or deleted after the rating; the app keeps what it saw.
