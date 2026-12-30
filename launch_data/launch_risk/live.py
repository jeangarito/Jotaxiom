"""Live store: listens to pump.fun on a Solana websocket (logsSubscribe) and keeps the last hours of every token in memory, with the
same interface as Dataset, so report() works live. Memory-bounded; duplicate transactions ignored; disconnections recorded as gaps."""
import asyncio, base64, collections, json, threading, time
from .events import PUMP_PROGRAM, WSOL, events_from_logs, launchlab_events_from_logs, ll_parse_pool, STONK_PLATFORM
from .stats import HourlyStats, WINDOW_S
from .creators import CreatorDB

KEEP_S = 3 * 3600; MAX_TOKENS = 60_000; MAX_EXPIRED = 100_000
ORPHAN_KEEP_S = 1200


class LiveStore:
    def __init__(self, keep_s=KEEP_S, max_tokens=MAX_TOKENS, stats_path=None, creators_path=':memory:'):
        self.stats = HourlyStats(stats_path); self.creator_db = CreatorDB(creators_path); self._pending = collections.deque()   # (created_t, mint) waiting for the 20-min mark
        self.trades = collections.OrderedDict(); self.created = {}; self.migrated = {}; self.gaps = []; self.meta = {}
        self._creators = collections.defaultdict(list); self._seen = collections.OrderedDict()
        self.orphan_creator = {}   # creator from trade events, for tokens whose CreateEvent was missed (disconnection, restart)
        self.orphan_mayhem = set()
        self.orphan_launchpad = {}   # mint -> 'stonk' for orphan coins of another launchpad
        # coins past their window (seen live and older than keep_s, or orphans too old to adopt): their later trades are ignored,
        # otherwise an old coin still trading on the curve came back as an orphan whose trade list grew without end (Dec 2026)
        self.expired = collections.OrderedDict()
        # coins paired with a token other than SOL (USDC, a tokenized stock, another coin): their trades come in that token.
        # quotes[mint] = {'symbol', 'decimals', 'sol': SOL per whole quote token}, filled by whoever knows prices (set_quote);
        # until then their trades are kept unpriced (sol 0, sol_curve False) and priced when the quote's price arrives.
        self.quotes = {}; self.quote_seen = {}      # quote mint -> last time a trade or launch used it
        self.keep_s, self.max_tokens = keep_s, max_tokens; self.lock = threading.Lock(); self.last_msg = None

    def on_notification(self, msg, t_recv=None):
        t = t_recv if t_recv is not None else time.time()
        p = (msg.get('params') or {}).get('result') or {}; val = p.get('value') or {}; slot = (p.get('context') or {}).get('slot')
        sig = val.get('signature') or ''
        if val.get('err') is not None: return 0
        with self.lock:
            if sig:
                if sig in self._seen: return 0
                self._seen[sig] = None
                if len(self._seen) > 50_000: self._seen.popitem(last=False)
            self.last_msg = t; n = 0
            for kind, e in events_from_logs(val.get('logs')):
                m = e['mint']
                if kind == 'C':
                    self.created.setdefault(m, t); self.meta[m] = {k: e[k] for k in ('name', 'symbol', 'uri', 'creator')}
                    if e.get('mayhem'): self.meta[m]['mayhem'] = True
                    if e.get('quote_mint'): self.meta[m]['quote'] = e['quote_mint']; self.quote_seen[e['quote_mint']] = t
                    self._creators[e['creator']].append((t, m)); self.trades.setdefault(m, [])
                    if m not in self.created or self.created[m] == t: self._pending.append((t, m))
                elif kind == 'M':
                    if m not in self.expired: self.migrated.setdefault(m, t)
                    self.creator_db.migrated(m, t)
                elif kind == 'T' and m in self.expired:
                    self.expired.move_to_end(m)      # still trading: keep it marked, ignore the trade
                    if e.get('quote_mint'): self.quote_seen[e['quote_mint']] = t
                elif kind == 'T' and e['vtok'] > 0 and e.get('quote_mint') and e.get('vquote_raw'):
                    q = e['quote_mint']; self.quote_seen[q] = t
                    L = self.trades.setdefault(m, [])
                    if m not in self.created and e.get('creator'): self.orphan_creator[m] = e['creator']
                    if e.get('mayhem') and m not in self.created: self.orphan_mayhem.add(m)
                    if m in self.meta: self.meta[m].setdefault('quote', q)
                    x = {'t': t, 'slot': slot, 'wallet': e['wallet'], 'side': e['side'], 'sol': 0.0, 'tokens': e['tokens'], 'price': 0.0,
                         'sol_curve': False, 'q': q, 'q_raw': e['quote_raw'], 'vq_raw': e['vquote_raw'], 'vtok': e['vtok'], 'rtok': e['rtok']}
                    self._price(x, self.quotes.get(q)); L.append(x)
                elif kind == 'T' and e['vtok'] > 0 and e['vsol'] > 0:
                    L = self.trades.setdefault(m, [])
                    if m not in self.created and e.get('creator'): self.orphan_creator[m] = e['creator']
                    if e.get('mayhem') and m in self.meta and not self.meta[m].get('mayhem'): self.meta[m]['mayhem'] = True
                    if e.get('mayhem') and m not in self.created: self.orphan_mayhem.add(m)
                    # standard curves start with 30 virtual SOL; mayhem-mode curves (pump.fun's agent trades them) start higher
                    x = {'t': t, 'slot': slot, 'wallet': e['wallet'], 'side': e['side'], 'sol': e['sol'], 'tokens': e['tokens'],
                         'price': e['vsol'] / e['vtok'], 'sol_curve': abs(e['vsol'] - e['rsol'] - 30.0) < 1.0 or bool(e.get('mayhem'))}
                    if e.get('mayhem'): x['rtok'] = e['rtok']; x['mayhem'] = True
                    L.append(x)
                n += 1
            self._prune(t)
            return n

    @staticmethod
    def _price(x, info):
        """A quote-paired trade in SOL terms, at the quote's price when it happened (or when its price first became known)."""
        if not info or not info.get('sol') or info.get('decimals') is None:
            return
        u = 10 ** info['decimals']
        x['sol'] = x['q_raw'] / u * info['sol']; x['price'] = x['vq_raw'] / u / x['vtok'] * info['sol']; x['sol_curve'] = True

    def set_quote(self, q, symbol, decimals, sol_per_token, name=None):
        """Price of a quote token in SOL. New trades use it; trades that were waiting for it are priced now."""
        with self.lock:
            first = q not in self.quotes or not self.quotes[q].get('sol')
            self.quotes[q] = {'symbol': symbol, 'name': name, 'decimals': decimals, 'sol': sol_per_token}
            if first and sol_per_token:
                for L in self.trades.values():
                    if L and L[-1].get('q') == q:
                        for x in L:
                            if x.get('q') == q and not x['sol_curve']: self._price(x, self.quotes[q])

    def quote_of(self, mint):
        """(quote mint, its info or {}) for a coin not paired with SOL, else (None, None)."""
        q = (self.meta.get(mint) or {}).get('quote')
        if not q:
            L = self.trades.get(mint) or []
            q = L[-1].get('q') if L else None
        return (q, self.quotes.get(q) or {}) if q else (None, None)

    # ---------- other launchpads (Raydium LaunchLab: Stonk.fun) ----------
    def add_launchlab(self, kind, e, pool, t, slot=None, wallet=None, launchpad='stonk'):
        """One LaunchLab event, with its pool account already read (mint, quote, decimals). Prices are kept on the same scale as
        pump.fun's (market cap in SOL / 1B), so everything downstream works unchanged."""
        m = pool['mint']; q = pool['quote_mint']; bdec = 10 ** pool['base_decimals']
        supply = (pool.get('supply') or 10 ** 9 * bdec) / bdec
        with self.lock:
            self.last_msg = t
            if kind == 'C':
                if m in self.created: return 0
                self.created[m] = t; self.trades.setdefault(m, [])
                self.meta[m] = {'name': e['name'], 'symbol': e['symbol'], 'uri': e['uri'], 'creator': e['creator'], 'launchpad': launchpad,
                                'pool': e['pool']}
                if q != WSOL: self.meta[m]['quote'] = q; self.quote_seen[q] = t
                self.orphan_creator.pop(m, None); self.orphan_launchpad.pop(m, None)
                self._creators[e['creator']].append((t, m)); self._pending.append((t, m))
                self._prune(t); return 1
            if m in self.expired:
                self.expired.move_to_end(m); return 0
            if e.get('status'): self.migrated.setdefault(m, t)
            buy = e['side'] == 'buy'
            qamt = e['amount_in'] if buy else e['amount_out']; tok = (e['amount_out'] if buy else e['amount_in']) / bdec
            vq = e['virtual_quote'] + e['real_quote_after']
            vtok = (e['virtual_base'] - e['real_base_after']) / bdec * 1e9 / supply     # scaled to a 1B supply
            if vtok <= 0: return 0
            L = self.trades.setdefault(m, [])
            if m not in self.created:
                self.orphan_creator[m] = pool.get('creator'); self.orphan_launchpad[m] = launchpad
            x = {'t': t, 'slot': slot, 'wallet': wallet or '?', 'side': e['side'], 'tokens': tok, 'rtok': (e['total_base_sell'] - e['real_base_after']) / bdec}
            if q == WSOL:
                x.update(sol=qamt / 1e9, price=vq / 1e9 / vtok, sol_curve=True)
            else:
                self.quote_seen[q] = t
                if m in self.meta: self.meta[m].setdefault('quote', q)
                x.update(sol=0.0, price=0.0, sol_curve=False, q=q, q_raw=qamt, vq_raw=vq, vtok=vtok)
                self._price(x, self.quotes.get(q))
            L.append(x)
            if slot is not None and len(L) > 1 and (L[-2].get('slot') or 0) > slot:      # lookups finish out of order
                L.sort(key=lambda y: (y.get('slot') or 0, y['t']))
            self._prune(t)
            return 1

    def _finalize(self, now):
        while self._pending and self._pending[0][0] <= now - WINDOW_S:
            tc, m = self._pending.popleft()
            if m in self.created:
                meta = self.meta.get(m) or {}; L = self.trades.get(m) or []
                self.stats.add(tc, L, meta.get('creator'))
                try: self.creator_db.add(m, meta.get('creator'), tc, meta.get('symbol'), L, self.migrated.get(m))
                except Exception: pass   # the history must never break the live feed
        self.stats.prune_and_save(now)

    def _prune(self, now):
        # at most once a second: scanning every token held on each of ~500 messages a second saturated the CPU once the 3 h
        # window filled (Dec 2026), the feed fell behind and launches were missed
        if 0 <= now - getattr(self, '_prune_t', -1e18) < 1.0:
            return
        self._prune_t = now
        self._finalize(now)
        cut = now - self.keep_s
        while self.trades and len(self.trades) > self.max_tokens: self._drop(next(iter(self.trades)))
        old = [m for m, t in list(self.created.items()) if t < cut]
        for m in old: self.expire(m)
        if now - getattr(self, '_orphan_prune_t', 0) > 60:     # tokens whose CreateEvent we never saw: drop when quiet
            self._orphan_prune_t = now
            # orphans keep only ORPHAN_KEEP_S of trades: most are established coins launched before our window, and keeping 3 h of
            # their trades made memory grow ~150 MiB/h (Dec 30: 766,000 trades, 11,000 of the 18,000 coins held were orphans). A
            # missed launch is adopted within a minute or two of getting busy, and its early trades come back from the chain.
            ocut = now - min(self.keep_s, ORPHAN_KEEP_S)
            for m in [m for m, L in list(self.trades.items()) if m not in self.created and (not L or L[-1]['t'] < ocut)]: self._drop(m)
            for m, L in list(self.trades.items()):
                if m not in self.created and L and L[0]['t'] < ocut:
                    self.trades[m] = [x for x in L if x['t'] >= ocut]
            for m in [m for m, t in list(self.migrated.items()) if t < cut and m not in self.created and m not in self.trades]:
                self.migrated.pop(m, None)       # migrations of coins we hold nothing else about
        self.gaps = [g for g in self.gaps if g >= cut]
        for q in [q for q, t in self.quote_seen.items() if t < cut]: self.quote_seen.pop(q, None)

    def expire(self, m):
        """Forget a coin past its window and ignore its later trades (no lock: callers hold it, or use expire_locked)."""
        self._drop(m); self.expired[m] = None; self.expired.move_to_end(m)
        while len(self.expired) > MAX_EXPIRED: self.expired.popitem(last=False)

    def expire_locked(self, m):
        with self.lock: self.expire(m)

    def _drop(self, m):
        self.trades.pop(m, None); self.created.pop(m, None); self.migrated.pop(m, None); self.meta.pop(m, None); self.orphan_creator.pop(m, None); self.orphan_mayhem.discard(m); self.orphan_launchpad.pop(m, None)

    def creators(self):
        """Real creator from the CreateEvent (not the first buyer). Includes tokens already pruned (last 24 h kept as (t, mint))."""
        with self.lock:
            cut = time.time() - 86400
            for k in list(self._creators):
                keep = [x for x in self._creators[k] if x[0] >= cut]
                if keep: self._creators[k] = keep
                else: del self._creators[k]
            return {k: list(v) for k, v in self._creators.items()}

    def recent(self, minutes=10, limit=50):
        """Tokens created in the last `minutes` (newest first): mint, name, symbol, age, trades recorded."""
        now = time.time()
        with self.lock:
            rows = [(t, m) for m, t in self.created.items() if now - t <= minutes * 60]
            rows.sort(reverse=True)
            return [{'mint': m, 'name': (self.meta.get(m) or {}).get('name'), 'symbol': (self.meta.get(m) or {}).get('symbol'),
                     'age_seconds': round(now - t, 1), 'trades': len(self.trades.get(m) or []),
                     'sol_curve': all(x.get('sol_curve', True) for x in (self.trades.get(m) or []))} for t, m in rows[:limit]]

    def creator_of(self, mint):
        return (self.meta.get(mint) or {}).get('creator')


def connect_kwargs(via=None):
    """websockets.connect options. via 'host:port' opens the TCP connection there (an SSH tunnel to the real server) while TLS
    and the Host header still use the URL's host name, so the certificate is checked against the real server."""
    kw = {'max_size': None, 'ping_interval': 20, 'ping_timeout': 30, 'open_timeout': 20}
    if via:
        host, _, port = via.rpartition(':')
        kw.update(host=host or '127.0.0.1', port=int(port), proxy=None)
    return kw


# pump.fun's mint authority: it signs every create (v1 and v2) and no trade. A subscription to it gets only the launches, a few a
# second. The public server drops about half of each connection's notifications whatever the traffic, so a few of these cheap
# connections catch the launches the full feed misses (Dec 30 test: 2 full connections 52% of launches, 4 launch-only 90%).
PUMP_MINT_AUTHORITY = 'TSLvdd1pWpHVjahSpsvCXUbgwsL3JAcvokwaKt1eokM'


async def listen(store, url, log=print, silence_s=20.0, via=None, tag='', account=PUMP_PROGRAM, gaps=True):
    """Keeps a logsSubscribe connection to the pump.fun program; reconnects with backoff (1, 2, 4 ... 15 s); records each outage as a gap.
    silence_s: no message for this long -> the connection is considered mute and is replaced. Never prints the URL query (API keys).
    via: 'host:port' of a tunnel to the server (see connect_kwargs). account: what to subscribe to (PUMP_MINT_AUTHORITY: launches
    only). gaps=False: an outage of this connection is not recorded as a feed gap (the launch-only ones)."""
    import websockets
    name = url.split('?')[0] + (' via tunnel' if via else '') + (f' {tag}' if tag else ''); backoff = 1.0
    while True:
        down_since = time.time()
        try:
            async with websockets.connect(url, **connect_kwargs(via)) as ws:
                await ws.send(json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'logsSubscribe', 'params': [{'mentions': [account]}, {'commitment': 'confirmed'}]}))
                log(f'connected to {name}'); first = True
                while True:
                    raw = await asyncio.wait_for(ws.recv(), silence_s * 2 if first else silence_s)
                    try: msg = json.loads(raw)
                    except Exception: continue
                    if msg.get('method') == 'logsNotification':
                        if first: first = False; backoff = 1.0
                        store.on_notification(msg)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log(f'connection to {name} lost: {type(e).__name__}; retry in {backoff:g} s')
        if gaps:
            with store.lock: store.gaps.append(time.time())
        await asyncio.sleep(backoff); backoff = min(backoff * 2, 15.0)


async def _rpc(client, url, method, params, tries=3):
    for i in range(tries):
        try:
            r = await client.post(url, json={'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}, timeout=15)
            if r.status_code == 200:
                res = r.json().get('result')
                if res is not None: return res
        except Exception:
            pass
        await asyncio.sleep(1.0 + i * 1.5)
    return None


async def listen_launchlab(store, ws_url, rpc_url, platform=STONK_PLATFORM, launchpad='stonk', log=print, silence_s=300.0, workers=3, via=None):
    """Follows one launchpad built on Raydium LaunchLab (logsSubscribe on its platform_config account, which every launch and
    curve trade of that launchpad mentions). LaunchLab events carry neither the mint nor the trader, so each new pool is read once
    (getAccountInfo) and each successful trade costs one getTransaction for its signer. Stonk.fun does a few trades a minute."""
    import httpx, websockets
    name = ws_url.split('?')[0] + (' via tunnel' if via else ''); backoff = 1.0; queue = asyncio.Queue(maxsize=5000); pools = {}

    async def pool_info(client, pool):
        if pool in pools: return pools[pool]
        acc = await _rpc(client, rpc_url, 'getAccountInfo', [pool, {'encoding': 'base64', 'commitment': 'confirmed'}])
        info = None
        try:
            if acc and acc.get('value'): info = ll_parse_pool(base64.b64decode(acc['value']['data'][0]))
        except Exception:
            info = None
        if info is not None and info['platform_config'] != platform: info = False      # another launchpad's pool
        if info is not None: pools[pool] = info
        if len(pools) > 20000:
            for k in list(pools)[:5000]: pools.pop(k, None)
        return info

    async def signer(client, sig):
        tx = await _rpc(client, rpc_url, 'getTransaction', [sig, {'encoding': 'json', 'maxSupportedTransactionVersion': 1, 'commitment': 'confirmed'}], tries=4)
        try: return tx['transaction']['message']['accountKeys'][0]
        except Exception: return None

    async def work(client):
        while True:
            t, slot, sig, evs = await queue.get()
            try:
                wallet = None
                for kind, e in evs:
                    pool = await pool_info(client, e['pool'])
                    if not pool: continue
                    if kind == 'T' and wallet is None: wallet = await signer(client, sig) or '?'
                    store.add_launchlab(kind, e, pool, t, slot, wallet, launchpad)
            except Exception as ex:
                log(f'{launchpad}: event skipped ({type(ex).__name__})')

    async with httpx.AsyncClient() as client:
        tasks = [asyncio.create_task(work(client)) for _ in range(workers)]
        try:
            while True:
                try:
                    async with websockets.connect(ws_url, **connect_kwargs(via)) as ws:
                        await ws.send(json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'logsSubscribe', 'params': [{'mentions': [platform]}, {'commitment': 'confirmed'}]}))
                        log(f'{launchpad}: connected to {name}'); backoff = 1.0
                        while True:
                            raw = await asyncio.wait_for(ws.recv(), silence_s)
                            try: msg = json.loads(raw)
                            except Exception: continue
                            if msg.get('method') != 'logsNotification': continue
                            p = msg['params']['result']; v = p.get('value') or {}
                            if v.get('err') is not None: continue
                            evs = launchlab_events_from_logs(v.get('logs'))
                            if evs and not queue.full():
                                queue.put_nowait((time.time(), (p.get('context') or {}).get('slot'), v.get('signature'), evs))
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    log(f'{launchpad}: connection to {name} lost: {type(e).__name__}; retry in {backoff:g} s')
                await asyncio.sleep(backoff); backoff = min(backoff * 2, 15.0)
        finally:
            for k in tasks: k.cancel()
