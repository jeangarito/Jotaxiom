"""Quote token prices come only from pairs against SOL / USDC / USDT (the HYPE/MET pool at $323k must not count)."""
import asyncio, unittest
from narrative_alerts.market import Market, parse_dexscreener, WSOL

HYPE = '98sMhvDwXj1RQi5c5Mndm3vPe9cBqPrbLaufMXFNMh5g'; MET = 'METvsvVRapdj9cFLzq4Tr43xK4tAjQfwX76z3n6mWQL'
USDC = 'EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v'


def pair(quote, usd, liq, base=HYPE, sym='HYPE'):
    return {'baseToken': {'address': base, 'symbol': sym, 'name': 'Hyperliquid'}, 'quoteToken': {'address': quote},
            'priceUsd': str(usd), 'priceNative': '1', 'liquidity': {'usd': liq}, 'dexId': 'meteora'}


BATCH = [pair(MET, 323161.34, 112587)]                      # what tokens/v1 returned for HYPE on Dec 22 2026
ALL = BATCH + [pair(WSOL, 64.62, 1843819), pair(USDC, 64.61, 1292939), pair(WSOL, 64.65, 1873043), pair(WSOL, 64.53, 33811),
               pair(USDC, 64.43, 292261), pair(WSOL, 99.0, 900)]      # the last one is too thin to count


class Resp:
    def __init__(self, code, body): self.status_code, self.body = code, body
    def json(self): return self.body


class Client:
    def __init__(self, fail_pairs=False): self.fail, self.calls = fail_pairs, []
    async def get(self, url, **kw):
        self.calls.append(url)
        if 'token-pairs' in url:
            return Resp(500, None) if self.fail else Resp(200, ALL)
        return Resp(200, BATCH)


class ReferencePriceTest(unittest.TestCase):
    def test_hype_priced_from_sol_and_usdc_pairs_only(self):
        out = asyncio.run(Market(Client()).quotes_usd([HYPE]))
        usd, sym, _ = out[HYPE]
        self.assertAlmostEqual(usd, 64.61, places=2); self.assertEqual(sym, 'HYPE')

    def test_failed_pairs_call_keeps_last_good_price(self):
        m = Market(Client()); asyncio.run(m.quotes_usd([HYPE]))
        m.c = Client(fail_pairs=True); m._ref[HYPE] = (0.0, m._ref[HYPE][1])      # expired
        self.assertAlmostEqual(asyncio.run(m.reference_price(HYPE)), 64.61, places=2)

    def test_unknown_without_reference_pair(self):
        class Only(Client):
            async def get(self, url, **kw):
                return Resp(200, BATCH)
        self.assertEqual(asyncio.run(Market(Only()).quotes_usd([HYPE])), {})

    def test_coin_market_prefers_reference_pool(self):
        t = parse_dexscreener(ALL, HYPE)
        self.assertLess(t['price_usd'], 100)
        self.assertEqual(parse_dexscreener(BATCH, HYPE)['price_usd'], 323161.34)    # no reference pool at all: what there is


if __name__ == '__main__':
    unittest.main()
