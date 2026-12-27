"""Basic safety gate: rug risk, scam creator, fake volume. Computed from the token's own pump.fun trades (Jotaxiom recorder),
the creator's track record, and the mint account. A hard fail blocks the alert whatever the narrative; warnings are shown."""
from collections import Counter, defaultdict
import httpx
from launch_risk.features import features, SUPPLY

DANGEROUS_EXTENSIONS = {'transferFeeConfig', 'permanentDelegate', 'nonTransferable', 'transferHook', 'defaultAccountState', 'pausableConfig'}


def volume_quality(trades: list[dict]) -> dict:
    """Signals of wash trading / bot volume over the given trades."""
    vol = defaultdict(float); buys = Counter(); sells = Counter()
    total = 0.0
    for x in trades:
        vol[x['wallet']] += x['sol']; total += x['sol']
        (buys if x['side'] == 'buy' else sells)[x['wallet']] += 1
    n = len(trades)
    if not n or total <= 0:
        return {'trades': n, 'volume_sol': 0.0}
    top3 = sum(sorted(vol.values(), reverse=True)[:3])
    loopers = {w for w in vol if buys[w] >= 2 and sells[w] >= 2}            # buy-sell-buy-sell from the same wallet
    per = buys + sells
    buy_n = sum(buys.values())
    sizes = Counter(round(x['sol'], 4) for x in trades if x['sol'] >= 0.005)
    repeated = sum(c for s, c in sizes.items() if c >= 5)
    return {
        'trades': n, 'volume_sol': round(total, 2), 'unique_wallets': len(vol), 'unique_buyers': len(buys),
        'top3_volume_share': round(top3 / total, 3),
        'roundtrip_volume_share': round(sum(vol[w] for w in loopers) / total, 3),
        'buyers_per_trade': round(len(buys) / n, 3),
        'dust_trade_share': round(sum(1 for x in trades if x['sol'] < 0.005) / n, 3),
        'repeated_size_share': round(repeated / n, 3),
        'busy_wallet_share': round(sum(c for c in per.values() if c >= 5) / n, 3),     # trades by wallets with 5+ trades
        'dust_buy_share': round(sum(1 for x in trades if x['side'] == 'buy' and x['sol'] < 0.005) / buy_n, 3) if buy_n else 0.0,
    }


def safety_line(i: dict) -> str:
    """What the safety checks of a 'Still climbing' alert really covered."""
    if i.get('safety_rechecked') and i.get('safety_fresh'):
        return '✅ safety re-checked at alert time'
    if i.get('safety_rechecked'):
        return '⚠️ safety re-checked on the curve trades only (trades after migration not checked)'
    return '⚠️ safety checked only when rated, not re-checked'


DEV_DUMP_LINE = '⚠️ The creator sold their whole launch buy in the first minutes'


def same_name_line(i: dict) -> str:
    """Warning for a coin whose ticker another coin scanned in the same hours also uses."""
    n = i.get('same_name') or 0
    if not n:
        return ''
    other = 'another coin' if n == 1 else f'{n} other coins'
    return f"⚠️ Same name as {other} launched in the last hours: check the contract before buying"


def dev_dumped(i: dict) -> bool:
    return 'dev_dumped' in (i.get('safety_warnings') or [])


BOT_WARNINGS = ('bot_wallets', 'dust_buys')
X_WARNINGS = ('x_followers_mismatch', 'x_account_recycled')     # from the X read: kept when safety is checked again

# warnings that get their own line in the posts (the others are listed as codes, or not shown)
WARNING_LINES = {
    'no_outside_sells': '⚠️ Nobody has sold yet: {detail}. Check you can sell before buying big',
    'x_followers_mismatch': '⚠️ X account: {detail}',
    'x_account_recycled': '⚠️ X account: {detail}',
}


def warning_lines(warnings) -> list[str]:
    """Readable lines for the warnings in WARNING_LINES. warnings: dicts with code/detail, or bare codes."""
    out = []
    for w in warnings or []:
        code, detail = (w.get('code'), w.get('detail') or '') if isinstance(w, dict) else (w, '')
        if code in WARNING_LINES:
            if not detail:
                detail = {'no_outside_sells': 'every wallet is still holding',
                          'x_followers_mismatch': 'the followers look bought (posts get almost no likes)',
                          'x_account_recycled': 'an old account renamed for this coin'}[code]
            out.append(WARNING_LINES[code].format(detail=detail))
    return out


def outside_sells(trades, creator) -> tuple[int, int]:
    """(wallets other than the creator that bought, of those or others: wallets that sold)."""
    buyers, sellers = set(), set()
    for x in trades:
        if x['wallet'] == creator:
            continue
        (buyers if x['side'] == 'buy' else sellers).add(x['wallet'])
    return len(buyers), len(sellers)


def x_account_warnings(x: dict | None, symbol: str | None, name: str | None, now: float, cfg=None) -> list[dict]:
    """Signs that the token's X account is bought or recycled: many followers but almost no likes, or an account named after
    the coin that was created long before it. Only the token's own link is checked (a linked viral post by someone else is not)."""
    if not x or x.get('kind') not in ('tweet', 'profile'):
        return []
    a = x.get('author') or {}
    out = []
    min_f = getattr(cfg, 'x_bought_min_followers', 5000)
    followers = a.get('followers') or 0
    if followers >= min_f:
        if x.get('kind') == 'tweet':
            likes = x.get('likes') or 0
            age = now - x['created_ts'] if x.get('created_ts') else None
            if age is not None and age >= 600 and likes < max(3, followers * getattr(cfg, 'x_bought_min_like_ratio', 0.0005)):
                out.append({'code': 'x_followers_mismatch',
                            'detail': f"@{a.get('handle') or '?'} has {followers:,} followers but this post got {likes} likes: followers look bought"})
        elif x.get('tweets') is not None and x['tweets'] <= 10:
            out.append({'code': 'x_followers_mismatch',
                        'detail': f"@{a.get('handle') or '?'} has {followers:,} followers but only {x['tweets']} posts: followers look bought"})
    joined = a.get('joined_ts')
    min_days = getattr(cfg, 'x_recycled_min_days', 180)
    if joined and now - joined >= min_days * 86400:
        acct = ((a.get('handle') or '') + ' ' + (a.get('name') or '')).lower()
        keys = {k.strip().lower().lstrip('$') for k in (symbol, name) if k}
        if any(len(k) >= 3 and k.isascii() and k in acct for k in keys):
            from datetime import datetime, timezone
            year = datetime.fromtimestamp(joined, timezone.utc).strftime('%b %Y')
            out.append({'code': 'x_account_recycled',
                        'detail': f"@{a.get('handle') or '?'} is named after the coin but was created in {year}: likely an old account bought or renamed"})
    return out     # hold back 'Still climbing' alerts


def dev_dump(trades, creator, window_s):
    """(creator buy as % of supply, fraction of it sold within window_s of the first trade), or None."""
    if not creator or not trades:
        return None
    t0 = trades[0]['t']
    bought = sum(x['tokens'] for x in trades if x['side'] == 'buy' and x['wallet'] == creator)
    if bought <= 0:
        return None
    sold = sum(x['tokens'] for x in trades if x['side'] == 'sell' and x['wallet'] == creator and x['t'] <= t0 + window_s)
    return 100 * bought / SUPPLY, min(1.0, sold / bought)


async def mint_check(client: httpx.AsyncClient, rpc_url: str, mint: str) -> dict:
    body = {'jsonrpc': '2.0', 'id': 1, 'method': 'getAccountInfo', 'params': [mint, {'encoding': 'jsonParsed', 'commitment': 'confirmed'}]}
    try:
        r = await client.post(rpc_url, json=body, timeout=6.0)
        info = (((r.json().get('result') or {}).get('value') or {}).get('data') or {}).get('parsed', {}).get('info') or {}
    except (httpx.HTTPError, ValueError, AttributeError):
        return {'ok': None}
    if not info:
        return {'ok': None}
    exts = {e.get('extension') for e in info.get('extensions') or [] if isinstance(e, dict)}
    return {'ok': True, 'mint_authority': info.get('mintAuthority'), 'freeze_authority': info.get('freezeAuthority'),
            'dangerous_extensions': sorted(exts & DANGEROUS_EXTENSIONS)}


def evaluate(trades, now, creator, cfg, creator_tokens_24h=0, creator_history=None, mint=None, onchain=None, mayhem=False) -> dict:
    """onchain: for a token whose launch we did not see ({'ok', 'top10_pct', 'dev_hold_pct'} from onchain.holders). Its first
    trades are missing, so holders come from the chain and the launch checks (bundle, snipers, dev sells) are skipped."""
    fails, warns = [], []

    def fail(code, detail): fails.append({'code': code, 'detail': detail})
    def warn(code, detail): warns.append({'code': code, 'detail': detail})

    f = features(trades, now, window=300.0, creator=creator) or {}
    recent = [x for x in trades if x['t'] > now - 600]                      # fake-volume checks on the last 10 minutes
    vq = volume_quality(recent)
    bought = sum(x['tokens'] for x in trades if x['side'] == 'buy' and x['wallet'] == creator)
    sold = sum(x['tokens'] for x in trades if x['side'] == 'sell' and x['wallet'] == creator)
    dev_hold = max(0.0, 100 * (bought - sold) / SUPPLY) if creator else None
    partial = onchain is not None
    if partial:
        if onchain.get('ok') is None:
            fail('holders_unavailable', 'launch not seen live and the holders could not be read on-chain')
        f = {**f, 'top10_pct': onchain.get('top10_pct') or 0, 'bundle_pct': None, 'block0_pct_others': None, 'dev_sold_frac': None,
             'early_sellers_frac': None}
        dev_hold = onchain.get('dev_hold_pct')
        warn('launch_not_seen', 'launch missed by the live feed (disconnection or restart): holders read on-chain, launch-bundle check skipped')

    if (f.get('top10_pct') or 0) > cfg.max_top10_pct:
        fail('top10_concentration', f"top 10 wallets hold {f['top10_pct']}% (max {cfg.max_top10_pct:g}%)")
    elif (f.get('top10_pct') or 0) > getattr(cfg, 'risky_top10_pct', 101):
        warn('top10_risky', f"top 10 wallets hold {f['top10_pct']}% (over {cfg.risky_top10_pct:g}%: risky)")
    if dev_hold is not None and dev_hold > cfg.max_dev_hold_pct:
        fail('dev_holds_too_much', f'creator still holds {dev_hold:.1f}% (max {cfg.max_dev_hold_pct:g}%)')
    if (f.get('bundle_pct') or 0) > cfg.max_bundle_pct:
        fail('bundled_launch', f"{f['bundle_pct']}% bought by other wallets in the launch blocks (max {cfg.max_bundle_pct:g}%)")
    elif (f.get('bundle_pct') or 0) > getattr(cfg, 'risky_bundle_pct', 101):
        warn('bundle_risky', f"{f['bundle_pct']}% bought by other wallets in the launch blocks (over {cfg.risky_bundle_pct:g}%: risky)")
    elif (f.get('block0_pct_others') or 0) >= 15:
        warn('sniped_block0', f"{f['block0_pct_others']}% sniped in block 0: such tokens survived 4-5x less often after migrating")
    if f.get('from_peak_pct', 0) < -cfg.max_drawdown_pct:
        fail('already_dumped', f"price is {f['from_peak_pct']}% from its peak")
    if mayhem:
        (fail if cfg.block_mayhem else warn)('mayhem_mode', "pump.fun mayhem mode: pump.fun's own agent buys and sells this coin, so part of the volume is artificial")
    if creator_tokens_24h > cfg.max_creator_tokens_24h:
        fail('serial_launcher', f'creator launched {creator_tokens_24h} tokens in 24 h (max {cfg.max_creator_tokens_24h})')
    h = creator_history or {}
    if (h.get('creator_sold_90pct_in_20m') or 0) > cfg.max_creator_dumps:
        fail('creator_dumps_history', f"creator dumped 90%+ within 20 min on {h['creator_sold_90pct_in_20m']} earlier tokens")
    dd = None if partial else dev_dump(trades, creator, cfg.dev_dump_window_s)
    dumped = bool(dd and dd[0] >= cfg.dev_dump_buy_pct and dd[1] >= cfg.dev_dump_sold_frac)
    if dumped:
        (fail if cfg.dev_dump_block else warn)('dev_dumped', f"the creator bought {dd[0]:.0f}% of the supply and sold {round(100 * dd[1])}% of it "
                                               f"within {cfg.dev_dump_window_s / 60:g} min of launch")
    if not dumped and f.get('dev_sold_frac') is not None and f['dev_sold_frac'] >= 0.9:
        warn('dev_sold', 'the creator already sold 90%+ of their buy (common; community takeover possible)')
    ob, os_ = outside_sells(trades, creator)
    if ob >= getattr(cfg, 'no_sells_min_buyers', 25) and os_ == 0:
        warn('no_outside_sells', f"{ob} wallets bought and none has sold")
    if (f.get('early_sellers_frac') or 0) >= 0.7:
        warn('early_buyers_exiting', f"{round(100 * f['early_sellers_frac'])}% of the first 10 buyers already sold")

    if vq.get('trades', 0) >= 20:
        if vq['top3_volume_share'] > cfg.max_top3_volume_share:
            fail('volume_from_few_wallets', f"3 wallets made {round(100 * vq['top3_volume_share'])}% of the last 10 min volume")
        if vq['roundtrip_volume_share'] > cfg.max_roundtrip_volume_share:
            fail('wash_trading', f"{round(100 * vq['roundtrip_volume_share'])}% of volume from wallets buying and selling back and forth")
        if vq['buyers_per_trade'] < cfg.min_buyers_per_trade:
            fail('few_real_buyers', f"only {vq['unique_buyers']} buyers for {vq['trades']} trades")
        if vq['dust_trade_share'] > cfg.max_dust_trade_share:
            fail('dust_trade_spam', f"{round(100 * vq['dust_trade_share'])}% of trades are under 0.005 SOL (bot spam)")
        if vq['repeated_size_share'] > 0.35:
            warn('repeated_trade_sizes', f"{round(100 * vq['repeated_size_share'])}% of trades repeat the exact same size (bots)")
        if vq['busy_wallet_share'] > cfg.max_busy_wallet_share:
            warn('bot_wallets', f"{round(100 * vq['busy_wallet_share'])}% of the last 10 min trades come from wallets trading 5+ times")
        if vq['dust_buy_share'] >= cfg.max_dust_buy_share:
            warn('dust_buys', f"{round(100 * vq['dust_buy_share'])}% of the last 10 min buys are under 0.005 SOL (bot spam)")

    if mint:
        if mint.get('ok') is None:
            warn('mint_check_unavailable', 'could not read the mint account')
        else:
            if mint.get('mint_authority'):
                fail('mint_authority_active', 'the mint authority is not revoked: more tokens can be printed')
            if mint.get('freeze_authority'):
                fail('freeze_authority_active', 'the freeze authority is not revoked: wallets can be frozen')
            if mint.get('dangerous_extensions'):
                fail('dangerous_token_extensions', 'Token-2022 extensions: ' + ', '.join(mint['dangerous_extensions']))

    metrics = {k: f.get(k) for k in ('age_s', 'mc_sol', 'n_trades', 'unique_buyers', 'top10_pct', 'bundle_pct', 'block0_pct_others',
                                     'dev_buy_pct', 'dev_sold_frac', 'from_peak_pct', 'early_sellers_frac')}
    metrics['dev_hold_pct'] = None if dev_hold is None else round(dev_hold, 2)
    metrics['creator_tokens_24h'] = creator_tokens_24h
    metrics['mayhem'] = bool(mayhem)
    metrics['outside_buyers'], metrics['outside_sellers'] = ob, os_
    metrics['volume_10m'] = vq
    if dd:
        metrics['dev_dump'] = {'buy_pct': round(dd[0], 2), 'sold_frac_in_window': round(dd[1], 3)}
    return {'passed': not fails, 'fails': fails, 'warnings': warns, 'metrics': metrics}
