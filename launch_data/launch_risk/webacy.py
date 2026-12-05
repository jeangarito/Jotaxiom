"""Webacy risk data for Solana tokens (https://docs.webacy.com). Standard library only.

Used by the paid /v1/token endpoint to add a `webacy` block next to our own on-chain facts:
  GET https://api.webacy.com/trading-lite/{mint}?chain=sol   sniper / bundler share at launch, top-10 holders,
                                                             dev holding, mint/freeze authority, taxes and fees.
Auth: header `x-api-key` (env WEBACY_API_KEY). The key is never printed, logged or returned.
Without a key the block is simply left out, so the API works exactly as before.

Economical with calls: one cached result per token (TTL), paced requests (Demo plan: 1 rps, 500/month),
a short overall deadline so a slow upstream never delays the paid response, retries only on 429/5xx.
Env: WEBACY_API_KEY, WEBACY_PER_SECOND (default 1), WEBACY_TTL_S (default 900), WEBACY_TIMEOUT_S (default 4),
     WEBACY_BASE_URL (default https://api.webacy.com)."""
import json, os, threading, time, urllib.error, urllib.parse, urllib.request

BASE_URL = 'https://api.webacy.com'
ATTRIBUTION = 'Risk data by Webacy (https://webacy.com)'


class WebacyError(Exception):
    def __init__(self, reason, status=None):
        super().__init__(reason); self.reason, self.status = reason, status


class WebacyClient:
    def __init__(self, api_key, base_url=BASE_URL, per_second=1.0, ttl_s=900.0, timeout_s=4.0, opener=None, clock=time.monotonic, sleep=time.sleep):
        if not api_key: raise ValueError('api_key is required')
        self._key, self.base_url = api_key, base_url.rstrip('/')
        self.min_gap = 1.0 / per_second if per_second > 0 else 0.0
        self.ttl_s, self.timeout_s = ttl_s, timeout_s
        self._open = opener or urllib.request.urlopen
        self._clock, self._sleep = clock, sleep
        self._lock, self._next_slot = threading.Lock(), 0.0
        self._cache = {}                  # url -> (expires_at, data)
        self.calls = 0                    # requests actually sent (for /health and tests)

    def __repr__(self): return f'WebacyClient(base_url={self.base_url!r})'   # never show the key

    def _pace(self):
        with self._lock:
            now = self._clock(); wait = self._next_slot - now
            self._next_slot = max(now, self._next_slot) + self.min_gap
        if wait > 0: self._sleep(wait)

    def get(self, path, params, deadline_s=None):
        url = f'{self.base_url}{path}?{urllib.parse.urlencode(params)}'
        hit = self._cache.get(url)
        if hit and hit[0] > self._clock(): return hit[1]
        end = self._clock() + (deadline_s if deadline_s is not None else 2 * self.timeout_s + 1)
        for attempt in range(3):
            self._pace()
            left = end - self._clock()
            if left <= 0: raise WebacyError('deadline exceeded')
            req = urllib.request.Request(url, headers={'x-api-key': self._key, 'accept': 'application/json'})
            self.calls += 1
            try:
                with self._open(req, timeout=min(self.timeout_s, left)) as r:
                    data = json.loads(r.read())
                self._cache[url] = (self._clock() + self.ttl_s, data)
                if len(self._cache) > 5000: self._evict()
                return data
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 502, 503, 504) and attempt < 2:
                    if e.code == 429 and _quota_exhausted(e): raise WebacyError('monthly quota used up', 429)
                    self._sleep(min(0.5 * 2 ** attempt, max(0.0, end - self._clock()))); continue
                raise WebacyError({400: 'bad request', 401: 'invalid API key', 403: 'endpoint not in plan or key rejected',
                                   404: 'token not found', 422: 'token not analyzable yet', 429: 'rate limited'}.get(e.code, f'HTTP {e.code}'), e.code)
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                if attempt < 2 and end - self._clock() > 0.2: continue
                raise WebacyError('network error: ' + type(e).__name__)
            except ValueError:
                raise WebacyError('invalid JSON from Webacy')
        raise WebacyError('gave up after retries')

    def _evict(self):
        now = self._clock()
        for k in [k for k, (exp, _) in self._cache.items() if exp <= now]: del self._cache[k]

    def trading_lite(self, mint, deadline_s=None):
        return self.get('/trading-lite/' + urllib.parse.quote(mint, safe=''), {'chain': 'sol'}, deadline_s)


def _quota_exhausted(e):
    """429 with details.limitType == 'quota' (monthly requests) or no limitType (monthly CU allowance): retrying soon cannot help."""
    try: d = json.loads(e.read() or b'{}').get('details') or {}
    except (ValueError, OSError, AttributeError): return False
    return bool(d) and d.get('limitType') != 'rate'


def _num(x, nd=2):
    return round(float(x), nd) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def summarize_trading_lite(d):
    """Compact, stable view of a /trading-lite response (percentages are 0-100, as Webacy returns them).
    Fields Webacy leaves out (for example while a token is still on the pump.fun bonding curve) come back as null."""
    if isinstance(d, list): d = d[0] if d else {}
    taxes = d.get('buy_sell_taxes') or {}
    return {
        'snipers': {'launch_supply_pct': _num(d.get('SniperPercentageOnLaunch')), 'holding_pct': _num(d.get('SniperPercentageHolding')),
                    'wallets': len(d['SniperAddresses']) if isinstance(d.get('SniperAddresses'), list) else None,
                    'confidence': _num(d.get('SniperConfidence'), 0)},
        'bundlers': {'launch_supply_pct': _num(d.get('BundlerPercentageOnLaunch')), 'holding_pct': _num(d.get('BundlerPercentageHolding')),
                     'wallets': len(d['BundlerAddresses']) if isinstance(d.get('BundlerAddresses'), list) else None},
        'holders': {'total': d.get('TotalHolders'), 'top10_pct': _num(d.get('Top10Holders'))},
        'dev': {'holding_pct': _num(d.get('DevHoldingPercentage')), 'tokens_launched_24h': d.get('DevLaunched24Hours')},
        'authority': {'mintable': d.get('mintable'), 'freezable': d.get('freezable')},
        'taxes': {'buy_pct': _num(taxes.get('buy_tax_percentage')), 'sell_pct': _num(taxes.get('sell_tax_percentage')),
                  'transfer_pct': _num(taxes.get('transfer_tax_percentage'))},
        'total_fee_pct': _num(d.get('total_effective_fee_percentage')),
        'analyzed_at': d.get('analysisTimestamp'),
    }


def token_block(client, mint, deadline_s=None):
    """The `webacy` block for /v1/token. Never raises: an upstream problem becomes status 'unavailable' with a short reason."""
    try:
        return {'status': 'ok', **summarize_trading_lite(client.trading_lite(mint, deadline_s)), 'attribution': ATTRIBUTION}
    except WebacyError as e:
        return {'status': 'unavailable', 'reason': e.reason, 'attribution': ATTRIBUTION}
    except Exception as e:   # unexpected response shape: keep the paid response working
        return {'status': 'unavailable', 'reason': 'unexpected response: ' + type(e).__name__, 'attribution': ATTRIBUTION}


def from_env(env=os.environ):
    """A client if WEBACY_API_KEY is set, else None (integration off)."""
    key = (env.get('WEBACY_API_KEY') or '').strip()
    if not key: return None
    return WebacyClient(key, base_url=env.get('WEBACY_BASE_URL') or BASE_URL, per_second=float(env.get('WEBACY_PER_SECOND') or 1),
                        ttl_s=float(env.get('WEBACY_TTL_S') or 900), timeout_s=float(env.get('WEBACY_TIMEOUT_S') or 4))
