"""Make a small, reproducible sample of the recorder backup so anyone can run Launch Survival end to end (built 2026-12-02).

Picks N tokens at random (fixed seed) among ALL tokens that migrated on one UTC day, and keeps only what `survival scan` reads
for them: the creation (C), the trades of the first 20 minutes (T), the migration (M) and the pool (W). Files keep their hourly
names and line format, so `python -m launch_risk.survival all --backup <sample dir>` works on them unchanged.
Only public on-chain facts of the pump.fun program are kept (mints, wallets, amounts, slots, signatures). No CoinGecko data.

    python -m launch_risk.sample --backup ~/respaldo-grabador --day 2026-11-20 --n 100 --out sample_data
"""
import argparse, glob, gzip, json, os, random
from datetime import datetime, timedelta
from .stats import WINDOW_S
from .survival import _file_time, _lines, _mint_of


def day_files(backup, day):
    return sorted(glob.glob(os.path.join(backup, day + '_*.jsonl.gz')), key=_file_time)


def make_sample(backup, day, n, seed, out, log=print):
    migrated = set()
    for f in day_files(backup, day):
        for line in _lines(f):
            if line.startswith('["M"'): migrated.add(_mint_of(line))
    migrated.discard(None)
    pick = set(random.Random(seed).sample(sorted(migrated), min(n, len(migrated))))
    log(f'{len(migrated)} tokens migrated on {day}; sample: {len(pick)} (seed {seed})')
    prev = (datetime.strptime(day, '%Y-%m-%d') - timedelta(days=1)).strftime('%Y-%m-%d')
    os.makedirs(out, exist_ok=True)
    created, kept = {}, 0
    for f in day_files(backup, prev) + day_files(backup, day):    # tokens are created up to a day before they migrate
        rows = []
        for line in _lines(f):
            if not line.startswith(('["C"', '["T"', '["M"', '["W"')): continue
            if line.startswith('["W"'):
                ev = json.loads(line)
                if len(ev) > 3 and ev[2] in pick: rows.append(line)
                continue
            m = _mint_of(line)
            if m not in pick: continue
            if line.startswith('["C"'): created.setdefault(m, json.loads(line)[1]); rows.append(line)
            elif line.startswith('["M"'): rows.append(line)
            elif m in created and json.loads(line)[1] <= created[m] + WINDOW_S: rows.append(line)   # first 20 minutes only
        if rows:
            with gzip.open(os.path.join(out, os.path.basename(f)), 'wt') as g: g.writelines(rows)
            kept += len(rows)
    log(f'kept {kept} lines in {out}')
    return pick


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--backup', default=os.path.expanduser('~/respaldo-grabador'))
    ap.add_argument('--day', required=True, help='UTC day of migration, YYYY-MM-DD')
    ap.add_argument('--n', type=int, default=100)
    ap.add_argument('--seed', type=int, default=1)
    ap.add_argument('--out', default='sample_data')
    a = ap.parse_args(argv)
    make_sample(a.backup, a.day, a.n, a.seed, a.out)


if __name__ == '__main__':
    main()
