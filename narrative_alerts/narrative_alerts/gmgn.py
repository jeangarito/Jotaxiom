"""GMGN token info (read-only, openapi.gmgn.ai): the coin's X account when its launch metadata has none. Devs often add the
X later (for example through a paid DexScreener profile update), and GMGN picks it up. Needs GMGN_API_KEY; only the read
key is used, never a trading key. A few other GMGN measures are kept with the evaluation, to measure later whether they help."""
import logging, re, time, uuid
import httpx
from .metadata import parse_x_link

log = logging.getLogger('gmgn')
_USER = re.compile(r'^@?([A-Za-z0-9_]{1,15})$')
STATS = ('top_bundler_trader_percentage', 'bot_degen_rate', 'fresh_wallet_rate', 'top_rat_trader_percentage',
         'creator_created_count', 'top_10_holder_rate')


def x_from(value: str | None) -> dict | None:
    """GMGN's twitter_username: usually a bare handle, sometimes a full link (post, community)."""
    v = (value or '').strip()
    if not v:
        return None
    m = _USER.match(v)
    if m:
        return parse_x_link(f'https://x.com/{m.group(1)}')
    if '/' in v:
        return parse_x_link(v if v.startswith('http') else 'https://x.com/' + v.lstrip('/'))
    return None


def _num(v):
    try:
        return round(float(v), 4)
    except (TypeError, ValueError):
        return None


def ipv4_client() -> httpx.AsyncClient:
    """GMGN's API answers only over IPv4; over IPv6 it returns 401. A server with both picks either one per connection, which
    gave intermittent 401s: this client binds to an IPv4 address, so it never connects over IPv6."""
    return httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(local_address='0.0.0.0', retries=1))


class GMGN:
    def __init__(self, client, key: str, url: str = 'https://openapi.gmgn.ai', ttl_s: float = 600, timeout_s: float = 8):
        self.c, self.key, self.url, self.ttl, self.timeout = client, key, url.rstrip('/'), ttl_s, timeout_s
        self.cache: dict[str, tuple[float, dict | None]] = {}
        self.last_error = None

    @property
    def enabled(self) -> bool:
        return bool(self.key)

    async def token(self, mint: str, now: float | None = None) -> dict | None:
        """{'x': link or None, 'stats': {...}} or None when GMGN could not be read. Cached for ttl_s, so a re-check later
        asks again (the X is often added after launch)."""
        now = now or time.time()
        hit = self.cache.get(mint)
        if hit and now - hit[0] < self.ttl:
            return hit[1]
        out = None
        try:
            r = await self._get(mint, now)
            if r.status_code == 401:          # an occasional 401 with a good key: ask once more before giving up
                r = await self._get(mint, now)
            if r.status_code != 200:
                self._error(f'HTTP {r.status_code}')
            else:
                j = r.json()
                d = j.get('data') if isinstance(j, dict) else None
                if j.get('code') not in (0, None) or not isinstance(d, dict):
                    self._error(f"code {j.get('code')} {str(j.get('message') or '')[:60]}")
                else:
                    st = d.get('stat') or {}
                    out = {'x': x_from((d.get('link') or {}).get('twitter_username')),
                           'stats': {k: _num(st.get(k)) for k in STATS if st.get(k) is not None}}
                    self.last_error = None
        except Exception as e:
            self._error(type(e).__name__)
        self.cache[mint] = (now, out)
        if len(self.cache) > 5000:
            for k in [k for k, (t, _v) in self.cache.items() if now - t > self.ttl]:
                self.cache.pop(k, None)
        return out

    async def _get(self, mint, now):
        return await self.c.get(f'{self.url}/v1/token/info', timeout=self.timeout,
                                params={'chain': 'sol', 'address': mint, 'timestamp': int(now), 'client_id': str(uuid.uuid4())},
                                headers={'X-APIKEY': self.key, 'User-Agent': 'narrative-alerts'})

    def _error(self, what):
        log.warning('GMGN token info failed: %s', what)     # every failure, so the daily count is the real one
        self.last_error = what
