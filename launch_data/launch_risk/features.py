"""Launch risk features for a pump.fun token, computed ONLY from its trades up to a moment `t`.
A trade is a dict: t (unix s), slot (int|None), wallet (str), side ('buy'|'sell'), sol (float), tokens (float, whole tokens),
price (SOL per token, after the trade). Supply of a pump.fun token: 1e9 tokens. Pure functions, no I/O."""
from collections import defaultdict

SUPPLY = 1_000_000_000


def _sorted(trades, t):
    return sorted((x for x in trades if x['t'] <= t), key=lambda x: (x['t'], x.get('slot') or 0))


def features(trades, t, window=60.0, creator=None):
    tr = [x for x in _sorted(trades, t) if x.get('price', 0) > 0]
    if not tr: return None
    first = tr[0]; dev = creator or (first['wallet'] if first['side'] == 'buy' else None)   # real creator when known; else the creation buy = first trade
    slot0 = first.get('slot')
    pos = defaultdict(float); bought = defaultdict(float); sold = defaultdict(float); order = []
    for x in tr:
        if x['side'] == 'buy':
            pos[x['wallet']] += x['tokens']; bought[x['wallet']] += x['tokens']
            if x['wallet'] not in order: order.append(x['wallet'])
        else:
            pos[x['wallet']] -= x['tokens']; sold[x['wallet']] += x['tokens']
    holders = sorted((v for v in pos.values() if v > 0), reverse=True)
    launch = [x for x in tr if x['side'] == 'buy' and slot0 is not None and x.get('slot') is not None and x['slot'] <= slot0 + 1]
    block0 = [x for x in tr if x['side'] == 'buy' and slot0 is not None and x.get('slot') == slot0]   # the creation block itself
    recent = [x for x in tr if x['t'] > t - window]
    vol = sum(x['sol'] for x in recent); sells = sum(x['sol'] for x in recent if x['side'] == 'sell')
    prices = [x['price'] for x in tr]; rp = [x['price'] for x in recent]
    first10 = order[:10]
    return {
        'age_s': round(t - first['t'], 1),
        'n_trades': len(tr),
        'unique_buyers': len(order),
        'bundle_pct': round(100 * sum(x['tokens'] for x in launch if x['wallet'] != dev) / SUPPLY, 2),   # bought by others in the launch block + next
        'launch_buyers': len({x['wallet'] for x in launch} - {dev}),
        'block0_pct_others': round(100 * sum(x['tokens'] for x in block0 if x['wallet'] != dev) / SUPPLY, 2) if slot0 is not None else None,
        'block0_pct_total': round(100 * sum(x['tokens'] for x in block0) / SUPPLY, 2) if slot0 is not None else None,
        'block0_buyers': len({x['wallet'] for x in block0} - {dev}) if slot0 is not None else None,
        'dev_buy_pct': round(100 * bought.get(dev, 0) / SUPPLY, 2) if dev else None,
        'dev_sold_frac': round(sold.get(dev, 0) / bought[dev], 3) if dev and bought.get(dev) else None,
        'top10_pct': round(100 * sum(holders[:10]) / SUPPLY, 2),
        'early_sellers_frac': round(sum(1 for w in first10 if sold.get(w, 0) > 0) / len(first10), 3) if first10 else 0.0,
        'buyers_last_min': len({x['wallet'] for x in recent if x['side'] == 'buy'}),
        'sell_ratio_last_min': round(sells / vol, 3) if vol > 0 else 0.0,
        'from_peak_pct': round(100 * (prices[-1] / max(prices) - 1), 1),
        'momentum_last_min_pct': round(100 * (rp[-1] / rp[0] - 1), 1) if len(rp) > 1 and rp[0] > 0 else 0.0,
        'mc_sol': round(prices[-1] * SUPPLY, 1),
    }


def block0_bucket(pct):
    """Bucket of supply bought by non-creator wallets in the creation block (same cut points as BLOCK0_BASE_RATES)."""
    if pct is None: return None
    return 'none' if pct <= 0 else ('0-5%' if pct < 5 else ('5-15%' if pct < 15 else '15%+'))


# Measured on 43,254 SOL-curve pump.fun tokens created 2026-11-22..25 (UTC), first 20 minutes of each, recorded by our own listener.
# Share of tokens whose market cap reached 200 / 400 SOL, and share that migrated within those 20 minutes. Before pump.fun's block0 fee (2026-12-04).
BLOCK0_BASE_RATES = {
    'none':  {'tokens': 21647, 'reached_200_sol_mc_pct': 0.9,  'reached_400_sol_mc_pct': 0.5, 'migrated_20min_pct': 0.6},
    '0-5%':  {'tokens': 5801,  'reached_200_sol_mc_pct': 2.5,  'reached_400_sol_mc_pct': 0.7, 'migrated_20min_pct': 1.0},
    '5-15%': {'tokens': 7826,  'reached_200_sol_mc_pct': 2.9,  'reached_400_sol_mc_pct': 0.9, 'migrated_20min_pct': 1.3},
    '15%+':  {'tokens': 7980,  'reached_200_sol_mc_pct': 15.4, 'reached_400_sol_mc_pct': 6.9, 'migrated_20min_pct': 7.7},
}
