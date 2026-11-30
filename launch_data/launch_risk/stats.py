"""Hourly block-0 statistics, measured live. Every token is 'finalized' 20 minutes after its creation (same window as our research):
block-0 buying by wallets other than the creator, its bucket, and whether the market cap reached 200 SOL within those 20 minutes.
Kept per UTC hour of creation for up to 60 days, saved to a small JSON file so a restart does not lose history."""
import json, os, time
from .features import block0_bucket, SUPPLY

WINDOW_S = 20 * 60; KEEP_DAYS = 60; BUCKETS = ('none', '0-5%', '5-15%', '15%+')


def _empty():
    return {'tokens': 0, 'sol_observed': 0, 'not_observed': 0, 'not_sol': 0, 'with_block0': 0, 'no_trades': 0, 'late_first_trade': 0,
            'buckets': {b: {'n': 0, 'reached_200': 0} for b in BUCKETS}}


class HourlyStats:
    def __init__(self, path=None):
        self.path = path; self.hours = {}; self._saved = 0.0
        if path and os.path.exists(path):
            try:
                with open(path) as f: self.hours = json.load(f).get('hours') or {}
            except Exception: self.hours = {}

    def add(self, created_t, trades, creator):
        """trades: list of trade dicts (t, slot, wallet, side, tokens, price, sol_curve), oldest first."""
        h = time.strftime('%Y-%m-%dT%H:00Z', time.gmtime(created_t)); a = self.hours.setdefault(h, _empty()); a['tokens'] += 1
        for k in ('no_trades', 'late_first_trade'): a.setdefault(k, 0)          # hours saved by v4
        L = [x for x in trades if x['t'] <= created_t + WINDOW_S]
        # v4.1: the creation was seen (we only get here from a CreateEvent). The creator's launch buy, if any, is in the same transaction,
        # so a first trade more than 5 s later means NOBODY bought in block 0 (bucket none), not 'unknown'. Only a missing slot is unknown.
        if not L: a['no_trades'] += 1; return None                                # no trade at all in 20 min: curve type unknown, not counted
        if L[0].get('slot') is None: a['not_observed'] += 1; return None
        if not all(x.get('sol_curve', True) for x in L): a['not_sol'] += 1; return None
        late = abs(L[0]['t'] - created_t) > 5.0
        if late: a['late_first_trade'] += 1
        s0 = L[0]['slot']
        pct = 0.0 if late else 100.0 * sum(x['tokens'] for x in L if x['side'] == 'buy' and x.get('slot') == s0 and x['wallet'] != creator) / SUPPLY
        b = block0_bucket(pct); reached = max(x['price'] for x in L) * SUPPLY >= 200.0
        a['sol_observed'] += 1; a['with_block0'] += pct > 0; a['buckets'][b]['n'] += 1; a['buckets'][b]['reached_200'] += reached
        return b, reached

    def prune_and_save(self, now, force=False):
        if not (force or now - self._saved >= 300): return
        cut = time.strftime('%Y-%m-%dT%H:00Z', time.gmtime(now - KEEP_DAYS * 86400))
        for h in [h for h in self.hours if h < cut]: del self.hours[h]
        self._saved = now
        if self.path:
            tmp = self.path + '.tmp'
            with open(tmp, 'w') as f: json.dump({'hours': self.hours}, f)
            os.replace(tmp, self.path)

    def report(self, hours=72, now=None):
        now = now or time.time(); cut = time.strftime('%Y-%m-%dT%H:00Z', time.gmtime(now - hours * 3600))
        rows, tot = [], _empty()
        for h in sorted((h for h in self.hours if h >= cut), reverse=True):
            a = self.hours[h]
            for k in ('tokens', 'sol_observed', 'not_observed', 'not_sol', 'with_block0', 'no_trades', 'late_first_trade'): tot[k] += a.get(k, 0)
            for b in BUCKETS: tot['buckets'][b]['n'] += a['buckets'][b]['n']; tot['buckets'][b]['reached_200'] += a['buckets'][b]['reached_200']
            rows.append(dict(_summary(a), hour_utc=h))
        return {'hours': rows, 'totals': _summary(tot), 'window_hours': hours,
                'how': 'tokens created in each UTC hour, finalized 20 min after creation. Only SOL-quoted curves whose creation was observed count '
                       'for block 0; since v4.1 (2026-11-30) a token whose first trade came more than 5 s after creation counts as no block-0 buying '
                       '(before, it was left out as not observed, which overstated the sniping share). reached_200 = market cap reached 200 SOL within the first 20 minutes. pump.fun block0 fee starts 2026-12-04.'}


def _summary(a):
    n = a['sol_observed']
    return {'tokens': a['tokens'], 'sol_observed': n, 'not_observed': a['not_observed'], 'not_sol': a['not_sol'],
            'no_trades': a.get('no_trades', 0), 'late_first_trade_counted_as_none': a.get('late_first_trade', 0),
            'with_block0_sniping_pct': round(100.0 * a['with_block0'] / n, 1) if n else None,
            'buckets': {b: {'n': v['n'], 'reached_200_pct': round(100.0 * v['reached_200'] / v['n'], 1) if v['n'] else None}
                        for b, v in a['buckets'].items()}}
