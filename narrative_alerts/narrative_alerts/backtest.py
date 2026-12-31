"""Backtest of the paper wallet: what every combination of rules would have made on the SAME past alerts.

Read only: the bot's database (Buying now alerts, the app's ratings, Still climbing alerts) and the recorder backup (hourly
.jsonl.gz files of every pump.fun creation, trade and migration). It writes nothing to the database and touches no wallet.

    python -m narrative_alerts.backtest --db narrative_alerts.sqlite --backup ~/respaldo-grabador --days 7 --out backtest.json

Each trade is simulated like the live wallet: PAPER_SIZE_SOL bought PAPER_LATENCY_SEC after the entry moment at the curve price
then, moving the curve by its own size, with the owner's fee per side and the transaction cost. Exits are checked on every
recorded trade: the stop loss and the profit lock sell at the first price at or under their level (a dump straight through a
level sells lower, as it would for real). With no exit, the coin is sold at the last curve price before the horizon ends.

Limits, said plainly:
- The recorder sees the pump.fun curve only. A coin that migrates is sold at its last curve price at migration (the live wallet
  would keep holding it on PumpSwap). Still climbing alerts after migration cannot be priced and are counted apart.
- The recorder also misses some trades (public RPC drops); a missed dip can hide a stop, a missed spike a lock.
"""
import argparse, glob, gzip, json, os, re, sqlite3, statistics, time, zlib
from collections import defaultdict
from datetime import datetime, timezone

from .shadow import _buy, _sell, _price_at

STOPS = (0.10, 0.20, 0.30, None)
FILTERS = {
    'all alerts': lambda a: True,
    'healthy': lambda a: a['risk'] != 'risky',
    'healthy, not grey (live rule)': lambda a: a['risk'] != 'risky' and a['status'] == 'rated',
    'healthy, rated, not very bad': lambda a: a['risk'] != 'risky' and a['status'] == 'rated' and a['tier'] != 'very_bad',
    'healthy, rated regular or better': lambda a: a['risk'] != 'risky' and a['status'] == 'rated' and a['tier'] in ('regular', 'high', 'very_high'),
}
WAIT_RATING_S = 1800


def lock_x(peak_x):
    """The live wallet's profit lock: 2x locks 1.5x, 4x locks 2x, 8x locks 4x..."""
    if peak_x < 2:
        return None
    if peak_x < 4:
        return 1.5
    lvl = 4.0
    while lvl * 2 <= peak_x:
        lvl *= 2
    return lvl / 2


def simulate(L, entry_t, stop, lock, size=2.0, fee=0.0225, tx=0.0042, latency=2.0, horizon_s=6 * 3600, migrated_t=None):
    """One trade on the recorded curve trades L (sorted, SOL curve). None when there is no price at the entry."""
    t0 = entry_t + latency
    p0 = _price_at(L, t0)
    if p0 is None:
        nxt = next((x for x in L if t0 < x['t'] <= t0 + 60), None)
        if nxt is None:
            return None
        p0 = nxt['price']
    if migrated_t is not None and migrated_t <= t0:
        return None
    tokens = _buy(size * (1 - fee), p0); cost = size + tx
    peak, last, reason, t_exit = p0, p0, 'horizon', None
    end = t0 + horizon_s
    for x in L:
        if x['t'] <= t0:
            continue
        if x['t'] > end or (migrated_t is not None and x['t'] > migrated_t):
            break
        p = x['price']; peak = max(peak, p); last = p; t_exit = x['t']
        lk = lock_x(peak / p0) if lock else None
        if stop is not None and p <= p0 * (1 - stop):
            reason = 'lock_gapped' if lk else 'stop_loss'; break
        if lk and p <= p0 * lk:
            reason = 'locked_profit'; break
    if reason == 'horizon' and migrated_t is not None and migrated_t <= end:
        reason = 'migrated'
    got = _sell(tokens, last) * (1 - fee) - tx
    return {'entry_price': p0, 'exit_price': last, 'peak_x': round(peak / p0, 3), 'pnl_sol': round(got - cost, 4),
            'ret': round(got / cost - 1, 4), 'reason': reason, 'held_s': round((t_exit or t0) - t0)}


# ---------- inputs ----------
def load_alerts(db_path, since, until):
    con = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
    alerts = []
    for (data,) in con.execute('SELECT data FROM mc_alerts WHERE t >= ? AND t < ? ORDER BY t', (since, until)):
        a = json.loads(data)
        evs = con.execute('SELECT status, tier, evaluated_t FROM evals WHERE mint = ? AND evaluated_t <= ? ORDER BY id',
                          (a['mint'], a['t'] + WAIT_RATING_S)).fetchall()
        # the app's verdict as the live wallet would see it: blocked wins; else the first rating; else the last status seen
        st = next((e for e in evs if e[0] == 'blocked'), None) or next((e for e in evs if e[0] == 'rated'), None) or (evs[-1] if evs else None)
        a['status'], a['tier'], a['rated_t'] = (st or (None, None, None))
        a['risk'] = a.get('risk') or 'healthy'
        alerts.append(a)
    runners = {}
    for m, t in con.execute('SELECT mint, t FROM runner_alerts WHERE sent = 1 AND t >= ? AND t < ?', (since, until + 86400)):
        runners[m] = t
    con.close()
    return alerts, runners


def _file_time(path):
    m = re.search(r'(20\d\d)-(\d\d)-(\d\d)_(\d\d)', os.path.basename(path))
    return datetime(*map(int, m.groups()), tzinfo=timezone.utc).timestamp() if m else os.path.getmtime(path)


def _lines(path):
    try:
        with gzip.open(path, 'rt') as f:
            yield from f
    except (OSError, EOFError, zlib.error, UnicodeDecodeError):
        return


def load_trades(backup, mints, since, until):
    """Curve trades and migration time of the given mints, from the hourly recorder files covering [since, until]."""
    files = sorted(glob.glob(os.path.join(os.path.expanduser(backup), '**', '*.jsonl.gz'), recursive=True), key=_file_time)
    files = [f for f in files if since - 3600 <= _file_time(f) <= until + 3600]
    trades, migrated, other_curve = defaultdict(list), {}, set()
    for f in files:
        for line in _lines(f):
            if not (line.startswith('["T"') or line.startswith('["M"')):
                continue
            parts = line.split('"', 4)
            if len(parts) < 4 or parts[3] not in mints:
                continue
            ev = json.loads(line)
            m = ev[3]
            if ev[0] == 'M':
                migrated.setdefault(m, ev[1]); continue
            vs, vt, rs = ev[9] / 1e9, ev[10] / 1e6, ev[11] / 1e9
            if vs <= 0 or vt <= 0:
                continue
            if abs(vs - rs - 30.0) >= 1.0:          # not a SOL-quoted curve: its price is not in SOL
                other_curve.add(m); continue
            trades[m].append({'t': ev[1], 'price': vs / vt})
    for L in trades.values():
        L.sort(key=lambda x: x['t'])
    return trades, migrated, other_curve, len(files)


# ---------- the run ----------
def run(alerts, runners, trades, migrated, other_curve, size=2.0, fee=0.0225, tx=0.0042, latency=2.0, horizon_s=6 * 3600):
    rows, cover = [], {'alerts': len(alerts), 'priced': 0, 'no_trades': 0, 'not_sol_curve': 0}
    per_trade = []
    for a in alerts:
        m = a['mint']
        if m in other_curve and m not in trades:
            cover['not_sol_curve'] += 1
        elif not trades.get(m):
            cover['no_trades'] += 1
        else:
            cover['priced'] += 1
    for entry in ('alert', 'still climbing'):
        for fname, flt in FILTERS.items():
            for stop in STOPS:
                for lock in (True, False):
                    res, unpriced = [], 0
                    for a in alerts:
                        if not flt(a):
                            continue
                        m = a['mint']
                        if entry == 'alert':
                            t = max(a['t'], a['rated_t'] or a['t']) if fname.startswith('healthy,') else a['t']
                        else:
                            t = runners.get(m)
                            if t is None or t < a['t']:
                                continue
                        r = simulate(trades.get(m) or [], t, stop, lock, size, fee, tx, latency, horizon_s, migrated.get(m))
                        if r is None:
                            unpriced += 1; continue
                        res.append(r)
                        if entry == 'alert' and fname == 'healthy, not grey (live rule)' and stop == 0.10 and lock:
                            per_trade.append({'mint': m, 'symbol': a.get('symbol'), 't': t, 'tier': a['tier'], **r})
                    rows.append(summary(entry, fname, stop, lock, res, unpriced))
    return {'coverage': cover, 'rows': rows, 'live_rule_trades': per_trade}


def summary(entry, fname, stop, lock, res, unpriced):
    pn = [r['pnl_sol'] for r in res]
    reasons = defaultdict(int)
    for r in res:
        reasons[r['reason']] += 1
    return {'entry': entry, 'filter': fname, 'stop': f'-{int(stop * 100)}%' if stop else 'none', 'lock': lock,
            'trades': len(res), 'unpriced': unpriced, 'win_pct': round(100 * sum(p > 0 for p in pn) / len(pn), 1) if pn else None,
            'pnl_sol': round(sum(pn), 2), 'avg_sol': round(statistics.mean(pn), 3) if pn else None,
            'median_sol': round(statistics.median(pn), 3) if pn else None, 'best_sol': max(pn) if pn else None,
            'worst_sol': min(pn) if pn else None, 'reasons': dict(reasons)}


def table(out, top=None):
    rows = sorted(out['rows'], key=lambda r: (r['avg_sol'] is None, -(r['avg_sol'] or 0)))
    lines = [f"{'entry':15} {'filter':34} {'stop':5} {'lock':4} {'n':>5} {'win%':>5} {'pnl SOL':>9} {'avg':>7} {'median':>7}"]
    for r in rows[:top] if top else rows:
        lines.append(f"{r['entry']:15} {r['filter']:34} {r['stop']:5} {'yes' if r['lock'] else 'no':4} {r['trades']:5} "
                     f"{r['win_pct'] if r['win_pct'] is not None else '-':>5} {r['pnl_sol']:9.2f} {r['avg_sol'] if r['avg_sol'] is not None else '-':>7} "
                     f"{r['median_sol'] if r['median_sol'] is not None else '-':>7}")
    return '\n'.join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--db', required=True)
    ap.add_argument('--backup', default='~/respaldo-grabador')
    ap.add_argument('--days', type=float, default=7)
    ap.add_argument('--until', type=float, default=None, help='unix time; default: the newest recorder file')
    ap.add_argument('--size', type=float, default=2.0)
    ap.add_argument('--fee-pct', type=float, default=2.25)
    ap.add_argument('--tx', type=float, default=0.0042)
    ap.add_argument('--horizon-h', type=float, default=6)
    ap.add_argument('--out', default=None)
    o = ap.parse_args()
    files = glob.glob(os.path.join(os.path.expanduser(o.backup), '**', '*.jsonl.gz'), recursive=True)
    newest = max((_file_time(f) for f in files), default=time.time())
    # alerts need their whole horizon inside the recorded hours
    until = o.until or (newest + 3600 - o.horizon_h * 3600)
    since = until - o.days * 86400
    alerts, runners = load_alerts(o.db, since, until)
    mints = {a['mint'] for a in alerts}
    trades, migrated, other, n_files = load_trades(o.backup, mints, since, until + o.horizon_h * 3600 + 86400)
    out = run(alerts, runners, trades, migrated, other, o.size, o.fee_pct / 100, o.tx, 2.0, o.horizon_h * 3600)
    out['window'] = {'since': datetime.fromtimestamp(since, timezone.utc).isoformat(), 'until': datetime.fromtimestamp(until, timezone.utc).isoformat(),
                     'recorder_files': n_files, 'horizon_h': o.horizon_h, 'size_sol': o.size, 'fee_pct': o.fee_pct, 'tx_sol': o.tx}
    print(json.dumps({'window': out['window'], 'coverage': out['coverage']}, indent=1))
    print(table(out))
    if o.out:
        with open(o.out, 'w') as f:
            json.dump(out, f, indent=1)


if __name__ == '__main__':
    main()
