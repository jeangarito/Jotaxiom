"""Prices in dollars: SOL/USD (to show market caps as "$10.2k" instead of SOL) and a token's market right now (DexScreener),
for tokens the live feed no longer holds or that moved to PumpSwap. Everything is cached and every failure returns None."""
import logging, time

log = logging.getLogger('market')

SOL_SOURCES = (
    ('https://api.coinbase.com/v2/prices/SOL-USD/spot', lambda j: j['data']['amount']),
    ('https://api.coingecko.com/api/v3/simple/price?ids=solana&vs_currencies=usd', lambda j: j['solana']['usd']),
    ('https://api.binance.com/api/v3/ticker/price?symbol=SOLUSDT', lambda j: j['price']),
)
DEXSCREENER = 'https://api.dexscreener.com/tokens/v1/solana/{mint}'


def parse_dexscreener(pairs, mint):
    """The most liquid pair whose base token is this mint -> plain dict, or None."""
    if not isinstance(pairs, list):
        pairs = (pairs or {}).get('pairs') or []
    mine = [p for p in pairs if isinstance(p, dict) and (p.get('baseToken') or {}).get('address') == mint]
    if not mine:
        return None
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
            'price_sol': price_native, 'dex': dex, 'price_from_reserves': suspect, 'on_curve': dex == 'pumpfun',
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
        return out

    async def quotes_usd(self, mints):
        """mint -> (dollar price, symbol, name) for the tokens pump.fun coins are paired with instead of SOL (USDC, tokenized
        stocks, other coins). One DexScreener call per 30 tokens; tokens it does not know are left out."""
        out, rest = {}, []
        for m in dict.fromkeys(mints):
            if m in STABLE_USD:
                out[m] = (1.0, STABLE_USD[m], STABLE_USD[m])
            else:
                rest.append(m)
        for m, t in (await self.tokens_many(rest)).items():
            if t.get('price_usd'):
                out[m] = (t['price_usd'], t.get('symbol'), t.get('name'))
        return out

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
