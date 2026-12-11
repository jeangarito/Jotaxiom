"""The five narrative tiers, their colors and score cut points."""

TIERS = [
    # key,         label,                 color hex, emoji, min score
    ('very_high', 'Very high narrative', '#a855f7', '🟣', 80),
    ('high',      'High narrative',      '#3b82f6', '🔵', 65),
    ('regular',   'Regular narrative',   '#f8fafc', '⚪', 45),
    ('low',       'Low narrative',       '#facc15', '🟡', 25),
    ('very_bad',  'Very bad narrative',  '#ef4444', '🔴', 0),
]
ORDER = [t[0] for t in TIERS]           # best first
INFO = {k: {'key': k, 'label': lab, 'color': col, 'emoji': emo, 'min_score': mn} for k, lab, col, emo, mn in TIERS}


def tier_for(score: float) -> str:
    for k, _lab, _col, _emo, mn in TIERS:
        if score >= mn:
            return k
    return 'very_bad'


def at_least(tier: str, minimum: str) -> bool:
    """True if `tier` is as good as `minimum` or better."""
    return ORDER.index(tier) <= ORDER.index(minimum)
