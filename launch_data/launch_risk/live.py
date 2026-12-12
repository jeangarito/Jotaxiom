"""Live store: listens to pump.fun on a Solana websocket (logsSubscribe) and keeps the last hours of every token in memory, with the
same interface as Dataset, so report() works live. Memory-bounded; duplicate transactions ignored; disconnections recorded as gaps."""
import asyncio, collections, json, threading, time
from .events import PUMP_PROGRAM, events_from_logs
from .stats import HourlyStats, WINDOW_S
from .creators import CreatorDB

KEEP_S = 3 * 3600; MAX_TOKENS = 60_000


class LiveStore:
    def __init__(self, keep_s=KEEP_S, max_tokens=MAX_TOKENS, stats_path=None, creators_path=':memory:'):
        self.stats = HourlyStats(stats_path); self.creator_db = CreatorDB(creators_path); self._pending = collections.deque()   # (created_t, mint) waiting for the 20-min mark
        self.trades = collections.OrderedDict(); self.created = {}; self.migrated = {}; self.gaps = []; self.meta = {}
        self._creators = collections.defaultdict(list); self._seen = collections.OrderedDict()
        self.orphan_creator = {}   # creator from trade events, for tokens whose CreateEvent was missed (disconnection, restart)
        self.orphan_mayhem = set()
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
                    self.migrated.setdefault(m, t); self.creator_db.migrated(m, t)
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
        self._finalize(now)
        cut = now - self.keep_s
        while self.trades and len(self.trades) > self.max_tokens: self._drop(next(iter(self.trades)))
        old = [m for m, t in list(self.created.items()) if t < cut]
        for m in old: self._drop(m)
        if now - getattr(self, '_orphan_prune_t', 0) > 60:     # tokens whose CreateEvent we never saw: drop when quiet for keep_s
            self._orphan_prune_t = now
            for m in [m for m, L in list(self.trades.items()) if m not in self.created and (not L or L[-1]['t'] < cut)]: self._drop(m)
        self.gaps = [g for g in self.gaps if g >= cut]
        for q in [q for q, t in self.quote_seen.items() if t < cut]: self.quote_seen.pop(q, None)

    def _drop(self, m):
        self.trades.pop(m, None); self.created.pop(m, None); self.migrated.pop(m, None); self.meta.pop(m, None); self.orphan_creator.pop(m, None); self.orphan_mayhem.discard(m)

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


async def listen(store, url, log=print, silence_s=20.0):
    """Keeps a logsSubscribe connection to the pump.fun program; reconnects with backoff (1, 2, 4 ... 15 s); records each outage as a gap.
    silence_s: no message for this long -> the connection is considered mute and is replaced. Never prints the URL query (API keys)."""
    import websockets
    name = url.split('?')[0]; backoff = 1.0
    while True:
        down_since = time.time()
        try:
            async with websockets.connect(url, max_size=None, ping_interval=20, ping_timeout=30, open_timeout=20) as ws:
                await ws.send(json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'logsSubscribe', 'params': [{'mentions': [PUMP_PROGRAM]}, {'commitment': 'confirmed'}]}))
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
        with store.lock: store.gaps.append(time.time())
        await asyncio.sleep(backoff); backoff = min(backoff * 2, 15.0)
