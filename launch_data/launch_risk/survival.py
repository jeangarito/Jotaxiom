"""Launch Survival (built from 2026-12-01 for the Long Tail hackathon).

Question: do pump.fun tokens that were sniped in block 0 survive less after they migrate to PumpSwap?
  - Solana side (ours): the recorder sees every creation, trade and migration of the pump.fun program. From it we take each
    migrated token, its creator and its block-0 bucket, with the SAME rule as Block 0 Watch (stats.HourlyStats.add).
  - CoinGecko side: for each migrated token, its PumpSwap pool and that pool's daily OHLCV (USD volume) from the CoinGecko
    onchain API (GeckoTerminal data). Survival = real trading volume on day N after migration.

Why volume and not liquidity: after migration the pool liquidity stays locked, so dead tokens keep showing ~$1-2k of liquidity
with zero trades. A token is ALIVE on day N if its PumpSwap pool traded at least THRESHOLD USD during UTC day (migration day + N).
CoinGecko returns no daily candle for a day without trades, which we count as 0 volume.

Three steps, each resumable, low memory (one file at a time), meant to run with `nice` on a small server:
  scan    read the recorder backup (hourly .jsonl.gz) -> tokens.json   (migrations + block-0 bucket)
  enrich  ask CoinGecko for pool + daily volume      -> cg_cache.json (only what is missing or has crossed a new milestone)
  report  join both                                  -> survival.json (served by the free /survival page)
The CoinGecko key is read from the environment (COINGECKO_API_KEY) and never printed or saved. COINGECKO_PLAN=demo uses a free
Demo key (public API host, keep --per-minute at 25 or less); the default 'pro' is for paid keys."""
import argparse, glob, gzip, json, os, re, signal, sys, time, urllib.error, urllib.request, zlib
from datetime import datetime, timezone
from .stats import HourlyStats, WINDOW_S

DAYS = (1, 3, 7, 14, 30)
THRESHOLDS = (100, 1000, 10000)
MAIN_THRESHOLD = 1000
BUCKETS = ('none', '0-5%', '5-15%', '15%+', 'unknown')
FEE_DAY = '2026-12-04'
# pump.fun's block-0 fee, one entry per step: (start UTC, epoch seconds, fee). Start = time of pump.fun's "now live" post on X
# (5:09 p.m. Atlantic time = 21:09 UTC). Add a line here each time pump.fun announces a higher fee.
FEE_STEPS = (('2026-12-04T21:09Z', 1796418540, '1%'),)
FEE_TS = FEE_STEPS[0][1]
CG_BASE = 'https://pro-api.coingecko.com/api/v3/onchain/networks/solana'
CG_PLANS = {'pro': (CG_BASE, 'x-cg-pro-api-key'),                                       # paid plans (Analyst, Lite, Pro...)
            'demo': ('https://api.coingecko.com/api/v3/onchain/networks/solana', 'x-cg-demo-api-key')}   # free Demo key


# ---------------------------------------------------------------- scan (Solana data from our recorder)

def _file_time(path):
    m = re.search(r'(20\d\d)-(\d\d)-(\d\d)_(\d\d)', os.path.basename(path))
    return datetime(*map(int, m.groups()), tzinfo=timezone.utc).timestamp() if m else os.path.getmtime(path)


BAD_FILES = set()


def _lines(path):
    """Lines of one hourly file. A damaged file (bad gzip block, cut off) is read up to the damage, then skipped and remembered:
    one broken hour must not stop a month-long scan."""
    try:
        with gzip.open(path, 'rt') as f:
            for line in f:
                yield line
    except (OSError, EOFError, zlib.error, UnicodeDecodeError) as e:
        if path not in BAD_FILES: print(f'skipped damaged file {os.path.basename(path)}: {type(e).__name__}: {e}', flush=True)
        BAD_FILES.add(path)


def _mint_of(line):
    """Fast path: the 4th JSON string of a C/T/M line is the mint (['T', t, slot, "mint", ...]); no json parse needed to filter."""
    parts = line.split('"', 4)
    return parts[3] if len(parts) > 3 else None


def bucket_of(created_t, trades, creator):
    """Block-0 bucket with the Block 0 Watch rule (stats.HourlyStats.add). One difference, on purpose: Block 0 Watch only counts
    SOL-quoted curves because it also measures 'reached 200 SOL'; block-0 buying as a share of supply does not depend on the quote
    token, so here every curve gets a bucket and the curve type is kept apart ('sol' or 'other')."""
    curve = None if not trades else 'sol' if all(x.get('sol_curve', True) for x in trades) else 'other'   # no trades: curve not known
    hs = HourlyStats(None); r = hs.add(created_t, [dict(x, sol_curve=True) for x in trades], creator)
    if r: return r[0], None, curve
    a = next(iter(hs.hours.values()))
    return 'unknown', ('no_trades_20m' if a['no_trades'] else 'slot_missing'), curve


class _Acc:
    """Keeps only what the block-0 rule needs from the first 20 minutes: the first trade, the trades in its slot (block 0),
    the highest price and whether every trade was on a SOL curve. Thousands of trades per token never sit in memory."""
    __slots__ = ('first', 'block0', 'maxp', 'sol')

    def __init__(self): self.first, self.block0, self.maxp, self.sol = None, [], 0.0, True

    def add(self, tr):
        if self.first is None: self.first = tr
        if tr['slot'] is not None and tr['slot'] == self.first['slot']: self.block0.append(tr)
        self.maxp = max(self.maxp, tr['price']); self.sol = self.sol and tr['sol_curve']

    def trades(self, created_t):
        if self.first is None: return []
        L = self.block0 if self.block0 else [self.first]
        tail = {'t': created_t + WINDOW_S, 'slot': -1, 'wallet': '', 'side': 'sell', 'sol': 0.0, 'tokens': 0.0, 'price': self.maxp, 'sol_curve': self.sol}
        return sorted(L, key=lambda x: (x['t'], x['slot'] or 0)) + [tail]


def trade_from_event(ev):
    """['T', t_recv, slot, mint, is_buy, sol_lamports, token_units, wallet, block_ts, vsol, vtok, rsol, rtok, sig]"""
    vs, vt, rs = ev[9] / 1e9, ev[10] / 1e6, ev[11] / 1e9
    if vs <= 0 or vt <= 0: return None
    return {'t': ev[1], 'slot': ev[2], 'wallet': ev[7], 'side': 'buy' if ev[4] else 'sell', 'sol': ev[5] / 1e9,
            'tokens': ev[6] / 1e6, 'price': vs / vt, 'sol_curve': abs(vs - rs - 30.0) < 1.0}


def scan(files, log=print):
    """Two streaming passes over the hourly files. Pass 1: migrations (M) and their pool (W). Pass 2: for migrated tokens only,
    the creation (C) and the trades in the first 20 minutes, to compute the block-0 bucket."""
    files = sorted(files, key=_file_time)
    mig, pool = {}, {}
    for i, f in enumerate(files):
        for line in _lines(f):
            if line.startswith('["M"'):
                ev = json.loads(line)
                if isinstance(ev[3], str) and ev[3] not in mig: mig[ev[3]] = ev[1]
            elif line.startswith('["W"'):
                ev = json.loads(line)
                if len(ev) > 3 and isinstance(ev[2], str): pool.setdefault(ev[2], ev[3])
        if i % 100 == 0: log(f'pass 1: {i + 1}/{len(files)} files, {len(mig)} migrations')
    created, acc = {}, {}
    for i, f in enumerate(files):
        for line in _lines(f):
            if not (line.startswith('["C"') or line.startswith('["T"')): continue
            m = _mint_of(line)
            if m not in mig: continue
            ev = json.loads(line)
            if ev[0] == 'C':
                created.setdefault(m, (ev[1], ev[6], ev[8]))         # (t, creator, symbol)
            elif m in created and ev[1] <= created[m][0] + WINDOW_S:
                tr = trade_from_event(ev)
                if tr: acc.setdefault(m, _Acc()).add(tr)
        if i % 100 == 0: log(f'pass 2: {i + 1}/{len(files)} files')
    out = {}
    for m, tm in mig.items():
        c = created.get(m)
        if c:
            b, why, curve = bucket_of(c[0], acc[m].trades(c[0]) if m in acc else [], c[1])
        else:
            b, why, curve = 'unknown', 'created_before_backup', None
        out[m] = {'migrated_t': tm, 'created_t': c[0] if c else None, 'creator': c[1] if c else None, 'symbol': c[2] if c else None,
                  'bucket': b, 'unknown_reason': why, 'curve': curve, 'pool_hint': pool.get(m)}
    return out


# ---------------------------------------------------------------- enrich (CoinGecko onchain API)

class Transient(Exception):
    """CoinGecko did not answer after several tries (timeout, 408, 429, 5xx). The token is skipped this run and retried next run."""


RETRY_CODES = {408, 425, 429, 500, 502, 503, 504}


class CoinGecko:
    def __init__(self, key, per_minute=200, max_calls=5000, opener=None, plan='pro'):
        self.base, self.header = CG_PLANS[plan]
        self.key, self.gap, self.max_calls, self.calls, self._last = key, 60.0 / per_minute, max_calls, 0, 0.0
        self.opener = opener or urllib.request.urlopen

    def get(self, path):
        if self.calls >= self.max_calls: raise RuntimeError('call budget for this run reached')
        for attempt in range(4):
            wait = self._last + self.gap - time.time()
            if wait > 0: time.sleep(wait)
            self._last = time.time(); self.calls += 1
            req = urllib.request.Request(self.base + path, headers={self.header: self.key, 'accept': 'application/json'})
            try:
                with self.opener(req, timeout=20) as r: return json.load(r)
            except urllib.error.HTTPError as e:
                if e.code == 404: return None
                if e.code in RETRY_CODES or e.code >= 500: time.sleep(2 ** attempt * 5); continue
                raise                                                  # 401/403...: a real problem, stop the run (progress is saved)
            except (urllib.error.URLError, TimeoutError, ConnectionError): time.sleep(2 ** attempt * 2)
        raise Transient(path.split('?')[0])


def pick_pool(pools_json):
    """The PumpSwap pool with the most liquidity (that is where post-migration trading happens)."""
    rows = []
    for p in (pools_json or {}).get('data', []):
        dex = ((p.get('relationships') or {}).get('dex') or {}).get('data', {}).get('id')
        a = p.get('attributes') or {}
        if dex == 'pumpswap':
            rows.append((float(a.get('reserve_in_usd') or 0), a.get('address'), a.get('pool_created_at')))
    if not rows: return None
    rows.sort(reverse=True)
    return {'address': rows[0][1], 'created': rows[0][2], 'liquidity_usd': rows[0][0]}


def daily_volume(ohlcv_json):
    """{'YYYY-MM-DD': usd_volume} from a CoinGecko pool OHLCV (day) response."""
    rows = (((ohlcv_json or {}).get('data') or {}).get('attributes') or {}).get('ohlcv_list') or []
    return {datetime.fromtimestamp(r[0], timezone.utc).strftime('%Y-%m-%d'): float(r[5]) for r in rows}


def _age_days(t, now): return (now - t) / 86400.0


def _milestone(age):
    """Highest day N in DAYS whose UTC day is complete (age >= N + 1)."""
    done = [d for d in DAYS if age >= d + 1]
    return done[-1] if done else 0


def needs_fetch(entry, migrated_t, now):
    if entry is None or entry.get('status') == 'pending': return True
    if entry.get('status') == 'no_pumpswap_pool' and now - entry.get('fetched', 0) < 3 * 86400: return False
    return _milestone(_age_days(migrated_t, entry.get('fetched', 0))) < _milestone(_age_days(migrated_t, now))


def enrich(tokens, cache, cg, now=None, log=print, checkpoint=None):
    now = now or time.time()
    todo = sorted((m for m, t in tokens.items() if _age_days(t['migrated_t'], now) >= 2 and needs_fetch(cache.get(m), t['migrated_t'], now)),
                  key=lambda m: tokens[m]['migrated_t'])
    log(f'enrich: {len(todo)} tokens to fetch (call budget {cg.max_calls - cg.calls})')
    skipped = streak = 0
    for i, m in enumerate(todo):
        e = cache.get(m) or {}
        try:
            if not e.get('pool'):
                pool = pick_pool(cg.get(f'/tokens/{m}/pools?page=1'))
                if not pool:
                    cache[m] = {'status': 'no_pumpswap_pool', 'fetched': now}; continue
                e['pool'] = pool
            vol = daily_volume(cg.get(f"/pools/{e['pool']['address']}/ohlcv/day?limit=60"))
            cache[m] = {'status': 'ok', 'pool': e['pool'], 'daily_volume_usd': vol, 'fetched': now}; streak = 0
        except Transient as ex:
            skipped += 1; streak += 1
            if e.get('pool') and m not in cache: cache[m] = {'status': 'pending', 'pool': e['pool'], 'fetched': 0}   # keep the pool, retry OHLCV
            if streak >= 20: log(f'enrich: stopped, CoinGecko failing 20 times in a row (last: {ex})'); break
            continue
        except RuntimeError as ex:
            log(f'enrich: stopped after {i} tokens: {ex}'); break
        if i % 200 == 0:
            log(f'enrich: {i}/{len(todo)} ({cg.calls} calls)')
            if checkpoint and i: checkpoint(cache)
    if skipped: log(f'enrich: {skipped} tokens skipped after retries (CoinGecko timeouts); they are retried next run')
    return cache


# ---------------------------------------------------------------- report (the insight)

def _day(t, n): return datetime.fromtimestamp(t + n * 86400, timezone.utc).strftime('%Y-%m-%d')


def survival_report(tokens, cache, now=None):
    now = now or time.time()
    cell = lambda: {'n': 0, **{f'alive_{x}': 0 for x in THRESHOLDS}}
    groups = {'all': {}, 'before_fee': {}, 'after_fee': {}, 'sol_curve_only': {}}
    for g in groups.values():
        for b in BUCKETS: g[b] = {str(d): cell() for d in DAYS}
    counts = {'migrated': len(tokens), 'checked': 0, 'no_pumpswap_pool': 0, 'waiting': 0,
              'bucket_unknown': {}, 'by_bucket': {b: 0 for b in BUCKETS}, 'by_curve': {}}
    examples, mins = [], {}
    for m, t in tokens.items():
        e = cache.get(m)
        if not e or e['status'] == 'pending': counts['waiting'] += 1; continue
        if e['status'] == 'no_pumpswap_pool': counts['no_pumpswap_pool'] += 1; continue
        counts['checked'] += 1; counts['by_bucket'][t['bucket']] += 1
        curve = None if t.get('unknown_reason') == 'no_trades_20m' else t.get('curve')   # files scanned before this fix said 'sol'
        cv = curve or 'unknown'; counts['by_curve'][cv] = counts['by_curve'].get(cv, 0) + 1
        if t.get('created_t'):
            for g in ('all',) + (('sol_curve_only',) if curve == 'sol' else ()):
                mins.setdefault(g, {}).setdefault(t['bucket'], []).append((t['migrated_t'] - t['created_t']) / 60)
        if t['bucket'] == 'unknown': counts['bucket_unknown'][t['unknown_reason']] = counts['bucket_unknown'].get(t['unknown_reason'], 0) + 1
        age = _age_days(t['migrated_t'], min(now, e['fetched']))
        cohort = 'after_fee' if (t['created_t'] or t['migrated_t']) >= FEE_TS else 'before_fee'   # exact time, not the day
        vols = e['daily_volume_usd']
        for d in DAYS:
            if age < d + 1: continue
            v = vols.get(_day(t['migrated_t'], d), 0.0)
            for g in ('all', cohort) + (('sol_curve_only',) if curve == 'sol' else ()):
                c = groups[g][t['bucket']][str(d)]; c['n'] += 1
                for x in THRESHOLDS: c[f'alive_{x}'] += v >= x
        if len(examples) < 400:
            examples.append({'mint': m, 'symbol': t.get('symbol'), 'bucket': t['bucket'], 'migrated_utc': _day(t['migrated_t'], 0),
                             'pool': e['pool']['address'], 'volume_day': {str(d): round(vols.get(_day(t['migrated_t'], d), 0.0), 2)
                                                                          for d in DAYS if age >= d + 1}})
    for g in groups.values():
        for b in BUCKETS:
            for c in g[b].values():
                for x in THRESHOLDS: c[f'alive_{x}_pct'] = round(100.0 * c[f'alive_{x}'] / c['n'], 1) if c['n'] else None
    return {'generated_utc': datetime.fromtimestamp(now, timezone.utc).strftime('%Y-%m-%dT%H:%MZ'),
            'definition': f'alive on day N = the token\'s PumpSwap pool traded >= threshold USD during UTC day (migration day + N). '
                          f'Main threshold ${MAIN_THRESHOLD}. Liquidity is not used: it stays locked in dead pools.',
            'days': list(DAYS), 'thresholds_usd': list(THRESHOLDS), 'main_threshold_usd': MAIN_THRESHOLD, 'fee_day': FEE_DAY,
            'fee_start_utc': FEE_STEPS[0][0], 'fee_steps': [{'from_utc': a, 'fee': c} for a, _, c in FEE_STEPS],
            'counts': counts, 'survival': groups, 'examples': examples,
            'median_minutes_to_migrate': {g: {b: round(sorted(v)[len(v) // 2], 1) for b, v in d.items()} for g, d in mins.items()},
            'sources': {'solana': 'pump.fun program events recorded by Jotaxiom (creations, trades, migrations)',
                        'coingecko': 'CoinGecko API onchain endpoints: token pools and pool OHLCV (daily USD volume)'}}


# ---------------------------------------------------------------- CLI

def _load(path, default):
    try:
        with open(path) as f: return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError): return default


def _save(path, obj):
    tmp = path + '.tmp'
    with open(tmp, 'w') as f: json.dump(obj, f)
    os.replace(tmp, path)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('step', choices=('scan', 'enrich', 'report', 'all'))
    ap.add_argument('--backup', default=os.path.expanduser('~/respaldo-grabador'))
    ap.add_argument('--out', default='survival_data')
    ap.add_argument('--since', help='only backup files from this UTC date (YYYY-MM-DD)')
    ap.add_argument('--max-calls', type=int, default=5000, help='CoinGecko call budget for this run')
    ap.add_argument('--per-minute', type=int, default=200)
    a = ap.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)
    P = lambda n: os.path.join(a.out, n)
    if a.step in ('scan', 'all'):
        files = glob.glob(os.path.join(a.backup, '*.jsonl.gz'))
        if a.since: files = [f for f in files if os.path.basename(f) >= a.since]
        tokens = scan(files); _save(P('tokens.json'), tokens); print(f'scan: {len(tokens)} migrated tokens -> tokens.json')
        _save(P('scan_meta.json'), {'files': len(files), 'damaged_files_skipped': sorted(os.path.basename(f) for f in BAD_FILES)})
        print(f'scan: {len(BAD_FILES)} damaged files skipped (listed in scan_meta.json)')
    if a.step in ('enrich', 'all'):
        key = os.environ.get('COINGECKO_API_KEY')
        if not key: sys.exit('COINGECKO_API_KEY is not set')
        plan = os.environ.get('COINGECKO_PLAN', 'pro').strip().lower()
        if plan not in CG_PLANS: sys.exit('COINGECKO_PLAN must be pro or demo')
        cache = _load(P('cg_cache.json'), {}); cg = CoinGecko(key, a.per_minute, a.max_calls, plan=plan)
        signal.signal(signal.SIGTERM, lambda *a: sys.exit('stopped by SIGTERM'))   # a plain `kill` still saves what was fetched
        try: enrich(_load(P('tokens.json'), {}), cache, cg, checkpoint=lambda c: _save(P('cg_cache.json'), c))   # filled in place
        finally: _save(P('cg_cache.json'), cache); print(f'enrich: {cg.calls} CoinGecko calls this run')
    if a.step in ('report', 'all'):
        r = survival_report(_load(P('tokens.json'), {}), _load(P('cg_cache.json'), {}))
        sh = _load(P('shift.json'), {})                                # block shift after the fee (launch_risk.shift), if computed
        if sh: r['shift'] = {k: v for k, v in sh.items() if k != 'raw_days'}
        _save(P('survival.json'), r)
        c = r['counts']; print(f"report: {c['checked']} checked, {c['no_pumpswap_pool']} without PumpSwap pool, {c['waiting']} waiting")
        print('  SOL curves only, $1,000/day:')
        for b in BUCKETS:
            row = r['survival']['sol_curve_only'][b]   # main view: SOL curves
            print(f"  {b:>7}: " + '  '.join(f"d{d}={row[str(d)]['alive_1000_pct']}% (n={row[str(d)]['n']})" for d in DAYS))


if __name__ == '__main__':
    main()
