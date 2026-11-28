"""Loads recorded pump.fun activity in the 'operaciones' CSV format (one row per event):
tipo,t_recv,t_bloque,slot,mint,lado,sol,tokens,wallet,vsol,vtok,rsol,rtok   (tipo T = trade, C = creation, M = migration, G = recorder gap)
lado 1 = buy, 0 = sell; sol in SOL; tokens in whole tokens; vsol/vtok = virtual curve reserves after the trade."""
import csv, gzip
from collections import defaultdict


def _open(path):
    return gzip.open(path, 'rt', encoding='utf-8', newline='') if path.endswith('.gz') else open(path, encoding='utf-8', newline='')


class Dataset:
    def __init__(self):
        self.trades = defaultdict(list); self.created = {}; self.migrated = {}; self.gaps = []

    @classmethod
    def load(cls, path, mints=None):
        ds = cls()
        with _open(path) as f:
            for r in csv.DictReader(f):
                m = r.get('mint') or ''; tipo = r.get('tipo')
                if tipo == 'G':
                    try: ds.gaps.append(float(r['t_recv']))
                    except (TypeError, ValueError): pass
                    continue
                if mints is not None and m not in mints: continue
                try: t = float(r['t_recv'])
                except (TypeError, ValueError): continue
                if tipo == 'C': ds.created.setdefault(m, t)
                elif tipo == 'M': ds.migrated.setdefault(m, t)
                elif tipo == 'T':
                    try:
                        vsol, vtok = float(r['vsol']), float(r['vtok'])
                        if vtok <= 0 or vsol <= 0: continue   # reservas en 0: curva rara, sin precio
                        ds.trades[m].append({'t': t, 'slot': int(float(r['slot'])) if r.get('slot') else None, 'wallet': r['wallet'],
                                             'side': 'buy' if r['lado'] == '1' else 'sell', 'sol': float(r['sol']), 'tokens': float(r['tokens']),
                                             'price': vsol / vtok, 'sol_curve': abs(vsol - float(r.get('rsol') or 0) - 30.0) < 1.0})
                    except (KeyError, TypeError, ValueError): continue
        for L in ds.trades.values(): L.sort(key=lambda x: (x['t'], x['slot'] or 0))
        # SOL-quoted pump.fun curve: virtual SOL - real SOL = 30 on every trade. Otherwise the curve is quoted in another token (USDC, PUMP...)
        # or is a 'mayhem' curve: its prices are NOT in SOL (same rule as the recorder's analysis).
        return ds

    def creators(self):
        """creator (wallet of the first buy, i.e. the creation buy) -> sorted list of (t, mint)."""
        out = defaultdict(list)
        for m, L in self.trades.items():
            if L and L[0]['side'] == 'buy': out[L[0]['wallet']].append((L[0]['t'], m))
        for v in out.values(): v.sort()
        return out
