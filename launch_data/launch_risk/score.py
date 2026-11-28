"""Transparent risk score: each rule adds points and explains itself. 0 = no red flags, 100 = every red flag.
Thresholds are explicit so anyone can audit them; they are calibrated on recorded data (see evaluate.py), not guessed."""

RULES = [
    # (key, test, points, evidence template)
    ('bundle_pct', lambda v: v is not None and v >= 15, 20, 'Bundled launch: {v:.1f}% of supply bought by others in the first 2 blocks'),
    ('dev_sold_frac', lambda v: v is not None and v >= 0.5, 20, 'Dev already sold {p:.0f}% of their buy'),
    ('top10_pct', lambda v: v is not None and v >= 35, 15, 'Top 10 wallets hold {v:.1f}% of supply'),
    ('early_sellers_frac', lambda v: v is not None and v >= 0.5, 15, '{p:.0f}% of the first 10 buyers are already selling'),
    ('buyers_last_min', lambda v: v is not None and v <= 5, 10, 'Only {v} distinct buyers in the last minute'),
    ('sell_ratio_last_min', lambda v: v is not None and v >= 0.55, 10, '{p:.0f}% of last-minute volume was selling'),
    ('from_peak_pct', lambda v: v is not None and v <= -30, 10, 'Already {v:.0f}% below its peak'),
]


def score(f):
    if f is None: return {'score': None, 'level': 'no data', 'evidence': []}
    pts, ev = 0, []
    for key, test, p, tpl in RULES:
        v = f.get(key)
        if test(v):
            pts += p; ev.append(tpl.format(v=v, p=100 * v if isinstance(v, float) and v <= 1 else v))
    level = 'high' if pts >= 45 else ('medium' if pts >= 20 else 'low')
    return {'score': pts, 'level': level, 'evidence': ev}
