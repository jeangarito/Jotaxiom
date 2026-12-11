import os, sys, threading
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import narrative_alerts  # noqa: F401  (adds launch_data to the path)
from narrative_alerts.config import Config


def cfg(**kw):
    c = Config()
    c.check_mint_authorities = False
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def organic_trades(t0, n=120, start_price=3e-8, creator='DEV'):
    """Many different wallets buying with some sells, price drifting up: should pass every check."""
    out = [{'t': t0, 'slot': 100, 'wallet': creator, 'side': 'buy', 'sol': 0.5, 'tokens': 15_000_000, 'price': start_price}]
    p = start_price
    for i in range(1, n):
        side = 'sell' if i % 4 == 0 else 'buy'
        p *= 1.012 if side == 'buy' else 0.995
        sol = 0.1 + (i % 7) * 0.137
        out.append({'t': t0 + 2 * i, 'slot': 105 + i, 'wallet': f'W{i % 97 if side == "sell" else i}', 'side': side, 'sol': sol,
                    'tokens': sol / p, 'price': p})
    return out


class FakeStore:
    def __init__(self, created=None, trades=None, meta=None):
        self.lock = threading.Lock(); self.created = created or {}; self.trades = trades or {}; self.meta = meta or {}; self.migrated = {}

        class _C:
            def history(self, *a, **k): return {'creator_sold_90pct_in_20m': 0}
        self.creator_db = _C()

    def creators(self):
        out = {}
        for m, md in self.meta.items():
            out.setdefault(md.get('creator'), []).append((self.created.get(m, 0), m))
        return out
