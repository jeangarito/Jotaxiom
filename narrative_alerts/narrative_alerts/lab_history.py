"""Strategy lab on the recorder history: the same strategies as lab.py, run on weeks of past pump.fun trades instead of waiting for
new coins. Read-only on the recorder backup (hourly .jsonl.gz files); results go to a separate SQLite file with the same
lab_trades table, so the usual report reads it:

    nice -n 19 python -m narrative_alerts.lab_history --backup ~/respaldo-grabador --out ~/lab_history.sqlite [--from 2026-11-01] [--to 2026-12-23]
    python -m narrative_alerts.lab 60 ~/lab_history.sqlite
    (--no-fees: the edge before costs; --size-usd 50: a bigger trade, where the fixed transaction fee weighs less)

Streams the files in time order, one line at a time. A coin is kept in memory from its creation (C line) and replayed once its
window is over (60 min to enter + 60 min to hold + margin); a coin still under the lowest market cap line after its first hour
is dropped then, which is most of them. Only SOL-quoted curves (the recorder does not say which token other curves are quoted in).
SOL price: CoinGecko's daily close (public, no key), or --sol-usd. Coins already in the output file are skipped, so a run can be
stopped and started again."""
import argparse, glob, json, os, sqlite3, sys, time
import httpx
from launch_risk.features import SUPPLY
from launch_risk.survival import _file_time, _lines, _mint_of
from . import lab

ENTER_S = max(v['age'] for v in lab.VARIANTS.values()) * 60
DONE_S = ENTER_S + lab.MAX_HOLD_S + 300


def sol_prices(start_t, end_t, log=print):
    """{'YYYY-MM-DD': usd} daily SOL price from CoinGecko's public API."""
    days = int((time.time() - start_t) / 86400) + 2
    try:
        r = httpx.get('https://api.coingecko.com/api/v3/coins/solana/market_chart',
                      params={'vs_currency': 'usd', 'days': days, 'interval': 'daily'}, timeout=30)
        r.raise_for_status()
        return {time.strftime('%Y-%m-%d', time.gmtime(ms / 1000)): p for ms, p in r.json()['prices']}
    except Exception as e:
        log(f'SOL price from CoinGecko failed ({type(e).__name__}); pass --sol-usd'); return {}


def price_for(prices, t, fixed=None):
    if fixed:
        return fixed
    d = time.strftime('%Y-%m-%d', time.gmtime(t))
    if d in prices:
        return prices[d]
    older = [k for k in prices if k <= d]
    return prices[max(older)] if older else None


def trade_of(ev):
    """Recorder T line -> lab trade, or None for a curve not quoted in SOL.
    ['T', t_recv, slot, mint, is_buy, sol_lamports, token_units, wallet, block_ts, vsol, vtok, rsol, rtok, sig]"""
    vs, vt, rs = ev[9] / 1e9, ev[10] / 1e6, ev[11] / 1e9
    if vs <= 0 or vt <= 0 or abs(vs - rs - 30.0) >= 1.0:
        return None
    return (ev[1], ev[2], ev[7], bool(ev[4]), ev[5] / 1e9, ev[6] / 1e6, vs / vt)


def as_dicts(rows):
    return [{'t': t, 'slot': s, 'wallet': w, 'side': 'buy' if b else 'sell', 'sol': sol, 'tokens': tok, 'price': p, 'sol_curve': True}
            for t, s, w, b, sol, tok, p in rows]


class Out:
    def __init__(self, path):
        self.con = sqlite3.connect(path)
        self.con.executescript('CREATE TABLE IF NOT EXISTS lab_trades (mint TEXT PRIMARY KEY, created_t REAL, data TEXT);'
                               'CREATE INDEX IF NOT EXISTS lab_trades_t ON lab_trades(created_t);'
                               'CREATE TABLE IF NOT EXISTS lab_seen (mint TEXT PRIMARY KEY);')
        self.seen = {r[0] for r in self.con.execute('SELECT mint FROM lab_seen')}

    def add(self, mint, created_t, data):
        if data is not None:
            self.con.execute('INSERT OR IGNORE INTO lab_trades VALUES (?,?,?)', (mint, created_t, json.dumps(data, separators=(',', ':'))))
        self.con.execute('INSERT OR IGNORE INTO lab_seen VALUES (?)', (mint,)); self.seen.add(mint)

    def commit(self):
        self.con.commit()


def run(files, out: Out, prices, costs, fixed_sol=None, log=print):
    """Stream the hourly files; returns counts."""
    live = {}          # mint -> [created_t, [trade tuples], max price, migrated_t]
    n = {'created': 0, 'replayed': 0, 'traded': 0, 'dropped': 0, 'skipped_done': 0}
    low_usd = min(v['mc'] for v in lab.VARIANTS.values())

    def finish(m, c):
        sol = price_for(prices, c[0], fixed_sol)
        if not sol:
            return
        res = None
        if c[2] * SUPPLY * sol >= low_usd:
            n['replayed'] += 1
            r = lab.replay(as_dicts(c[1]), c[0], sol, costs, c[3])
            if r:
                res = {'sol_usd': round(sol, 2), 'v': r, 'history': True}; n['traded'] += 1
        out.add(m, c[0], res)

    for i, f in enumerate(sorted(files, key=_file_time)):
        t0 = time.time(); hour_end = _file_time(f) + 3600
        for line in _lines(f):
            k = line[:4]
            if k == '["T"':
                m = _mint_of(line); c = live.get(m)
                if c is None:
                    continue
                tr = trade_of(json.loads(line))
                if tr and tr[0] <= c[0] + DONE_S:
                    c[1].append(tr)
                    if tr[6] > c[2]: c[2] = tr[6]
            elif k == '["C"':
                ev = json.loads(line); m = ev[3]
                if m in out.seen:
                    n['skipped_done'] += 1; continue
                if m not in live:
                    live[m] = [ev[1], [], 0.0, None]; n['created'] += 1
            elif k == '["M"':
                ev = json.loads(line); c = live.get(ev[3])
                if c and c[3] is None: c[3] = ev[1]
        for m, c in list(live.items()):          # coins whose window ended, or still too small after their first hour
            if hour_end >= c[0] + DONE_S:
                finish(m, c); del live[m]
            elif hour_end >= c[0] + ENTER_S:
                sol = price_for(prices, c[0], fixed_sol)
                if sol and c[2] * SUPPLY * sol < low_usd:
                    out.add(m, c[0], None); del live[m]; n['dropped'] += 1
        out.commit()
        log(f'{os.path.basename(f)}: {time.time() - t0:.0f}s · coins open {len(live)} · created {n["created"]} · replayed {n["replayed"]} '
            f'· traded by a strategy {n["traded"]}')
    return n


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--backup', default=os.path.expanduser('~/respaldo-grabador'))
    ap.add_argument('--out', default=os.path.expanduser('~/lab_history.sqlite'))
    ap.add_argument('--from', dest='start', help='first UTC day, YYYY-MM-DD')
    ap.add_argument('--to', dest='end', help='last UTC day, YYYY-MM-DD')
    ap.add_argument('--sol-usd', type=float, help='fixed SOL price instead of CoinGecko daily prices')
    ap.add_argument('--size-usd', type=float, default=10.0, help='dollars per trade (default 10)')
    ap.add_argument('--tx-sol', type=float, help='priority + tip per transaction in SOL (default LAB_TX_SOL, 0.0042)')
    ap.add_argument('--no-fees', action='store_true', help='no pump.fun, app or transaction fees: shows the edge before costs')
    a = ap.parse_args(argv)
    files = glob.glob(os.path.join(a.backup, '*.jsonl.gz'))
    day = lambda f: os.path.basename(f)[:10]
    files = [f for f in files if (not a.start or day(f) >= a.start) and (not a.end or day(f) <= a.end)]
    if not files:
        sys.exit('no recorder files in that range')
    ts = sorted(_file_time(f) for f in files)
    prices = {} if a.sol_usd else sol_prices(ts[0], ts[-1])
    if not a.sol_usd and not prices:
        sys.exit('no SOL prices')
    print(f'{len(files)} hourly files, {day(min(files, key=_file_time))} to {day(max(files, key=_file_time))}; '
          f'{len(lab.VARIANTS)} strategies; output {a.out}', flush=True)
    costs = lab.Costs(size_usd=a.size_usd, **({'tx_sol': a.tx_sol} if a.tx_sol is not None else {}), **({'pump_fee_pct': 0, 'app_fee_pct': 0, 'tx_sol': 0} if a.no_fees else {}))
    print(f'${costs.size_usd:g} per trade, fees {"off" if a.no_fees else "on"}, {costs.tx_sol:g} SOL per transaction', flush=True)
    n = run(files, Out(a.out), prices, costs, a.sol_usd, log=lambda s: print(s, flush=True))
    print('done:', n, flush=True)


if __name__ == '__main__':
    main()
