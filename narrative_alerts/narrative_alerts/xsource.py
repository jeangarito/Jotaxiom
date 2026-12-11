"""Reads the token's X post or profile: text, author, image, views, likes, reposts, replies, quotes.

Default source: the public FxTwitter API (api.fxtwitter.com, no key). Optional: the official X API v2 with X_BEARER_TOKEN,
which also lets us search how many recent posts mention the token (mint address or $TICKER) and how much engagement they get."""
import asyncio, re, time
from datetime import datetime, timezone
import httpx


def _ts(v) -> float | None:
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str) and v:
        for fmt in ('%a %b %d %H:%M:%S %z %Y', '%Y-%m-%dT%H:%M:%S.%fZ', '%Y-%m-%dT%H:%M:%SZ'):
            try:
                d = datetime.strptime(v, fmt)
                return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
            except ValueError:
                pass
    return None


def _author(a: dict) -> dict:
    return {'name': a.get('name') or '', 'handle': a.get('screen_name') or a.get('username') or '',
            'followers': a.get('followers') if a.get('followers') is not None else (a.get('public_metrics') or {}).get('followers_count'),
            'verified': bool((a.get('verification') or {}).get('verified') or a.get('verified')),
            'joined_ts': _ts(a.get('joined') or a.get('created_at')), 'bio': (a.get('description') or '')[:300]}


def parse_fx_tweet(data: dict) -> dict | None:
    t = (data or {}).get('tweet')
    if not isinstance(t, dict):
        return None
    media = t.get('media') or {}
    photos = [p.get('url') for p in (media.get('photos') or []) if p.get('url')]
    videos = [v.get('thumbnail_url') for v in (media.get('videos') or []) if v.get('thumbnail_url')]
    q = t.get('quote') if isinstance(t.get('quote'), dict) else None
    return {
        'kind': 'tweet', 'id': str(t.get('id') or ''), 'url': t.get('url') or '',
        'text': (t.get('text') or '')[:1500], 'created_ts': _ts(t.get('created_timestamp') or t.get('created_at')),
        'author': _author(t.get('author') or {}),
        'views': t.get('views'), 'likes': t.get('likes') or 0, 'reposts': t.get('retweets') or 0,
        'replies': t.get('replies') or 0, 'quotes': t.get('quotes') or 0, 'bookmarks': t.get('bookmarks') or 0,
        'images': (photos + videos)[:2], 'has_video': bool(videos),
        'quoted': {'text': (q.get('text') or '')[:600], 'author': _author(q.get('author') or {})} if q else None,
        'source': 'fxtwitter',
    }


def parse_fx_user(data: dict) -> dict | None:
    u = (data or {}).get('user')
    if not isinstance(u, dict):
        return None
    a = _author(u)
    return {'kind': 'profile', 'author': a, 'text': a['bio'], 'tweets': u.get('tweets') or u.get('statuses'), 'likes_given': u.get('likes'),
            'images': [u['avatar_url']] if u.get('avatar_url') else [], 'source': 'fxtwitter'}


_STATUS = re.compile(r'(?:x|twitter)\.com/([A-Za-z0-9_]{1,20})/status/(\d{5,25})', re.I)


def linked_status(x: dict | None) -> dict | None:
    """The first other X post linked in the text (dev posts often point to the real viral post)."""
    if not x or not x.get('text'):
        return None
    own = str(x.get('id') or '')
    for m in _STATUS.finditer(x['text']):
        if m.group(2) != own:
            return {'kind': 'tweet', 'user': m.group(1), 'tweet_id': m.group(2), 'url': f'https://x.com/{m.group(1)}/status/{m.group(2)}'}
    return None


class XSource:
    def __init__(self, client: httpx.AsyncClient, fx_base: str, bearer: str = ''):
        self.c, self.fx, self.bearer = client, fx_base.rstrip('/'), bearer
        self._cache: dict[str, tuple[float, dict | None]] = {}

    async def _get(self, url, headers=None):
        hit = self._cache.get(url)
        if hit and time.time() - hit[0] < (120 if hit[1] is not None else 30):     # failures are retried sooner
            return hit[1]
        data = None
        for attempt in range(2):        # FxTwitter sometimes answers 404/5xx for accounts that exist: one retry
            try:
                r = await self.c.get(url, headers=headers or {'User-Agent': 'narrative-alerts/1.0'}, timeout=8.0)
                if r.status_code == 200:
                    data = r.json(); break
                if r.status_code not in (404, 429) and r.status_code < 500:
                    break
            except (httpx.HTTPError, ValueError):
                pass
            if attempt == 0:
                await asyncio.sleep(2.0)
        self._cache[url] = (time.time(), data)
        if len(self._cache) > 2000:
            for k in list(self._cache)[:500]:
                self._cache.pop(k, None)
        return data

    async def read(self, link: dict) -> dict | None:
        if not link:
            return None
        if link['kind'] == 'tweet':
            x = parse_fx_tweet(await self._get(f"{self.fx}/{link['user']}/status/{link['tweet_id']}"))
            src = linked_status(x)
            if x and src:
                x['source_post'] = parse_fx_tweet(await self._get(f"{self.fx}/{src['user']}/status/{src['tweet_id']}"))
                if x['source_post'] and not x['images']:
                    x['images'] = x['source_post'].get('images') or []
            return x
        if link['kind'] == 'profile':
            return parse_fx_user(await self._get(f"{self.fx}/2/profile/{link['user']}")
                                 or await self._get(f"{self.fx}/{link['user']}"))
        return {'kind': 'community', 'url': link.get('url'), 'text': '', 'images': [], 'source': 'none',
                'note': 'X communities cannot be read without logging in'}

    async def mentions(self, mint: str, symbol: str) -> dict | None:
        """Official X API only: recent posts mentioning the mint or $SYMBOL (last ~7 days, up to 100)."""
        if not self.bearer:
            return None
        q = f'"{mint}"' + (f' OR ${symbol}' if symbol and symbol.isalnum() and len(symbol) <= 10 else '')
        url = ('https://api.x.com/2/tweets/search/recent?max_results=100&tweet.fields=public_metrics,created_at&query='
               + httpx.QueryParams({'q': q + ' -is:retweet'})['q'])
        data = await self._get(url, headers={'Authorization': f'Bearer {self.bearer}'})
        if not data or 'data' not in data:
            return {'posts': 0, 'views': 0, 'likes': 0, 'reposts': 0} if data is not None else None
        pm = [d.get('public_metrics') or {} for d in data['data']]
        return {'posts': len(pm), 'views': sum(p.get('impression_count', 0) for p in pm),
                'likes': sum(p.get('like_count', 0) for p in pm), 'reposts': sum(p.get('retweet_count', 0) for p in pm)}
