"""Prices in dollars: SOL/USD (to show market caps as "$10.2k" instead of SOL) and a token's market right now (DexScreener),
for tokens the live feed no longer holds or that moved to PumpSwap. Everything is cached and every failure returns None."""
import asyncio, logging, statistics, time

log = logging.getLogger('market')

SOL_SOURCES = (
    ('https://api.coinbase.com/v2/prices/SOL-USD/spot', lambda j: j['data']['amount']),
    ('https://api.coingecko.com/api/v3/simple/price?ids=solana&vs_currencies=usd', lambda j: j['solana']['usd']),
    ('https://api.binance.com/api/v3/ticker/price?symbol=SOLUSDT', lambda j: j['price']),
)
DEXSCREENER = 'https://api.dexscreener.com/tokens/v1/solana/{mint}'
DEXSCREENER_PAIRS = 'https://api.dexscreener.com/token-pairs/v1/solana/{mint}'
WSOL = 'So11111111111111111111111111111111111111112'
# pairs quoted in these give a token's real dollar price. A pool against some other token can show any price: on Dec 22 2026
# DexScreener's top pair for HYPE was HYPE/MET at $323,161 (real price ~$64) with "$112k" of liquidity, and it turned dead
# coins paired with HYPE into 7,000x moves.
REFERENCE_QUOTES = {WSOL, 'EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v', 'Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB'}

YOUNG_PAIR_S = 1800          # pools younger than this are ignored when an older one has real liquidity


def parse_dexscreener(pairs, mint):
    """The most liquid pair whose base token is this mint -> plain dict, or None."""
    if not isinstance(pairs, list):
        pairs = (pairs or {}).get('pairs') or []
    mine = [p for p in pairs if isinstance(p, dict) and (p.get('baseToken') or {}).get('address') == mint]
    if not mine:
        return None
    ref = [p for p in mine if (p.get('quoteToken') or {}).get('address') in REFERENCE_QUOTES]
    mine = ref or mine                   # a pool against SOL or a dollar coin when there is one: other pools can show any price
    # a pool made minutes ago can show any price and liquidity (seeded one-sided): on Dec 27 2026 a Meteora pool created 8 s
    # before the snapshot gave $HEDWIG an $857k peak; today it holds $0.05. Older pools with real liquidity win over it.
    liq_of = lambda p: float((p.get('liquidity') or {}).get('usd') or 0)
    cutoff = (time.time() - YOUNG_PAIR_S) * 1000
    settled = [p for p in mine if (p.get('pairCreatedAt') or 0) < cutoff]
    if any(liq_of(p) >= 5000 for p in settled):
        mine = settled
    p = max(mine, key=lambda p: float((p.get('liquidity') or {}).get('usd') or 0))
    num = lambda v: float(v) if v not in (None, '') else None
    dex = p.get('dexId') or ''
    mc, price_usd, price_native = num(p.get('marketCap') or p.get('fdv')), num(p.get('priceUsd')), num(p.get('priceNative'))
    liq = p.get('liquidity') or {}; liq_usd = num(liq.get('usd'))
    base, quote = num(liq.get('base')), num(liq.get('quote'))
    suspect = False
    if dex == 'pumpswap' and base and quote and price_native and price_usd:      # constant-product pool: reserves = price
        # the pool's own reserves give its real price; a last trade far from it (a rug that left the pool full of tokens,
        # a manipulated trade) inflates price, market cap and liquidity on DexScreener: use the reserves instead
        implied = quote / base; ratio = implied / price_native
        if ratio < 1 / 3 or ratio > 3:
            suspect = True; quote_usd = price_usd / price_native
            price_native, price_usd = implied, implied * quote_usd
            mc = mc * ratio if mc else None; liq_usd = 2 * quote * quote_usd
    ch, tx = p.get('priceChange') or {}, (p.get('txns') or {}).get('h1') or {}
    return {'source': 'dexscreener', 'mc_usd': mc, 'price_usd': price_usd,
            # priceNative is in the pair's quote token: only a SOL price when the pair is quoted in SOL (Dec 30: a WBTC pair's
            # price was read as SOL and the paper wallet stopped out a coin that had not moved)
            'price_sol': price_native if ((p.get('quoteToken') or {}).get('address') == WSOL) else None, 'dex': dex, 'price_from_reserves': suspect, 'on_curve': dex == 'pumpfun',
            'change_pct': {} if suspect else {k: ch.get(k) for k in ('m5', 'h1', 'h6', 'h24') if ch.get(k) is not None},
            'volume_h24_usd': num((p.get('volume') or {}).get('h24')), 'liquidity_usd': liq_usd,
            'txns_h1': (tx.get('buys') or 0) + (tx.get('sells') or 0),
            'name': (p.get('baseToken') or {}).get('name'), 'symbol': (p.get('baseToken') or {}).get('symbol'),
            'pair_url': p.get('url'), 'pair_created_t': (p.get('pairCreatedAt') or 0) / 1000 or None, 't': time.time()}


STABLE_USD = {'EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v': 'USDC', 'Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB': 'USDT'}


class Market:
    def __init__(self, client, sol_ttl=60, token_ttl=20):
        self.c, self.sol_ttl, self.token_ttl = client, sol_ttl, token_ttl
        self._sol, self._sol_t = None, 0.0
        self._tok: dict[str, tuple[float, dict | None]] = {}
        self._ref: dict[str, tuple[float, float | None]] = {}

    async def sol_usd(self):
        if self._sol and time.time() - self._sol_t < self.sol_ttl:
            return self._sol
        for url, pick in SOL_SOURCES:
            try:
                r = await self.c.get(url, timeout=6)
                if r.status_code == 200:
                    v = float(pick(r.json()))
                    if 1 < v < 100_000:
                        self._sol, self._sol_t = v, time.time()
                        return v
            except Exception as e:
                log.debug('SOL price from %s failed: %s', url, e)
        return self._sol          # last known price (maybe stale), or None

    async def tokens_many(self, mints):
        """mint -> market (as token()) for many tokens: one DexScreener call per 30 tokens. Tokens it does not know are left out."""
        out, mints = {}, list(dict.fromkeys(mints))
        for i in range(0, len(mints), 30):
            part = mints[i:i + 30]
            try:
                r = await self.c.get(DEXSCREENER.format(mint=','.join(part)), timeout=10)
                pairs = r.json() if r.status_code == 200 else []
            except Exception as e:
                log.debug('DexScreener batch failed: %s', e); continue
            for m in part:
                t = parse_dexscreener(pairs, m)
                if t:
                    out[m] = t; self._tok[m] = (time.time(), t)
        self._trim_tok()
        return out

    def _trim_tok(self):
        # the batch lookups (runners, outcomes, paper) filled this cache without ever trimming it: it grew all day
        if len(self._tok) > 2000:
            for k in list(self._tok)[:len(self._tok) - 1500]:
                self._tok.pop(k, None)

    async def quotes_usd(self, mints):
        """mint -> (dollar price, symbol, name) for the tokens pump.fun coins are paired with instead of SOL (USDC, tokenized
        stocks, other coins). DexScreener's batch call says which tokens it knows; the price of each of those comes from ALL its
        pairs against SOL, USDC or USDT with real liquidity (median of the deepest few), never from a pool against some other
        token. Tokens it does not know are left out."""
        out, rest = {}, []
        for m in dict.fromkeys(mints):
            if m in STABLE_USD:
                out[m] = (1.0, STABLE_USD[m], STABLE_USD[m])
            else:
                rest.append(m)
        known = await self.tokens_many(rest)
        sem = asyncio.Semaphore(6)

        async def one(m, t):
            async with sem:
                usd = await self.reference_price(m)
            if usd:
                out[m] = (usd, t.get('symbol'), t.get('name'))
        await asyncio.gather(*(one(m, t) for m, t in known.items()))
        return out

    async def reference_price(self, mint, min_liq_usd=5000.0, ttl=300.0):
        """Dollar price of a token from its pairs against SOL, USDC or USDT (median of the up to 5 deepest with at least
        min_liq_usd), or None. Cached ttl seconds."""
        hit = self._ref.get(mint)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        price = None
        try:
            r = await self.c.get(DEXSCREENER_PAIRS.format(mint=mint), timeout=8)
            pairs = r.json() if r.status_code == 200 else None
        except Exception as e:
            log.debug('DexScreener pairs of %s failed: %s', mint, e); pairs = None
        if isinstance(pairs, dict):
            pairs = pairs.get('pairs')
        if isinstance(pairs, list):
            good = []
            for p in pairs:
                if not isinstance(p, dict) or (p.get('baseToken') or {}).get('address') != mint:
                    continue
                if (p.get('quoteToken') or {}).get('address') not in REFERENCE_QUOTES:
                    continue
                try:
                    liq, usd = float((p.get('liquidity') or {}).get('usd') or 0), float(p.get('priceUsd') or 0)
                except (TypeError, ValueError):
                    continue
                if liq >= min_liq_usd and usd > 0:
                    good.append((liq, usd))
            if good:
                price = statistics.median(u for _l, u in sorted(good, reverse=True)[:5])
        if pairs is not None or hit is None:      # a failed call keeps the last good price until the next try
            self._ref[mint] = (time.time(), price)
        if len(self._ref) > 3000:
            for k in list(self._ref)[:1000]:
                self._ref.pop(k, None)
        if pairs is None and hit:
            return hit[1]
        return price

    async def token(self, mint):
        hit = self._tok.get(mint)
        if hit and time.time() - hit[0] < self.token_ttl:
            return hit[1]
        out = None
        try:
            r = await self.c.get(DEXSCREENER.format(mint=mint), timeout=8)
            if r.status_code == 200:
                out = parse_dexscreener(r.json(), mint)
        except Exception as e:
            log.debug('DexScreener %s failed: %s', mint, e)
        self._tok[mint] = (time.time(), out)
        if len(self._tok) > 2000:
            for k in list(self._tok)[:500]:
                self._tok.pop(k, None)
        return out
