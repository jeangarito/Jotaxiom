"""Facts report for one pump.fun token at a moment t. No buy/sell advice: verifiable facts, each with how it was measured.
python3 -m launch_risk.report DATA.csv.gz MINT [--at UNIX_TS | --age SECONDS] [--fondeo fondeo.csv]"""
import argparse, csv, json, sys, datetime as dt
from .dataset import Dataset
from .features import features, SUPPLY, block0_bucket, BLOCK0_BASE_RATES


def _iso(t): return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC') if t else None


def funders_block(rows):
    """rows: fondeo.csv rows of ONE buy (early buyers). Shared non-exchange funders and flagged wallets."""
    by = {}
    for r in rows:
        if r.get('estado') == 'ok' and r.get('funder') and r.get('funder_tipo') not in ('exchange', 'centralized exchange'):
            by.setdefault(r['funder'], []).append(r['wallet'])
    shared = sorted(((f, ws) for f, ws in by.items() if len(ws) >= 2), key=lambda x: -len(x[1]))
    flags = sorted({(r.get(k + '_tipo') or '').lower() for r in rows for k in ('wallet', 'funder', 'creador')} & {'rugger', 'scammer', 'exploiter', 'hacker', 'spam'})
    return {'early_buyers_checked': len(rows),
            'shared_funders': [{'funder': f, 'n_buyers': len(ws), 'buyers': ws} for f, ws in shared],
            'buyers_from_shared_funders': sum(len(ws) for _, ws in shared),
            'flagged_identities': flags,
            'how': 'last SOL transfer (>=0.01) into each of the first buyers before the reference buy; exchanges excluded; identity tags from Helius when available'}


def report(ds, mint, t=None, age=None, fondeo_rows=None, creators=None):
    L = ds.trades.get(mint) or []
    if not L: return {'mint': mint, 'error': 'no recorded trades for this token'}
    t0 = ds.created.get(mint, L[0]['t'])
    t = t if t is not None else (t0 + age if age is not None else L[-1]['t'])
    real = ds.creator_of(mint) if hasattr(ds, 'creator_of') else None
    f = features(L, t, creator=real)
    if f is None: return {'mint': mint, 'error': 'no trades before t'}
    sol_q = all(x.get('sol_curve', True) for x in L if x['t'] <= (t if t is not None else L[-1]['t']))
    obs = mint in ds.created and abs(ds.created[mint] - L[0]['t']) <= 5.0   # creación vista y la primera operación es la de la creación
    upto = [x for x in L if x['t'] <= t]; dev = real or (upto[0]['wallet'] if upto[0]['side'] == 'buy' else None)
    prices = [x['price'] for x in upto]
    prev = []
    if dev and creators is not None:
        prev = [m for (tc, m) in creators.get(dev, []) if tc < t0 and tc >= t0 - 86400]
    gaps = [g for g in ds.gaps if t0 - 60 <= g <= t]
    meta = (ds.meta.get(mint) if hasattr(ds, 'meta') else None) or {}
    out = {
        'mint': mint, 'name': meta.get('name'), 'symbol': meta.get('symbol'), 'as_of': _iso(t), 'created': _iso(t0), 'age_minutes': round((t - t0) / 60, 1),
        'launch': {'creator': dev, 'creator_buy_pct_supply': f['dev_buy_pct'], 'creator_sold_fraction': f['dev_sold_frac'],
                   'bundle_pct_supply': f['bundle_pct'], 'launch_block_buyers': f['launch_buyers'],
                   'creator_tokens_last_24h': len(prev) if creators is not None else None,
                   'how': 'creator = wallet of the creation buy; bundle = supply bought by other wallets in the launch block and the next one'},
        'launch_block': {'observed': obs, 'others_pct_supply': f['block0_pct_others'] if obs else None, 'total_pct_supply': f['block0_pct_total'] if obs else None,
                         'other_buyers': f['block0_buyers'] if obs else None, 'bucket': block0_bucket(f['block0_pct_others']) if obs else None,
                         'how': 'buys in the same slot as the creation transaction (block 0); others = every wallet except the creator. '
                                'Not observed = the creation was not recorded (recorder gap): block 0 is unknown and its fields are null (not zero).'},
        'holders': {'top10_pct_supply': f['top10_pct'], 'unique_buyers': f['unique_buyers'],
                    'first10_buyers_already_selling': f['early_sellers_frac'], 'how': 'net positions from recorded buys and sells on the bonding curve'},
        'activity': {'trades': f['n_trades'], 'buyers_last_minute': f['buyers_last_min'], 'sell_share_last_minute': f['sell_ratio_last_min'],
                     'market_cap_sol': f['mc_sol'], 'peak_market_cap_sol': round(max(prices) * SUPPLY, 1), 'from_peak_pct': f['from_peak_pct'],
                     'vs_launch_price_pct': round(100 * (prices[-1] / prices[0] - 1), 1),
                     'how': 'price = virtual SOL / virtual token reserves reported by the program after each trade (verified against token amounts)'},
        'migration': {'migrated': bool(mint in ds.migrated and ds.migrated[mint] <= t), 'migrated_at': _iso(ds.migrated.get(mint)) if mint in ds.migrated and ds.migrated[mint] <= t else None},
        'quote': 'SOL' if all(x.get('sol_curve', True) for x in upto) else 'not SOL (other quote token or mayhem curve): market caps in this report are in that unit, not SOL',
        'data_quality': {'recorder_gaps_in_window': len(gaps), 'note': 'trades during a recorder gap are missing' if gaps else 'no recorder gaps in this window',
                         'creator_source': 'CreateEvent (exact)' if real else 'first buy (approximate: wrong if the creator did not buy at launch)'},
        'context': {'block0_base_rates': BLOCK0_BASE_RATES, 'this_token_bucket': block0_bucket(f['block0_pct_others']) if obs and sol_q else None,
                    'applies': bool(obs and sol_q), 'why_not': None if (obs and sol_q) else ('not a SOL-quoted curve: base rates were measured on SOL curves only' if not sol_q else 'block 0 not observed'),
                    'how': 'historical shares from our recorder (2026-11-22..25, 43,254 SOL-curve tokens, first 20 min). Past frequencies, not a forecast: '
                           'pump.fun adds a block0 fee from 2026-12-04 and these rates may change.'},
        'disclaimer': 'Facts only, not a prediction or investment advice. In our own tests no single fact turned into a profitable trading rule; '
                      'tokens with heavy block-0 buying reached higher market caps more often, but buying them after launch still lost money on average.',
    }
    if dev and getattr(ds, 'creator_db', None) is not None:
        try: out['creator_history'] = ds.creator_db.history(dev, now=t0, exclude=mint, as_of=t)
        except Exception: pass
    if fondeo_rows: out['early_buyer_funding'] = funders_block(fondeo_rows)
    return out


def main(argv=None):
    a = argparse.ArgumentParser(); a.add_argument('data'); a.add_argument('mint'); a.add_argument('--at', type=float); a.add_argument('--age', type=float)
    a.add_argument('--fondeo'); o = a.parse_args(argv)
    ds = Dataset.load(o.data); fr = None
    if o.fondeo:
        with open(o.fondeo, encoding='utf-8', newline='') as f: fr = [r for r in csv.DictReader(f) if r.get('mint') == o.mint]
    print(json.dumps(report(ds, o.mint, o.at, o.age, fr, ds.creators()), indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main(sys.argv[1:])
