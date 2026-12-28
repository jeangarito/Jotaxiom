import asyncio, os, tempfile, time, unittest
from tests.helpers import cfg, organic_trades, FakeStore
from tests.test_engine_app import EngineTest
from narrative_alerts.db import DB
from narrative_alerts.market import Market, parse_dexscreener
from narrative_alerts.notify import mc_text

M = 'tpMdrZBpw8esGDprpA9dGsmPuhN9sNdQTSUvcTrpump'
DEX = [{'chainId': 'solana', 'dexId': 'pumpswap', 'url': 'https://dexscreener.com/solana/j753', 'pairAddress': 'J753',
        'baseToken': {'address': M, 'name': 'Punch', 'symbol': 'PUNCH'}, 'quoteToken': {'address': 'So111', 'symbol': 'SOL'},
        'priceNative': '0.0000005518', 'priceUsd': '0.00003168', 'txns': {'h1': {'buys': 1188, 'sells': 869}},
        'volume': {'h24': 63376.38}, 'priceChange': {'m5': -36.98, 'h1': -26.47, 'h24': -26.47},
        'liquidity': {'usd': 10423.84}, 'fdv': 31681, 'marketCap': 31681, 'pairCreatedAt': 1796983737000},
       {'dexId': 'other', 'baseToken': {'address': 'SOMETHING_ELSE'}, 'liquidity': {'usd': 9e9}, 'marketCap': 1}]


class FakeMarket:
    def __init__(self, tok=None, sol=150.0): self.tok, self.sol = tok, sol
    async def sol_usd(self): return self.sol
    async def token(self, mint): return self.tok


class MarketTest(unittest.TestCase):
    def test_price_from_reserves_after_a_rug(self):
        """XTC on Dec 14: the PumpSwap pool held 69% of the supply and 9.5 SOL, but DexScreener showed the last trade's price
        ($996k MC, $695k 'liquidity', +53,071% 1h). The reserves give the real price."""
        xtc = {'pairs': [{'baseToken': {'address': 'X', 'symbol': 'XTC'}, 'dexId': 'pumpswap', 'marketCap': 998260, 'priceUsd': '0.001004',
                          'priceNative': '0.000007241', 'priceChange': {'h1': 53071}, 'txns': {'h1': {'buys': 149, 'sells': 6}},
                          'liquidity': {'usd': 695043, 'base': 691376975, 'quote': 9.4734}}]}
        t = parse_dexscreener(xtc, 'X')
        self.assertTrue(t['price_from_reserves']); self.assertLess(t['mc_usd'], 5000); self.assertLess(t['liquidity_usd'], 5000)
        self.assertEqual(t['change_pct'], {})
        ok = {'pairs': [{**xtc['pairs'][0], 'priceNative': '0.0000000137'}]}       # last trade in line with the reserves
        self.assertFalse(parse_dexscreener(ok, 'X')['price_from_reserves'])

    def test_parse_dexscreener(self):
        p = parse_dexscreener(DEX, M)
        self.assertEqual((p['mc_usd'], p['dex'], p['on_curve'], p['txns_h1'], p['symbol']), (31681.0, 'pumpswap', False, 2057, 'PUNCH'))
        self.assertEqual(p['change_pct']['m5'], -36.98); self.assertAlmostEqual(p['pair_created_t'], 1796983737)
        self.assertIsNone(parse_dexscreener([], M)); self.assertIsNone(parse_dexscreener({'pairs': None}, M))

    def test_sol_price_fallback_and_cache(self):
        class R:
            def __init__(self, code, j): self.status_code, self._j = code, j
            def json(self): return self._j

        class C:
            calls = 0
            async def get(self, url, timeout=None):
                C.calls += 1
                return R(500, {}) if 'coinbase' in url else R(200, {'solana': {'usd': 57.4}})
        mk = Market(C())
        self.assertEqual(asyncio.run(mk.sol_usd()), 57.4); self.assertEqual(asyncio.run(mk.sol_usd()), 57.4); self.assertEqual(C.calls, 2)

    def test_mc_text(self):
        self.assertEqual(mc_text(66.7, 150), '$10.0k'); self.assertEqual(mc_text(80, None), '80 SOL'); self.assertEqual(mc_text(None, 150), '?')


class XRetryTest(unittest.TestCase):
    def test_retries_once_on_flaky_404(self):
        import narrative_alerts.xsource as xs
        class R:
            def __init__(self, code): self.status_code = code
            def json(self): return {'user': {'screen_name': 'lilpump', 'followers': 945528}}
        class C:
            n = 0
            async def get(self, url, **k):
                C.n += 1; return R(404 if C.n == 1 else 200)
        async def fast(_s): return None
        old, xs.asyncio.sleep = xs.asyncio.sleep, fast
        try:
            x = asyncio.run(xs.XSource(C(), 'https://fx').read({'kind': 'profile', 'user': 'lilpump'}))
        finally:
            xs.asyncio.sleep = old
        self.assertEqual((C.n, x['kind'], x['author']['followers']), (2, 'profile', 945528))


class LookupTest(unittest.TestCase):
    def client(self, store=None, market=None, db=None):
        from fastapi.testclient import TestClient
        from narrative_alerts.app import create_app
        self.db = db or DB(os.path.join(tempfile.mkdtemp(), 'l.sqlite'))
        return TestClient(create_app(cfg(admin_token=''), self.db, None, store, market))

    def test_unknown_token_shows_live_market(self):
        c = self.client(FakeStore(), FakeMarket(parse_dexscreener(DEX, M)))
        r = c.get('/api/lookup/' + M).json()
        self.assertEqual((r['evals'], r['seen'], r['market']['mc_usd'], r['sol_usd']), ([], None, 31681.0, 150.0))
        self.assertEqual(c.get('/api/lookup/not-a-mint').status_code, 400)

    def test_seen_but_not_checked_explains_why(self):
        now = time.time(); mint = 'A' * 44
        store = FakeStore({mint: now - 600}, {mint: organic_trades(now - 600, n=12)}, {mint: {'name': 'Quiet', 'symbol': 'QT', 'creator': 'DEV'}})
        r = self.client(store, FakeMarket(None)).get('/api/lookup/' + mint).json()
        self.assertEqual(r['seen']['trades'], 12); self.assertTrue(any('trades (needs 40)' in w for w in r['seen']['why_not_checked']))
        self.assertEqual(r['market']['source'], 'live feed')            # DexScreener empty -> price from our own feed
        self.assertAlmostEqual(r['market']['mc_usd'], r['seen']['mc_sol'] * 150, delta=1)

    def test_checked_token_history_search_and_sol_price_saved(self):
        t = EngineTest('test_high_story_alerts_once'); t.setUp()
        from narrative_alerts.engine import Engine
        from tests.test_engine_app import FakeX, FakeJudge, FakeNotifier
        e = Engine(cfg(min_trades=40, min_unique_buyers=20, min_mc_sol=1), t.store, t.db, None, FakeX(), FakeJudge(90), FakeNotifier(), FakeMarket(sol=123.0))
        row = asyncio.run(e.evaluate('MINT1'))
        self.assertEqual(row['sol_usd'], 123.0); self.assertEqual(t.db.token('MINT1')[0]['data']['sol_usd'], 123.0)
        c = self.client(t.store, FakeMarket(None), t.db)
        self.assertEqual(c.get('/api/lookup/MINT1').status_code, 400)       # 'I' is not base58
        t.db.add_eval({**t.db.token('MINT1')[0], 'mint': M, 'sol_usd': 123.0})
        r = c.get('/api/lookup/' + M).json()
        self.assertEqual((len(r['evals']), r['evals'][0]['status'], r['evals'][0]['data']['sol_usd']), (1, 'rated', 123.0))
        self.assertEqual([i['symbol'] for i in c.get('/api/search?q=$clo').json()['items']], ['CLOWN', 'CLOWN'])   # 2 mints, same ticker
        self.assertEqual(c.get('/api/search?q=c').json()['items'], [])


if __name__ == '__main__':
    unittest.main()


class YoungPairTest(unittest.TestCase):
    def pair(self, dex, liq, mc, age_s):
        return {'baseToken': {'address': 'H'}, 'quoteToken': {'address': 'So11111111111111111111111111111111111111112'}, 'dexId': dex,
                'liquidity': {'usd': liq}, 'marketCap': mc, 'priceUsd': '1', 'priceNative': '1', 'pairCreatedAt': (time.time() - age_s) * 1000}

    def test_new_pool_does_not_beat_the_real_one(self):
        # the Hedwig case: a pool seconds old showing a big liquidity and an absurd market cap
        pairs = [self.pair('pumpswap', 28_000, 150_000, 40_000), self.pair('meteora', 90_000, 857_000, 8)]
        self.assertEqual(parse_dexscreener(pairs, 'H')['mc_usd'], 150_000)

    def test_just_migrated_pool_is_used(self):
        # right after migration the only pool with liquidity is new: the old curve pair has none
        pairs = [self.pair('pumpfun', 0, 60_000, 3000), self.pair('pumpswap', 12_000, 70_000, 60)]
        self.assertEqual(parse_dexscreener(pairs, 'H')['mc_usd'], 70_000)

