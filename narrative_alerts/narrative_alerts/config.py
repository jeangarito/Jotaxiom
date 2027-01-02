"""All settings come from environment variables (see .env.example). Secrets are never printed."""
import os
from dataclasses import dataclass, field


def _get(name):
    v = os.environ.get(name)
    if v is None:
        return None
    return v.split(' #', 1)[0].split('\t#', 1)[0].strip()   # systemd keeps inline comments as part of the value


def _f(name, default):
    v = _get(name)
    return float(v) if v not in (None, '') else default


def _i(name, default):
    return int(_f(name, default))


def _b(name, default):
    v = _get(name)
    return default if v in (None, '') else v.strip().lower() in ('1', 'true', 'yes', 'on')


def _s(name, default=''):
    return _get(name) or default


@dataclass
class Config:
    # data
    ws_url: str = field(default_factory=lambda: _s('WS_URL', 'wss://api.mainnet-beta.solana.com'))
    # 'host:port' of a tunnel to WS_URL's server (e.g. 127.0.0.1:8900, an SSH tunnel through another machine), empty = direct
    ws_connect_via: str = field(default_factory=lambda: _s('WS_CONNECT_VIA', ''))
    # parallel pump.fun connections: the public server drops them every few seconds; duplicates are ignored, so with 2 one
    # keeps receiving while the other reconnects (no missed launches or trades)
    ws_connections: int = field(default_factory=lambda: max(1, int(_f('WS_CONNECTIONS', 2))))
    # extra launch-only connections (pump.fun mint authority): cheap, and they catch the launches the full feed drops
    # where the launch-only connections go: 'tunnel' (same as WS_CONNECT_VIA, default) or 'direct' (this server's own IP, so they
    # do not add to the tunnel IP's connection limit at the public server)
    ws_create_route: str = field(default_factory=lambda: _s('WS_CREATE_ROUTE', 'tunnel'))
    ws_create_connections: int = field(default_factory=lambda: max(0, int(_f('WS_CREATE_CONNECTIONS', 4))))
    rpc_url: str = field(default_factory=lambda: _s('RPC_URL', 'https://api.mainnet-beta.solana.com'))
    db_path: str = field(default_factory=lambda: _s('DB_PATH', 'narrative_alerts.sqlite'))
    ipfs_gateway: str = field(default_factory=lambda: _s('IPFS_GATEWAYS', 'https://pump.mypinata.cloud/ipfs/,https://gateway.pinata.cloud/ipfs/,https://dweb.link/ipfs/'))

    # which tokens get looked at (the cheap gate before any X / Claude call)
    min_age_s: float = field(default_factory=lambda: _f('MIN_AGE_SEC', 90))
    max_age_s: float = field(default_factory=lambda: _f('MAX_AGE_MIN', 45) * 60)
    min_trades: int = field(default_factory=lambda: _i('MIN_TRADES', 40))
    min_unique_buyers: int = field(default_factory=lambda: _i('MIN_UNIQUE_BUYERS', 20))
    min_mc_sol: float = field(default_factory=lambda: _f('MIN_MC_SOL', 45))
    require_x_link: bool = field(default_factory=lambda: _b('REQUIRE_X_LINK', True))
    # no X link in the launch metadata: ask GMGN (read-only key) for the coin's X account before skipping it
    gmgn_api_key: str = field(default_factory=lambda: _s('GMGN_API_KEY', ''))
    gmgn_url: str = field(default_factory=lambda: _s('GMGN_URL', 'https://openapi.gmgn.ai'))
    reeval_after_s: float = field(default_factory=lambda: _f('REEVAL_AFTER_MIN', 10) * 60)
    max_evals_per_token: int = field(default_factory=lambda: _i('MAX_EVALS_PER_TOKEN', 2))
    max_claude_calls_per_hour: int = field(default_factory=lambda: _i('MAX_CLAUDE_CALLS_PER_HOUR', 120))
    max_claude_usd_per_day: float = field(default_factory=lambda: _f('MAX_CLAUDE_USD_PER_DAY', 0))   # 0 = no daily cap
    reeval_min_score: float = field(default_factory=lambda: _f('REEVAL_MIN_SCORE', 35))   # read again only if it could still reach an alert
    rate_mayhem: bool = field(default_factory=lambda: _s('RATE_MAYHEM', 'false').lower() in ('1', 'true', 'yes'))   # send them to Claude
    block_mayhem: bool = field(default_factory=lambda: _s('BLOCK_MAYHEM', 'false').lower() in ('1', 'true', 'yes'))   # artificial volume
    # Hot board: tokens being bought right now, whatever the narrative (net SOL bought and different buyers in the window)
    hot_window_s: float = field(default_factory=lambda: _f('HOT_WINDOW_MIN', 5) * 60)
    hot_enter_buyers: int = field(default_factory=lambda: _i('HOT_ENTER_BUYERS', 12))
    hot_enter_net_sol: float = field(default_factory=lambda: _f('HOT_ENTER_NET_SOL', 3))
    hot_stay_buyers: int = field(default_factory=lambda: _i('HOT_STAY_BUYERS', 5))
    hot_stay_net_sol: float = field(default_factory=lambda: _f('HOT_STAY_NET_SOL', 0.5))
    hot_max: int = field(default_factory=lambda: _i('HOT_MAX', 25))
    # "Still climbing": rated tokens that kept going up after the rating (also on PumpSwap)
    runners_hours: float = field(default_factory=lambda: _f('RUNNERS_HOURS', 24))
    # coins that passed safety but were skipped for having no X link (never rated) can still join 'Still climbing'
    runners_include_no_x: bool = field(default_factory=lambda: _b('RUNNERS_INCLUDE_NO_X_LINK', True))
    runners_enter_x: float = field(default_factory=lambda: _f('RUNNERS_ENTER_X', 2))
    runners_stay_x: float = field(default_factory=lambda: _f('RUNNERS_STAY_X', 1.5))
    runners_max_drawdown: float = field(default_factory=lambda: _f('RUNNERS_MAX_DRAWDOWN_PCT', 40) / 100)
    runners_max: int = field(default_factory=lambda: _i('RUNNERS_MAX', 20))
    # alert (push + Telegram) once per token when it joins 'Still climbing'; only tokens that passed safety, with enough liquidity
    runners_alerts: bool = field(default_factory=lambda: _b('RUNNERS_ALERTS', True))
    runners_alert_min_h1_pct: float = field(default_factory=lambda: _f('RUNNERS_ALERT_MIN_H1_PCT', 10))   # really still rising
    runners_alert_min_liq_usd: float = field(default_factory=lambda: _f('RUNNERS_ALERT_MIN_LIQUIDITY_USD', 5000))
    # a 'Still climbing' alert says "safety re-checked" only when the checks ran on trades from the last N minutes
    # ...and only once the coin has traded on its DEX for this long: right after migration most of them dump
    runners_alert_min_since_migration_s: float = field(default_factory=lambda: _f('RUNNERS_ALERT_MIN_MINUTES_AFTER_MIGRATION', 60) * 60)
    # ...and only with real trading: at least this many trades over the last hour (broken market data shows 1 trade/h)
    runners_alert_min_txns_h1: int = field(default_factory=lambda: _i('RUNNERS_ALERT_MIN_TXNS_H1', 30))
    # shadow paper trading: simulated trades on each Hot board entry, no real orders (see shadow.py)
    # off by default since Dec 22 2026: a week of it lost with every rule; the scanner paper below replaced it
    shadow: bool = field(default_factory=lambda: _s('SHADOW_PAPER', 'false').lower() in ('1', 'true', 'yes'))
    shadow_size_sol: float = field(default_factory=lambda: _f('SHADOW_SIZE_SOL', 0.5))
    shadow_fee_pct: float = field(default_factory=lambda: _f('SHADOW_FEE_PCT', 1.25))
    shadow_tx_cost_sol: float = field(default_factory=lambda: _f('SHADOW_TX_COST_SOL', 0.0005))
    shadow_latency_s: float = field(default_factory=lambda: _f('SHADOW_LATENCY_SEC', 2))
    # scanner paper trading: the owner's Terminal rules on every pump.fun coin, no real orders (see scanner.py).
    # Fee, network cost and latency are the SHADOW_* values above.
    scan_paper: bool = field(default_factory=lambda: _s('SCAN_PAPER', 'true').lower() in ('1', 'true', 'yes'))
    scan_size_sol: float = field(default_factory=lambda: _f('SCAN_SIZE_SOL', 1.0))
    scan_min_mc_usd: float = field(default_factory=lambda: _f('SCAN_MIN_MC_USD', 5000))
    scan_max_age_min: float = field(default_factory=lambda: _f('SCAN_MAX_AGE_MIN', 60))
    scan_max_top10_pct: float = field(default_factory=lambda: _f('SCAN_MAX_TOP10_PCT', 40))
    scan_max_bundle_pct: float = field(default_factory=lambda: _f('SCAN_MAX_BUNDLE_PCT', 40))
    scan_min_buy_usd: float = field(default_factory=lambda: _f('SCAN_MIN_BUY_USD', 1000))
    scan_entry_window_s: float = field(default_factory=lambda: _f('SCAN_ENTRY_WINDOW_SEC', 60))
    scan_flow_window_s: float = field(default_factory=lambda: _f('SCAN_FLOW_WINDOW_SEC', 30))
    scan_stop_pct: float = field(default_factory=lambda: _f('SCAN_STOP_PCT', 30))
    scan_whale_sol: float = field(default_factory=lambda: _f('SCAN_WHALE_SOL', 3))
    scan_add_sol: float = field(default_factory=lambda: _f('SCAN_ADD_SOL', 0.5))
    scan_max_hold_min: float = field(default_factory=lambda: _f('SCAN_MAX_HOLD_MIN', 60))
    # the owner's real costs per side: pump.fun 1.25% + trading app 1%, and priority + tip per transaction (Terminal)
    # paper wallet (paper.py): buys every Buying now alert, sells only at the stop loss; the owner sells the rest from the Paper page
    paper_live: bool = field(default_factory=lambda: _b('PAPER_LIVE', True))
    paper_size_sol: float = field(default_factory=lambda: _f('PAPER_SIZE_SOL', 2))
    paper_start_sol: float = field(default_factory=lambda: _f('PAPER_START_SOL', 20))
    paper_stop_pct: float = field(default_factory=lambda: _f('PAPER_STOP_PCT', 30))
    paper_latency_s: float = field(default_factory=lambda: _f('PAPER_LATENCY_SEC', 2))
    paper_max_late_s: float = field(default_factory=lambda: _f('PAPER_MAX_LATE_SEC', 60))   # older alerts are not bought
    paper_lock_profit: bool = field(default_factory=lambda: _b('PAPER_LOCK_PROFIT', True))   # 2x locks 1.5x, 4x->2x, 8x->4x...
    paper_notify: bool = field(default_factory=lambda: _b('PAPER_NOTIFY', True))   # each paper buy/sale to the owner's Telegram
    paper_notify_chat: str = field(default_factory=lambda: _s('PAPER_NOTIFY_CHAT'))   # default: the first TELEGRAM_CHAT_ID
    paper_refill: bool = field(default_factory=lambda: _b('PAPER_REFILL', True))   # top cash back up to PAPER_START_SOL
    paper_only_rated: bool = field(default_factory=lambda: _b('PAPER_ONLY_RATED', True))   # only coins the app rated (not blocked, no X, copy)
    paper_skip_very_bad: bool = field(default_factory=lambda: _b('PAPER_SKIP_VERY_BAD', False))   # every rated tier is bought by default
    paper_only_healthy: bool = field(default_factory=lambda: _b('PAPER_ONLY_HEALTHY', True))   # skip 'risky' alerts
    paper_since: str = field(default_factory=lambda: _s('PAPER_SINCE', ''))      # reset: YYYY-MM-DDTHH:MM UTC or unix time
    # trade only coins the bot alerted as Buying now (safety passed), entering no earlier than that alert
    scan_only_alerted: bool = field(default_factory=lambda: _b('SCAN_ONLY_ALERTED', True))
    scan_fee_pct: float = field(default_factory=lambda: _f('SCAN_FEE_PCT', 2.25))
    scan_tx_cost_sol: float = field(default_factory=lambda: _f('SCAN_TX_SOL', 0.0042))
    scan_start_sol: float = field(default_factory=lambda: _f('SCAN_START_SOL', 20))      # fake wallet on the Paper page
    # reset of the fake wallet: only trades from this moment on count (unix time or YYYY-MM-DDTHH:MM in UTC; empty = all)
    scan_wallet_since: str = field(default_factory=lambda: _s('SCAN_WALLET_SINCE', ''))
    # strategy lab (lab.py): a grid of strategies plus the owner's rules on every coin, fake $100 wallets, real costs
    lab: bool = field(default_factory=lambda: _b('LAB', True))
    lab_start_usd: float = field(default_factory=lambda: _f('LAB_START_USD', 100))
    lab_size_usd: float = field(default_factory=lambda: _f('LAB_SIZE_USD', 10))          # per trade
    lab_pump_fee_pct: float = field(default_factory=lambda: _f('LAB_PUMP_FEE_PCT', 1.25))  # each side
    lab_app_fee_pct: float = field(default_factory=lambda: _f('LAB_APP_FEE_PCT', 1.0))     # trading app fee, each side
    lab_tx_sol: float = field(default_factory=lambda: _f('LAB_TX_SOL', 0.0042))            # priority + tip per transaction (Terminal auto fee)
    lab_latency_s: float = field(default_factory=lambda: _f('LAB_LATENCY_SEC', 2))
    runners_safety_fresh_s: float = field(default_factory=lambda: _f('RUNNERS_SAFETY_FRESH_MIN', 10) * 60)
    skip_copies: bool = field(default_factory=lambda: _s('SKIP_COPIES', 'true').lower() in ('1', 'true', 'yes'))
    scan_every_s: float = field(default_factory=lambda: _f('SCAN_EVERY_SEC', 10))

    # anti-rug / anti-scam / fake volume (hard fails block the alert)
    max_top10_pct: float = field(default_factory=lambda: _f('MAX_TOP10_PCT', 45))
    max_dev_hold_pct: float = field(default_factory=lambda: _f('MAX_DEV_HOLD_PCT', 10))
    max_bundle_pct: float = field(default_factory=lambda: _f('MAX_BUNDLE_PCT', 45))
    # above these (up to the max): passes, but marked risky. Under them: healthy holders
    risky_top10_pct: float = field(default_factory=lambda: _f('RISKY_TOP10_PCT', 35))
    risky_bundle_pct: float = field(default_factory=lambda: _f('RISKY_BUNDLE_PCT', 35))
    max_creator_tokens_24h: int = field(default_factory=lambda: _i('MAX_CREATOR_TOKENS_24H', 3))
    max_creator_dumps: int = field(default_factory=lambda: _i('MAX_CREATOR_DUMPS', 2))
    max_top3_volume_share: float = field(default_factory=lambda: _f('MAX_TOP3_VOLUME_SHARE', 0.45))
    max_roundtrip_volume_share: float = field(default_factory=lambda: _f('MAX_ROUNDTRIP_VOLUME_SHARE', 0.40))
    min_buyers_per_trade: float = field(default_factory=lambda: _f('MIN_BUYERS_PER_TRADE', 0.20))
    max_dust_trade_share: float = field(default_factory=lambda: _f('MAX_DUST_TRADE_SHARE', 0.50))
    max_drawdown_pct: float = field(default_factory=lambda: _f('MAX_DRAWDOWN_PCT', 60))
    # creator dump: a big creator buy sold (almost) all within the first minutes is a hard fail (DEV_DUMP_BLOCK=false: warning)
    dev_dump_block: bool = field(default_factory=lambda: _b('DEV_DUMP_BLOCK', True))
    dev_dump_buy_pct: float = field(default_factory=lambda: _f('DEV_DUMP_BUY_PCT', 15))
    dev_dump_sold_frac: float = field(default_factory=lambda: _f('DEV_DUMP_SOLD_FRAC', 0.9))
    dev_dump_window_s: float = field(default_factory=lambda: _f('DEV_DUMP_WINDOW_MIN', 5) * 60)
    # bot activity in the last 10 minutes (warnings when rating; they hold back 'Still climbing' alerts)
    max_busy_wallet_share: float = field(default_factory=lambda: _f('MAX_BUSY_WALLET_SHARE', 0.5))
    max_dust_buy_share: float = field(default_factory=lambda: _f('MAX_DUST_BUY_SHARE', 0.10))
    # warning "nobody has sold yet": this many wallets (not the creator) bought and none of them sold
    no_sells_min_buyers: int = field(default_factory=lambda: int(_f('NO_SELLS_MIN_BUYERS', 25)))
    # bought / recycled X account: followers but almost no likes, or a coin-named account older than this
    x_bought_min_followers: int = field(default_factory=lambda: int(_f('X_BOUGHT_MIN_FOLLOWERS', 5000)))
    x_bought_min_like_ratio: float = field(default_factory=lambda: _f('X_BOUGHT_MIN_LIKE_RATIO', 0.0005))
    x_recycled_min_days: float = field(default_factory=lambda: _f('X_RECYCLED_MIN_DAYS', 180))
    check_mint_authorities: bool = field(default_factory=lambda: _b('CHECK_MINT_AUTHORITIES', True))

    # narrative scoring
    anthropic_model: str = field(default_factory=lambda: _s('ANTHROPIC_MODEL', 'claude-opus-5-5'))
    anthropic_effort: str = field(default_factory=lambda: _s('ANTHROPIC_EFFORT', 'low'))
    engagement_swing: float = field(default_factory=lambda: _f('ENGAGEMENT_SWING', 0.4))   # X engagement moves the story score +-20%
    x_bearer_token: str = field(default_factory=lambda: _s('X_BEARER_TOKEN'))           # optional: official X API, adds mention search
    fxtwitter_base: str = field(default_factory=lambda: _s('FXTWITTER_BASE', 'https://api.fxtwitter.com'))

    # "See on pump" button: referral link. {mint} is replaced by the token address if present in the template.
    pump_link: str = field(default_factory=lambda: _s('PUMP_LINK', 'https://pump.fun/coin/{mint}'))
    pump_ref_code: str = field(default_factory=lambda: _s('PUMP_REF_CODE', 'jotax5'))

    # Stonk.fun (a launchpad on Raydium LaunchLab; coins paired with FRONTIER or tokenized stocks): followed next to pump.fun.
    stonk: bool = field(default_factory=lambda: _b('STONK', True))
    # LaunchLab events carry no mint and no trader: one getAccountInfo per new coin and one getTransaction per trade (a few a minute).
    stonk_rpc_url: str = field(default_factory=lambda: _s('STONK_RPC_URL', 'https://api.mainnet-beta.solana.com'))
    # launches the websocket missed: read from the chain up to the first trade it saw (getTransaction on this RPC)
    backfill: bool = field(default_factory=lambda: _b('BACKFILL_LAUNCHES', True))
    backfill_rpc_url: str = field(default_factory=lambda: _s('BACKFILL_RPC_URL', 'https://api.mainnet-beta.solana.com'))
    backfill_max_txs: int = field(default_factory=lambda: _i('BACKFILL_MAX_TXS', 300))
    stonk_link: str = field(default_factory=lambda: _s('STONK_LINK', 'https://dexscreener.com/solana/{mint}'))

    # alerts
    alert_min_tier: str = field(default_factory=lambda: _s('ALERT_MIN_TIER', 'high'))
    telegram_bot_token: str = field(default_factory=lambda: _s('TELEGRAM_BOT_TOKEN'))
    # the clients' bot: a second bot from @BotFather, polled by this app (clients send /start YOUR_KEY to it)
    telegram_client_bot_token: str = field(default_factory=lambda: _s('TELEGRAM_CLIENT_BOT_TOKEN'))
    telegram_client_bot_username: str = field(default_factory=lambda: _s('TELEGRAM_CLIENT_BOT_USERNAME'))   # without @, for the app's link
    telegram_chat_id: str = field(default_factory=lambda: _s('TELEGRAM_CHAT_ID'))      # optional: /start in the bot also subscribes a chat
    # Discord: a channel webhook (Server settings > Integrations > Webhooks). Each call is posted, and its 1-hour result added
    discord_webhook_url: str = field(default_factory=lambda: _s('DISCORD_WEBHOOK_URL'))
    discord_free_webhook_url: str = field(default_factory=lambda: _s('DISCORD_FREE_WEBHOOK_URL'))     # free channel: 1-hour results only
    discord_free_note: str = field(default_factory=lambda: _s('DISCORD_FREE_NOTE', 'Live calls are for subscribers. DM for access.'))
    discord_free_min_x: float = field(default_factory=lambda: _f('DISCORD_FREE_MIN_X', 2))     # free channel: results that peaked at 2x+
    discord_recap_hour_utc: int = field(default_factory=lambda: _i('DISCORD_RECAP_HOUR_UTC', 13))  # daily recap, both channels (13 UTC = 9 AM AST)
    discord_leaderboard_webhook_url: str = field(default_factory=lambda: _s('DISCORD_LEADERBOARD_WEBHOOK_URL'))  # weekly / monthly top 10
    discord_track_days: float = field(default_factory=lambda: _f('DISCORD_TRACK_DAYS', 7))     # best price measured this long after a call
    discord_username: str = field(default_factory=lambda: _s('DISCORD_USERNAME', 'Narrative Alerts'))
    discord_calls_min_tier: str = field(default_factory=lambda: _s('DISCORD_CALLS_MIN_TIER', 'high'))
    # a separate '1h result' message only for narrative calls this good or better (lower ones: the post itself is edited)
    discord_result_msg_min_tier: str = field(default_factory=lambda: _s('DISCORD_RESULT_MSG_MIN_TIER', 'high'))
    discord_runners: bool = field(default_factory=lambda: _b('DISCORD_RUNNERS', True))
    # 'Buying now' alerts (mc_alerts.py): every coin crossing MC_ALERT_USD within its first MC_ALERT_MAX_AGE_MIN that passes safety
    mc_alerts: bool = field(default_factory=lambda: _b('MC_ALERTS', True))
    mc_alert_usd: float = field(default_factory=lambda: _f('MC_ALERT_USD', 5000))
    mc_alert_max_age_s: float = field(default_factory=lambda: _f('MC_ALERT_MAX_AGE_MIN', 60) * 60)
    mc_alert_recheck_s: float = field(default_factory=lambda: _f('MC_ALERT_RECHECK_SEC', 30))    # a coin failing safety is checked again
    mc_alert_discord: bool = field(default_factory=lambda: _b('MC_ALERT_DISCORD', True))         # paid channel
    mc_alert_telegram: bool = field(default_factory=lambda: _b('MC_ALERT_TELEGRAM', False))      # every Telegram chat (can be many a day)
    discord_free_mc_min_x: float = field(default_factory=lambda: _f('DISCORD_FREE_MC_MIN_X', 2))  # free channel: $5k alerts that peaked this high in 1 h
    telegram_commands: bool = field(default_factory=lambda: _b('TELEGRAM_COMMANDS', True))
    vapid_public_key: str = field(default_factory=lambda: _s('VAPID_PUBLIC_KEY'))
    vapid_private_key: str = field(default_factory=lambda: _s('VAPID_PRIVATE_KEY'))
    vapid_subject: str = field(default_factory=lambda: _s('VAPID_SUBJECT', 'mailto:alerts@example.com'))
    public_url: str = field(default_factory=lambda: _s('PUBLIC_URL', ''))             # e.g. https://narrative.5.222.6.238.sslip.io
    admin_token: str = field(default_factory=lambda: _s('ADMIN_TOKEN'))               # optional: protects the web app and API

    host: str = field(default_factory=lambda: _s('HOST', '127.0.0.1'))
    port: int = field(default_factory=lambda: _i('PORT', 8090))

    def pump_url(self, mint: str, launchpad: str | None = None) -> str:
        return (self.stonk_link if launchpad == 'stonk' else self.pump_link).replace('{mint}', mint)
