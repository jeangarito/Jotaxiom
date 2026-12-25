"""Coins paired with USDC, a tokenized stock or another coin instead of SOL: their trades count in SOL at the quote's price,
the lookup says why they wait when the price is unknown, and alerts / Hot say what they are paired with."""
import asyncio, os, tempfile, time, unittest
from tests.helpers import cfg, organic_trades
from tests.test_engine_app import FakeNotifier, FakeJudge, FakeX, no_meta
from launch_risk.live import LiveStore
import narrative_alerts.engine as eng
from narrative_alerts.app import seen_by_feed
from narrative_alerts.db import DB
from narrative_alerts.engine import Engine
from narrative_alerts.hot import HotBoard
from narrative_alerts.notify import alert_text

Q = 'SPCXxcqXj6e5dJDVNovHN8744zkbhM2bYudU45BimGb'
M = '8xotnLDMm6WWL4SDZxvjrTf6LBj4RtNzQPatfk71pump'


def quote_trades(t0, n=120):
    """organic_trades as a SPCX-paired coin records them before its price is known (SPCX = 2.5 SOL, 6 decimals)."""
    out = []
    for x in organic_trades(t0, n):
        vtok = 800_000_000.0
        out.append({**x, 'sol': 0.0, 'price': 0.0, 'sol_curve': False, 'q': Q, 'q_raw': int(x['sol'] / 2.5 * 1e6),
                    'vq_raw': int(x['price'] * vtok / 2.5 * 1e6), 'vtok': vtok, 'rtok': vtok - 279_900_000})
    return out


def store_with(trades, t0):
    st = LiveStore()
    st.created[M] = t0; st.trades[M] = trades; st.quote_seen[Q] = t0
    st.meta[M] = {'name': 'XAI Token', 'symbol': 'XAI', 'uri': 'ipfs://x', 'creator': 'DEV', 'quote': Q}
    return st


class FakeMarket:
    async def sol_usd(self): return 58.0
    async def quotes_usd(self, mints): return {Q: (145.0, 'SPCX', 'SpaceX - Backpack Securities')} if Q in mints else {}


class QuoteTest(unittest.TestCase):
    def test_lookup_explains_then_counts(self):
        now = time.time(); st = store_with(quote_trades(now - 300), now - 300)
        s = seen_by_feed(st, M, cfg(), now, 58.0)
        self.assertEqual(s['trades'], 120); self.assertIsNone(s['mc_sol'])
        self.assertTrue(any('Trades against SPCX…, not SOL' in w for w in s['why_not_checked']), s['why_not_checked'])
        self.assertFalse(any('standard pump.fun SOL curve' in w for w in s['why_not_checked']))
        st.set_quote(Q, 'SPCX', 6, 2.5, 'SpaceX - Backpack Securities')
        s = seen_by_feed(st, M, cfg(), now, 58.0)
        self.assertEqual(s['quote']['symbol'], 'SPCX'); self.assertFalse(any('Trades against' in w for w in s['why_not_checked']))
        self.assertGreater(s['mc_sol'], 0)

    def test_engine_prices_quotes(self):
        now = time.time(); st = store_with(quote_trades(now - 300), now - 300)

        async def decimals(client, url, mint): return 6
        old = eng.onchain.mint_decimals; eng.onchain.mint_decimals = decimals
        try:
            e = Engine(cfg(min_trades=40, min_unique_buyers=20, min_mc_sol=1), st, DB(os.path.join(tempfile.mkdtemp(), 'q.sqlite')),
                       None, FakeX(), FakeJudge(90), FakeNotifier(), FakeMarket())
            self.assertEqual(e.candidates(now), [])                 # unpriced: nothing to measure yet
            asyncio.run(e.refresh_quotes(now))
        finally:
            eng.onchain.mint_decimals = old
        self.assertAlmostEqual(st.quotes[Q]['sol'], 145 / 58)
        L = st.trades[M]; self.assertTrue(all(x['sol_curve'] for x in L))
        self.assertAlmostEqual(L[5]['sol'], organic_trades(now - 300)[5]['sol'] * 145 / 58 / 2.5, places=4)
        self.assertEqual(e.candidates(now), [M])
        # a coin paired with a fresh pump.fun coin DexScreener does not know yet: priced from that coin's own curve
        P = 'PumpQuote1111111111111111111111111111111pump'; M2 = 'Other22222222222222222222222222222222222pump'
        st.trades[P] = [{'t': now, 'wallet': 'w', 'side': 'buy', 'sol': 1.0, 'tokens': 1e6, 'price': 4e-8, 'sol_curve': True}]
        st.meta[P] = {'symbol': 'BABY', 'name': 'Baby'}; st.created[P] = now - 600
        st.trades[M2] = [{**x, 'q': P, 'sol': 0.0, 'price': 0.0, 'sol_curve': False} for x in quote_trades(now - 300, 5)]; st.quote_seen[P] = now
        old = eng.onchain.mint_decimals; eng.onchain.mint_decimals = decimals
        try:
            asyncio.run(e.refresh_quotes(now))
        finally:
            eng.onchain.mint_decimals = old
        self.assertEqual(st.quotes[P]['symbol'], 'BABY'); self.assertAlmostEqual(st.quotes[P]['sol'], 4e-8)
        self.assertTrue(all(x['sol_curve'] for x in st.trades[M2]))
        # $Pilly: an established quote whose DexScreener price is missing for one round keeps its last good price;
        # its curve (or anything filed under its mint) is never used once it has a price
        st.trades[P].append({'t': now + 30, 'wallet': 'w', 'side': 'buy', 'sol': 1.0, 'tokens': 1e6, 'price': 7e-9, 'sol_curve': True})
        old = eng.onchain.mint_decimals; eng.onchain.mint_decimals = decimals
        try:
            for k in range(1, 5):                   # more rounds than the jump guard's 3 confirmations
                asyncio.run(e.refresh_quotes(now + 30 * k))
        finally:
            eng.onchain.mint_decimals = old
        self.assertAlmostEqual(st.quotes[P]['sol'] / 4e-8, 1.0)     # relative: assertAlmostEqual(7e-9, 4e-8) would pass

    def test_quote_price_jump_waits_for_confirmation(self):
        # $Hype / $PERPBALL (paired with HYPE): one bad reading of HYPE's price turned a dead coin into 7,830x
        now = time.time(); st = store_with(quote_trades(now - 300), now - 300)
        st.set_quote(Q, 'SPCX', 6, 2.5, 'SpaceX - Backpack Securities')
        price = {'usd': 145.0}

        class JumpyMarket(FakeMarket):
            async def quotes_usd(self, mints): return {Q: (price['usd'], 'SPCX', 'SpaceX')}
        e = Engine(cfg(), st, DB(os.path.join(tempfile.mkdtemp(), 'j.sqlite')), None, FakeX(), FakeJudge(90), FakeNotifier(), JumpyMarket())
        price['usd'] = 145.0 * 7830
        for _ in range(2):
            asyncio.run(e.refresh_quotes(now))
            self.assertAlmostEqual(st.quotes[Q]['sol'], 2.5)          # ignored
        price['usd'] = 145.0 * 1.5                                    # back to normal: a normal move is used at once
        asyncio.run(e.refresh_quotes(now))
        self.assertAlmostEqual(st.quotes[Q]['sol'], 145 * 1.5 / 58)
        self.assertEqual(e.quote_jumps, {})
        price['usd'] = 145.0 * 10                                     # a real 6x move, seen three times in a row: used
        for i in range(3):
            asyncio.run(e.refresh_quotes(now))
        self.assertAlmostEqual(st.quotes[Q]['sol'], 1450 / 58)

    def test_fallback_needs_a_coin_seen_launched(self):
        # an established token (HYPE, WBTC) that DexScreener missed this time is never priced from trades filed under its mint
        now = time.time(); st = store_with(quote_trades(now - 300), now - 300)
        H = 'Hype1111111111111111111111111111111111111111'
        st.trades[H] = [{'t': now, 'wallet': 'w', 'side': 'buy', 'sol': 1.0, 'tokens': 1e6, 'price': 0.5, 'sol_curve': True}]
        st.trades[M] = [{**x, 'q': H, 'sol': 0.0, 'price': 0.0, 'sol_curve': False} for x in quote_trades(now - 300, 5)]
        st.quote_seen.clear(); st.quote_seen[H] = now

        async def decimals(client, url, mint): return 9
        old = eng.onchain.mint_decimals; eng.onchain.mint_decimals = decimals
        try:
            e = Engine(cfg(), st, DB(os.path.join(tempfile.mkdtemp(), 'f.sqlite')), None, FakeX(), FakeJudge(90), FakeNotifier(), FakeMarket())
            asyncio.run(e.refresh_quotes(now))
        finally:
            eng.onchain.mint_decimals = old
        self.assertIsNone(st.quotes[H]['sol'])                        # waits unpriced instead
        self.assertFalse(any(x['sol_curve'] for x in st.trades[M]))


class QuoteEngineTest(unittest.TestCase):
    def test_rated_and_alerted_with_quote(self):
        async def no_image(client, url, *a): return None
        eng.fetch_metadata, eng.fetch_image = no_meta, no_image
        self.db = DB(os.path.join(tempfile.mkdtemp(), 'e.sqlite'))
        t0 = time.time() - 300; st = store_with(quote_trades(t0), t0); st.set_quote(Q, 'SPCX', 6, 2.5, 'SpaceX - Backpack Securities')
        e = Engine(cfg(min_trades=40, min_unique_buyers=20, min_mc_sol=1), st, self.db, None, FakeX(), FakeJudge(90), FakeNotifier())
        self.assertEqual(e.candidates(time.time()), [M])
        row = asyncio.run(e.evaluate(M))
        self.assertEqual(row['status'], 'rated'); self.assertEqual(row['quote']['symbol'], 'SPCX')
        self.assertEqual(self.db.token(M)[0]['data']['quote']['symbol'], 'SPCX')
        self.assertIn('Paired with SPCX (SpaceX - Backpack Securities), not SOL', alert_text(row, 'u'))
        h = HotBoard(cfg(hot_enter_buyers=12, hot_enter_net_sol=3), st, self.db)
        items = h.update(t0 + 250)
        self.assertTrue(items and items[0]['quote']['symbol'] == 'SPCX', items)



class MayhemTest(unittest.TestCase):
    def test_mayhem_not_read_unless_enabled(self):
        now = time.time(); st = LiveStore(); m = 'Mayhem111111111111111111111111111111111pump'
        st.created[m] = now - 300; st.trades[m] = [{**x, 'sol_curve': True} for x in organic_trades(now - 300)]
        st.meta[m] = {'name': 'May', 'symbol': 'MAY', 'creator': 'DEV', 'mayhem': True}
        db = DB(os.path.join(tempfile.mkdtemp(), 'm.sqlite')); kw = dict(min_trades=40, min_unique_buyers=20, min_mc_sol=1)
        self.assertEqual(Engine(cfg(**kw), st, db, None, FakeX(), FakeJudge(90), FakeNotifier()).candidates(now), [])
        self.assertEqual(Engine(cfg(rate_mayhem=True, **kw), st, db, None, FakeX(), FakeJudge(90), FakeNotifier()).candidates(now), [m])
        why = seen_by_feed(st, m, cfg(), now, 58.0)['why_not_checked']
        self.assertTrue(any('Mayhem mode coin' in w for w in why), why)
        # BLOCK_MAYHEM: never on the Hot board, never read
        st.trades[m] = [{**x, 't': now - 200 + i} for i, x in enumerate(st.trades[m])]
        self.assertEqual([i['mint'] for i in HotBoard(cfg(hot_enter_buyers=12, hot_enter_net_sol=3), st, db).update(now)], [m])
        self.assertEqual(HotBoard(cfg(block_mayhem=True, hot_enter_buyers=12, hot_enter_net_sol=3), st, db).update(now), [])
        self.assertEqual(Engine(cfg(rate_mayhem=True, block_mayhem=True, **kw), st, db, None, FakeX(), FakeJudge(90), FakeNotifier()).candidates(now), [])
        self.assertTrue(any('blocked' in w for w in seen_by_feed(st, m, cfg(block_mayhem=True), now, 58.0)['why_not_checked']))


if __name__ == '__main__':
    unittest.main()
