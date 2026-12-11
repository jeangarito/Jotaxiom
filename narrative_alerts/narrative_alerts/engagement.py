"""Engagement score 0-100 for the token's X post, from views, likes, reposts, replies, quotes, how fast they came and who posted.
Log scales: going from 1k to 10k views counts as much as from 10k to 100k. Also flags engagement that looks bought."""
import math, time


def _log(x):
    return math.log10(max(0.0, float(x or 0)) + 1.0)


def _clamp(x, lo=0.0, hi=100.0):
    return max(lo, min(hi, x))


def engagement(x: dict | None, mentions: dict | None = None, now: float | None = None) -> dict:
    """Scores the token's post; if it links to another post (the original viral one), 85% of that post's score counts too."""
    own = _engagement(x, mentions, now)
    src = (x or {}).get('source_post')
    if src and own['score'] is not None:
        s = _engagement(src, None, now)
        if s['score'] is not None and 0.85 * s['score'] > own['score']:
            return {'score': round(0.85 * s['score'], 1), 'parts': {**s['parts'], 'own_post_score': own['score']},
                    'flags': own['flags'] + [f for f in s['flags'] if f != 'post_older_than_7_days'] + ['scored_from_linked_source_post']}
    return own


def _engagement(x: dict | None, mentions: dict | None = None, now: float | None = None) -> dict:
    """Returns {'score': float|None, 'parts': {...}, 'flags': [...]}; score None when there is nothing to measure."""
    now = now or time.time()
    flags, parts = [], {}
    if not x or x.get('kind') not in ('tweet', 'profile'):
        return {'score': None, 'parts': parts, 'flags': ['no_readable_x_post']}
    a = x.get('author') or {}
    followers = a.get('followers') or 0
    parts['author'] = _clamp(20 * (_log(followers) - 1.5))           # 1k followers ~30, 10k ~50, 100k ~70, 1M ~90
    if a.get('joined_ts') and now - a['joined_ts'] < 30 * 86400:
        flags.append('author_account_under_30_days')

    if x['kind'] == 'profile':
        score = min(60.0, 0.7 * parts['author'] + 0.3 * _clamp(15 * _log(x.get('tweets') or 0)))
        flags.append('profile_link_only')
    else:
        views = x.get('views') or 0
        likes, reposts, replies, quotes = (x.get(k) or 0 for k in ('likes', 'reposts', 'replies', 'quotes'))
        inter = likes + 2 * reposts + 1.5 * replies + 2 * quotes
        age_min = max(1.0, (now - x['created_ts']) / 60) if x.get('created_ts') else None
        parts['reach'] = _clamp(25 * (_log(views) - 2.2))                 # 1k ~20, 10k ~45, 100k ~70, 1M ~95
        parts['interactions'] = _clamp(22 * (_log(inter) - 0.5))          # 100 ~33, 1k ~55, 10k ~77
        parts['velocity'] = _clamp(30 * (_log(views / age_min) - 0.5)) if age_min else parts['reach'] * 0.5
        score = 0.30 * parts['reach'] + 0.30 * parts['interactions'] + 0.25 * parts['velocity'] + 0.15 * parts['author']
        rate = inter / views if views else None
        parts['engagement_rate_pct'] = round(100 * rate, 2) if rate is not None else None
        # Bought views / bot rings
        if views >= 5000 and rate is not None and rate < 0.002:
            flags.append('views_without_interaction'); score *= 0.6
        if reposts >= 50 and reposts > 1.5 * max(likes, 1):
            flags.append('more_reposts_than_likes'); score *= 0.7
        if replies >= 30 and replies > max(likes, 1):
            flags.append('replies_exceed_likes'); score *= 0.85    # often reply bots ("LFG 🚀")
        if age_min and age_min > 7 * 24 * 60:
            flags.append('post_older_than_7_days')
        if views == 0 and likes == 0:
            flags.append('no_engagement_yet')
    if mentions and mentions.get('posts'):
        parts['mentions'] = _clamp(12 * _log(mentions['posts']) + 8 * (_log(mentions.get('views', 0)) - 3), 0, 40)
        score += parts['mentions'] / 4                                     # up to +10
    return {'score': round(_clamp(score), 1), 'parts': {k: round(v, 1) if isinstance(v, float) else v for k, v in parts.items()}, 'flags': flags}
