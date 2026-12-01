"""Creator history: one row per pump.fun token, written 20 minutes after its creation (same moment as Block 0 Watch), kept on disk in SQLite
so memory stays small. Migration is filled in whenever it happens. Used by /v1/token to describe the creator's track record."""
import sqlite3, time
from .features import block0_bucket, SUPPLY

KEEP_DAYS = 30; WINDOW_S = 20 * 60


class CreatorDB:
    def __init__(self, path=':memory:'):
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.execute('PRAGMA journal_mode=WAL'); self.db.execute('PRAGMA synchronous=NORMAL')
        self.db.execute('''CREATE TABLE IF NOT EXISTS tokens (mint TEXT PRIMARY KEY, creator TEXT, created_t REAL, symbol TEXT, sol_curve INTEGER,
                           traded INTEGER, block0_others_pct REAL, peak_mc_sol_20m REAL, creator_sold_frac_20m REAL, migrated_t REAL)''')
        self.db.execute('CREATE INDEX IF NOT EXISTS tokens_creator ON tokens(creator, created_t)')
        self._last_prune = 0.0

    def add(self, mint, creator, created_t, symbol, trades, migrated_t=None):
        if not creator: return
        L = [x for x in trades if x['t'] <= created_t + WINDOW_S]
        traded = bool(L); sol = all(x.get('sol_curve', True) for x in L) if L else None
        b0 = peak = sold = None
        if L:
            if abs(L[0]['t'] - created_t) <= 5.0 and L[0].get('slot') is not None:
                s0 = L[0]['slot']; b0 = 100.0 * sum(x['tokens'] for x in L if x['side'] == 'buy' and x.get('slot') == s0 and x['wallet'] != creator) / SUPPLY
            else: b0 = 0.0
            peak = max(x['price'] for x in L) * SUPPLY
            bought = sum(x['tokens'] for x in L if x['side'] == 'buy' and x['wallet'] == creator)
            sold = min(1.0, sum(x['tokens'] for x in L if x['side'] == 'sell' and x['wallet'] == creator) / bought) if bought > 0 else None
        self.db.execute('INSERT OR REPLACE INTO tokens VALUES (?,?,?,?,?,?,?,?,?,?)',
                        (mint, creator, created_t, symbol, None if sol is None else int(sol), int(traded), b0, peak, sold, migrated_t))
        if created_t - self._last_prune > 3600:
            self.db.execute('DELETE FROM tokens WHERE created_t < ?', (created_t - KEEP_DAYS * 86400,)); self._last_prune = created_t

    def migrated(self, mint, t):
        self.db.execute('UPDATE tokens SET migrated_t = ? WHERE mint = ? AND migrated_t IS NULL', (t, mint))

    def first_seen(self):
        r = self.db.execute('SELECT MIN(created_t) FROM tokens').fetchone()
        return r[0] if r else None

    def history(self, creator, now, exclude=None, last=5, as_of=None):
        """Track record of a creator: tokens created before `now` (this token's creation); migration status as of `as_of` (report time)."""
        as_of = as_of if as_of is not None else now
        rows = self.db.execute('''SELECT mint, created_t, symbol, sol_curve, traded, block0_others_pct, peak_mc_sol_20m, creator_sold_frac_20m, migrated_t
                                  FROM tokens WHERE creator = ? AND created_t < ? AND mint != ? ORDER BY created_t DESC''',
                               (creator, now, exclude or '')).fetchall()
        def cnt(f): return sum(1 for r in rows if f(r))
        sol_rows = [r for r in rows if r[3] == 1]
        out = {'previous_tokens': len(rows),
               'previous_tokens_24h': cnt(lambda r: r[1] >= now - 86400), 'previous_tokens_7d': cnt(lambda r: r[1] >= now - 7 * 86400),
               'migrated': cnt(lambda r: r[8] is not None and r[8] <= as_of),
               'reached_200_sol_in_20m': cnt(lambda r: r[3] == 1 and (r[6] or 0) >= 200.0),
               'never_traded': cnt(lambda r: not r[4]),
               'creator_sold_90pct_in_20m': cnt(lambda r: r[7] is not None and r[7] >= 0.9),
               'heavy_block0_15pct': cnt(lambda r: r[3] == 1 and (r[5] or 0) >= 15.0),
               'sol_curve_tokens': len(sol_rows),
               'last': [{'mint': r[0], 'symbol': r[2], 'created_utc': time.strftime('%Y-%m-%d %H:%M', time.gmtime(r[1])),
                         'migrated': r[8] is not None and r[8] <= as_of, 'peak_mc_20m': None if r[6] is None else round(r[6], 1),
                         'peak_unit': 'SOL' if r[3] == 1 else ('curve units' if r[3] == 0 else None),
                         'block0_bucket': block0_bucket(r[5]) if r[3] == 1 and r[5] is not None else None,
                         'creator_sold_pct_20m': None if r[7] is None else round(100 * r[7])} for r in rows[:last]]}
        fs = self.first_seen()
        out['recorded_since_utc'] = time.strftime('%Y-%m-%d %H:%M', time.gmtime(fs)) if fs else None
        out['how'] = ('tokens by the same creator wallet seen by this API since recorded_since_utc (kept 30 days); each measured over its first 20 min: '
                      'peak market cap, block-0 buying by others, share of the creator\'s buy sold. migrated = moved to PumpSwap at any time. '
                      'A creator with no previous tokens may still have launched before recording started.')
        return out
