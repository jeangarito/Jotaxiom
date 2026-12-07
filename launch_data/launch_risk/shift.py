"""Block Shift Watch (built 2026-12-04): did sniping move from block 0 to block 1 after pump.fun's block-0 fee?

pump.fun starts a block-0 fee on 2026-12-04 and raises it every couple of days. A fair worry: snipers just buy one block later.
Block 0 Watch takes the slot of the FIRST trade as block 0, which would hide that move (a sniper alone in block 1 would look like
block 0). Here every window is measured from the EXACT creation slot of the CreateEvent:
  block 0      = the creation slot
  blocks 1-2   = the next two slots (~0.4-0.8 s later)
  blocks 3-5   = the three after that (~1.2-2 s later)
For each window: the share of supply bought by wallets other than the creator. Per UTC day of creation, SOL-quoted curves only
(same base as Block 0 Watch): how many launches had any such buying, and how many had 15%+ ('heavy').

Reads the recorder backup (hourly .jsonl.gz), one file at a time, low memory. No CoinGecko calls. Results per day are cached in
shift.json, so a daily run only re-reads the newest days.
    python -m launch_risk.shift --backup ~/respaldo-grabador --out survival_data
"""
import argparse, glob, json, os, re, time
from collections import defaultdict
from .features import SUPPLY
from .stats import WINDOW_S
from .survival import _file_time, _lines, _mint_of, BAD_FILES, FEE_DAY, FEE_STEPS

WINDOWS = (('block0', 0, 0), ('blocks1_2', 1, 2), ('blocks3_5', 3, 5))
LAST = 5            # last slot offset we need
HEAVY = 15.0        # % of supply
VERSION = 2         # cache format: v2 adds the creator's own block-0 buy (dev_block0); an older cache is re-read in full


def _new_day():
    return {'launches': 0, 'sol': 0, 'not_sol': 0, 'no_trades': 0,
            **{w: {'any': 0, 'heavy': 0, 'share_sum': 0.0} for w, _, _ in WINDOWS},
            'blocks0_5': {'any': 0, 'heavy': 0, 'share_sum': 0.0}, 'moved': 0,
            'dev_block0': {'any': 0, 'heavy': 0, 'share_sum': 0.0}}


class _Tok:
    __slots__ = ('t', 'slot', 'creator', 'buys', 'first_curve', 'dev0')   # first_curve: None until a trade, then 'sol' or 'other'

    def __init__(self, t, slot, creator):
        self.t, self.slot, self.creator, self.buys, self.first_curve = t, slot, creator, [0.0] * (LAST + 1), None
        self.dev0 = 0.0                                                    # creator's own buys in the creation slot (exempt from the fee)


def _close(day, tok):
    d = day; d['launches'] += 1
    if tok.first_curve is None: d['no_trades'] += 1; return
    if tok.first_curve != 'sol': d['not_sol'] += 1; return
    d['sol'] += 1
    pct = [100.0 * x / SUPPLY for x in tok.buys]
    shares = {w: sum(pct[a:b + 1]) for w, a, b in WINDOWS}
    shares['blocks0_5'] = sum(pct)
    for w, s in shares.items():
        d[w]['any'] += s > 0; d[w]['heavy'] += s >= HEAVY; d[w]['share_sum'] += s
    d['moved'] += shares['block0'] == 0 and shares['blocks1_2'] > 0      # nothing in block 0, buying right after
    dev = 100.0 * tok.dev0 / SUPPLY; c = d['dev_block0']
    c['any'] += dev > 0; c['heavy'] += dev >= HEAVY; c['share_sum'] += dev


BAD_LINES = {}       # file name -> lines that could not be read (cut or malformed); skipped, like damaged files


def scan_days(files, log=print):
    """files: hourly backup files. Returns {day: counters} for the UTC days of creation found in them.
    A line that cannot be read (cut, malformed, missing fields) is skipped and counted per file: one bad line must not stop the run."""
    BAD_LINES.clear()                                                    # per run: re-reading a file must not double its count
    days = defaultdict(_new_day); open_ = {}; st = {'last_t': 0.0}; k = 0
    for i, f in enumerate(sorted(files, key=_file_time)):
        name = os.path.basename(f)
        for line in _lines(f):
            k += 1
            if k % 5000 == 0: _sweep(open_, days, st['last_t'])
            try: _line(line, open_, days, st)
            except (ValueError, IndexError, TypeError, KeyError, AttributeError):
                if name not in BAD_LINES: log(f'shift: skipping unreadable lines in {name}')
                BAD_LINES[name] = BAD_LINES.get(name, 0) + 1
        _sweep(open_, days, st['last_t'])
        if i % 100 == 0: log(f'shift: {i + 1} files, {len(days)} days')
    _sweep(open_, days, float('inf'))
    return dict(days)


def _line(line, open_, days, st):
    if line.startswith('["C"'):
        ev = json.loads(line)
        if isinstance(ev[3], str) and isinstance(ev[2], int) and ev[3] not in open_:
            open_[ev[3]] = _Tok(float(ev[1]), ev[2], ev[6])
        st['last_t'] = max(st['last_t'], float(ev[1]))
    elif line.startswith('["T"'):
        tok = open_.get(_mint_of(line))
        if tok is None: return
        ev = json.loads(line); t = float(ev[1]); st['last_t'] = max(st['last_t'], t)
        slot = ev[2]
        if t <= tok.t + WINDOW_S and ev[9] > 0:                              # curve type from ALL trades of the first 20 min (Block 0 Watch rule)
            sol = abs(ev[9] / 1e9 - ev[11] / 1e9 - 30.0) < 1.0
            tok.first_curve = 'sol' if sol and tok.first_curve in (None, 'sol') else 'other'
        if ev[4] and ev[7] != tok.creator and isinstance(slot, int) and 0 <= slot - tok.slot <= LAST:
            tok.buys[slot - tok.slot] += ev[6] / 1e6
        elif ev[4] and ev[7] == tok.creator and slot == tok.slot:
            tok.dev0 += ev[6] / 1e6                                         # the fee exempts the creator: watch if snipers buy through it
    elif line.startswith(('["P"', '["M"', '["W"')):                         # any timestamped line moves the clock
        st['last_t'] = max(st['last_t'], float(line.split(',', 2)[1]))
        if line.startswith('["P"'): _sweep(open_, days, st['last_t'])


def _sweep(open_, days, now):
    """A token is final 20 minutes after its creation (its curve type needs all trades of that window, like Block 0 Watch)."""
    done = [m for m, t in open_.items() if now > t.t + WINDOW_S]
    for m in done:
        t = open_.pop(m)
        _close(days[_day(t.t)], t)


def _day(t):
    return time.strftime('%Y-%m-%d', time.gmtime(t))


def summary(day):
    n = day['sol']
    pct = lambda k: round(100.0 * k / n, 1) if n else None
    out = {'launches': day['launches'], 'sol_curves': n, 'not_sol': day['not_sol'], 'no_trades': day['no_trades'],
           'block0_empty_but_bought_in_blocks1_2_pct': pct(day['moved'])}
    for w in ('block0', 'blocks1_2', 'blocks3_5', 'blocks0_5', 'dev_block0'):
        c = day.get(w)
        if c is None: out[w] = None; continue                            # day cached before v2
        out[w] = {'any_pct': pct(c['any']), 'heavy_15_pct': pct(c['heavy']), 'avg_share_pct': round(c['share_sum'] / n, 2) if n else None}
    return out


def update(backup, out, log=print, redo_last_days=2):
    """Re-read only days not in the cache, plus the last `redo_last_days` days (still filling). Returns the report."""
    path = os.path.join(out, 'shift.json')
    cache, bad = {}, {}
    if os.path.exists(path):
        try:
            with open(path) as f: old = json.load(f)
            cache, bad = old.get('raw_days') or {}, old.get('unreadable_lines_skipped') or {}
            if old.get('version') != VERSION: log('shift: cache from an older version, re-reading every day'); cache, bad = {}, {}
        except Exception: cache, bad = {}, {}
    files = glob.glob(os.path.join(backup, '*.jsonl.gz'))
    by_day = defaultdict(list)
    for f in files:
        m = re.search(r'(20\d\d-\d\d-\d\d)_\d\d', os.path.basename(f))
        if m: by_day[m.group(1)].append(f)
    all_days = sorted(by_day)
    redo = set(all_days[-redo_last_days:]) | {d for d in all_days if d not in cache}
    if redo:
        # a day's launches can have their first seconds in the next hour's file: read each redo day plus the first file after it
        want = set()
        for d in redo:
            want.update(by_day[d])
            nxt = [x for x in all_days if x > d][:1]
            if nxt: want.add(sorted(by_day[nxt[0]], key=_file_time)[0])
        got = scan_days(want, log)
        bad.update(BAD_LINES)
        for d in redo:
            if d in got: cache[d] = got[d]
    first = all_days[0] if all_days else None
    rep = {'version': VERSION, 'fee_day': FEE_DAY, 'fee_steps': [{'from_utc': a, 'fee': c} for a, _, c in FEE_STEPS], 'heavy_threshold_pct': HEAVY, 'first_day_partial': first,
           'days': {d: summary(cache[d]) for d in sorted(cache) if d != first},
           'how': 'Per UTC day of creation, SOL-quoted curves (every trade of the first 20 min on a SOL curve) with at least one trade in 20 min. Windows counted from the exact creation '
                  'slot: block 0, blocks 1-2, blocks 3-5. Share of supply bought by wallets other than the creator. heavy = 15%+ of supply. '
                  'dev_block0 = the creator\'s own buys in block 0 (exempt from the fee). '
                  'Our own recorder of the pump.fun program on Solana; no CoinGecko data.',
           'damaged_files_skipped': sorted(os.path.basename(f) for f in BAD_FILES),
           'unreadable_lines_skipped': dict(sorted(bad.items())), 'raw_days': cache}
    os.makedirs(out, exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w') as f: json.dump(rep, f)
    os.replace(tmp, path)
    return rep


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--backup', default=os.path.expanduser('~/respaldo-grabador'))
    ap.add_argument('--out', default='survival_data')
    a = ap.parse_args(argv)
    rep = update(a.backup, a.out)
    print(f"shift: {len(rep['days'])} days -> {os.path.join(a.out, 'shift.json')}")
    bad = rep['unreadable_lines_skipped']
    if bad: print(f'shift: {sum(bad.values())} unreadable lines skipped in {len(bad)} files: ' + ', '.join(f'{k} ({v})' for k, v in list(bad.items())[:10]))
    for d, s in list(rep['days'].items())[-10:]:
        print(f"  {d}{' (fee)' if d >= FEE_DAY else '      '} sol={s['sol_curves']:>6}  heavy b0={s['block0']['heavy_15_pct']}%  "
              f"b1-2={s['blocks1_2']['heavy_15_pct']}%  b3-5={s['blocks3_5']['heavy_15_pct']}%  b0-5={s['blocks0_5']['heavy_15_pct']}%  "
              f"empty-b0-but-b1-2={s['block0_empty_but_bought_in_blocks1_2_pct']}%  dev-b0={(s['dev_block0'] or {}).get('heavy_15_pct')}%")


if __name__ == '__main__':
    main()
