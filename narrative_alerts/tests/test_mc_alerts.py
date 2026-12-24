"""'Buying now' alerts: one per coin the moment it crosses $5k (no minimum age) with safety passed; healthy under 35% top 10 and
bundle, risky up to 45%, nothing above. Posted to the paid Discord channel; 'Still climbing' measures from them."""
import asyncio, json, os, tempfile, time, unittest
import httpx
from tests.helpers import cfg, organic_trades, FakeStore
from narrative_alerts.db import DB
from narrative_alerts.discord import Discord
from narrative_alerts.mc_alerts import McAlerts
from narrative_alerts.notify import mc_alert_text

SOL = 100.0          # $5,000 = 50 SOL market cap


class Notifier:
    def __init__(self): self.items = []
    async def mc_alert(self, i): self.items.append(i)


class Market:
    def __init__(self, mk=None): self.mk = mk or {}
    async def sol_usd(self): return SOL
    async def tokens_many(self, mints): return {m: self.mk[m] for m in mints if m in self.mk}


def store_with(trades_by_mint, t0):
    meta = {m: {'name': m.title(), 'symbol': m.upper(), 'creator': 'DEV' + m} for m in trades_by_mint}
    return FakeStore({m: t0 for m in trades_by_mint}, trades_by_mint, meta)


def snipe(t0, pct):
    """Another wallet buying pct% of the supply in the launch block (a bundle)."""
    return {'t': t0, 'slot': 101, 'wallet': 'SNIPER', 'side': 'buy', 'sol': 5.0, 'tokens': pct * 1e7, 'price': 3e-8}


class McAlertsTest(unittest.TestCase):
    def setUp(self):
        self.db = DB(os.path.join(tempfile.mkdtemp(), 'm.sqlite')); self.n = Notifier()

    def run_step(self, store, now, **kw):
        a = McAlerts(cfg(**kw), store, self.db, self.n, None, Market())
        return a, asyncio.run(a.step(now))

    def test_alert_the_moment_it_crosses_without_waiting(self):
        t0 = time.time() - 200; L = organic_trades(t0, 120)            # ~76 SOL = ~$7.6k, 4 minutes old
        early = [x for x in L if x['price'] * 1e9 * SOL < 5000]
        a, n = self.run_step(store_with({'early': early}, t0), t0 + 100)
        self.assertEqual(n, 0)                                          # still under $5k
        st = store_with({'coin': L}, t0)
        a, n = self.run_step(st, L[-1]['t'] + 1, min_age_s=600)        # MIN_AGE does not apply here
        self.assertEqual(n, 1)
        i = self.n.items[0]
        self.assertEqual(i['risk'], 'healthy'); self.assertGreaterEqual(i['mc_usd'], 5000); self.assertTrue(self.db.mc_alert_exists('coin'))
        self.assertEqual(asyncio.run(a.step(L[-1]['t'] + 60)), 0)       # once per coin

    def test_risky_between_35_and_45(self):
        t0 = time.time() - 300; L = sorted(organic_trades(t0, 120) + [snipe(t0, 20)], key=lambda x: (x['t'], x['slot']))
        a, n = self.run_step(store_with({'coin': L}, t0), L[-1]['t'] + 1)
        self.assertEqual(n, 1); self.assertEqual(self.n.items[0]['risk'], 'risky')
        self.assertIn('top10_risky', self.n.items[0]['warnings'])
        self.assertIn('⚠️ Risky holders', mc_alert_text(self.n.items[0], 'https://pump.fun/coin/coin'))

    def test_nothing_above_45(self):
        t0 = time.time() - 300; L = sorted(organic_trades(t0, 120) + [snipe(t0, 50)], key=lambda x: (x['t'], x['slot']))
        a, n = self.run_step(store_with({'coin': L}, t0), L[-1]['t'] + 1)
        self.assertEqual(n, 0); self.assertFalse(self.db.mc_alert_exists('coin'))

    def test_too_old(self):
        t0 = time.time() - 7200; L = organic_trades(t0, 120)
        a, n = self.run_step(store_with({'coin': L}, t0), t0 + 3700)
        self.assertEqual(n, 0)


class Fake:
    def __init__(self): self.reqs = []; self.n = 0
    def __call__(self, req):
        self.reqs.append((req.method, str(req.url), json.loads(req.content or b'{}'))); self.n += 1
        return httpx.Response(200, json={'id': f'msg{self.n}'})


class DiscordMcTest(unittest.TestCase):
    def test_post_then_quiet_result_and_no_duplicate_narrative_call(self):
        db = DB(os.path.join(tempfile.mkdtemp(), 'd.sqlite')); fake = Fake()
        d = Discord(cfg(discord_webhook_url='https://discord.com/api/webhooks/1/a', discord_free_webhook_url='https://discord.com/api/webhooks/2/f',
                        discord_recap_hour_utc=24), db,
                    httpx.AsyncClient(transport=httpx.MockTransport(fake)))
        now = time.time()
        i = {'mint': 'M1', 'symbol': 'PEPE', 't': now - 4000, 'mc_usd': 5200, 'age_s': 150, 'buyers': 45, 'net_buy_sol_5m': 8.2,
             'top10_pct': 22.0, 'bundle_pct': 3.1, 'risk': 'healthy'}
        self.assertEqual(asyncio.run(d.mc_alert(i)), 'msg1')
        e = fake.reqs[0][2]['embeds'][0]
        self.assertIn('Buying now · $PEPE crossed $5.0k', e['title']); self.assertIn('Healthy holders', e['description'])
        self.assertIsNone(asyncio.run(d.mc_alert(i)))                   # once
        ev = {'mint': 'M1', 'id': 7, 'tier': 'regular', 'score': 50, 'evaluated_t': now, 'data': {}}
        self.assertIsNone(asyncio.run(d.call(ev)))                      # already posted as Buying now
        asyncio.run(d.results(now, Market({'M1': {'mc_usd': 10400}})))
        methods = [(m, '/2/f' in u) for m, u, _b in fake.reqs]
        # paid: the result edits the post, no extra message; free: the winner is posted (peaked 2x)
        self.assertEqual(methods, [('POST', False), ('PATCH', False), ('POST', True)])
        self.assertIn('Peak **2.0x**', json.dumps(fake.reqs[1][2], ensure_ascii=False))
        self.assertIn('Buying now call $PEPE reached 2.0x', json.dumps(fake.reqs[2][2], ensure_ascii=False))

    def test_free_channel_skips_coins_that_did_not_go_up(self):
        db = DB(os.path.join(tempfile.mkdtemp(), 'd.sqlite')); fake = Fake()
        d = Discord(cfg(discord_webhook_url='https://discord.com/api/webhooks/1/a', discord_free_webhook_url='https://discord.com/api/webhooks/2/f',
                        discord_recap_hour_utc=24), db, httpx.AsyncClient(transport=httpx.MockTransport(fake)))
        now = time.time()
        asyncio.run(d.mc_alert({'mint': 'M2', 'symbol': 'DUD', 't': now - 4000, 'mc_usd': 5000, 'risk': 'healthy'}))
        asyncio.run(d.results(now, Market({'M2': {'mc_usd': 4000}})))
        self.assertFalse(any('/2/f' in u for _m, u, _b in fake.reqs))


class RunnersFromMcTest(unittest.TestCase):
    def test_still_climbing_measures_from_the_5k_alert(self):
        from narrative_alerts.runners import RunnerBoard
        db = DB(os.path.join(tempfile.mkdtemp(), 'r.sqlite')); now = time.time()
        db.add_mc_alert({'mint': 'M1', 'symbol': 'PEPE', 'name': 'Pepe', 't': now - 1800, 'created_t': now - 2000, 'mc_sol': 50,
                         'mc_usd': 5000, 'sol_usd': SOL, 'warnings': [], 'risk': 'healthy'})
        mk = {'M1': {'mc_usd': 20000, 'change_pct': {'h1': 80}, 'liquidity_usd': 9000, 'txns_h1': 500, 'on_curve': True}}
        items = asyncio.run(RunnerBoard(cfg(runners_alerts=False), db, Market(mk)).update(now))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['x'], 4.0); self.assertTrue(items[0]['from_mc_alert'])


if __name__ == '__main__':
    unittest.main()


class YoungCandidateTest(unittest.TestCase):
    def test_rated_at_once_past_5k_instead_of_waiting(self):
        from tests.test_engine_app import FakeNotifier, FakeJudge, FakeX
        from narrative_alerts.engine import Engine
        t0 = time.time() - 250; L = organic_trades(t0, 120); now = L[-1]['t'] + 1      # 4 min old, ~$7.6k
        st = store_with({'coin': L}, t0)
        e = Engine(cfg(min_age_s=600, max_age_s=3600), st, DB(os.path.join(tempfile.mkdtemp(), 'y.sqlite')), None, FakeX(),
                   FakeJudge(50), FakeNotifier())
        self.assertEqual(e.candidates(now), [])                     # SOL price unknown yet: waits as before
        e.hot.sol_usd = SOL
        self.assertEqual(e.candidates(now), ['coin'])
        e.hot.sol_usd = 10.0                                          # same coin at $760: waits MIN_AGE
        self.assertEqual(e.candidates(now), [])


class AdoptedTest(unittest.TestCase):
    """Launch missed by the feed: our trades lack the first buys, so the holders come from the chain, as for a narrative rating."""
    def go(self, oc):
        t0 = time.time() - 300; L = organic_trades(t0, 120)
        st = store_with({'coin': L}, t0); st.meta['coin']['adopted'] = True
        db = DB(os.path.join(tempfile.mkdtemp(), 'a.sqlite')); n = Notifier()
        a = McAlerts(cfg(), st, db, n, None, Market())
        async def holders(m, creator, L): return oc
        a.onchain_holders = holders
        return asyncio.run(a.step(L[-1]['t'] + 1)), n

    def test_real_holders_block_it(self):
        self.assertEqual(self.go({'ok': True, 'top10_pct': 76.2, 'dev_hold_pct': 1.0})[0], 0)

    def test_real_holders_set_the_risk(self):
        k, n = self.go({'ok': True, 'top10_pct': 40.0, 'dev_hold_pct': 1.0})
        self.assertEqual(k, 1); self.assertEqual(n.items[0]['risk'], 'risky'); self.assertEqual(n.items[0]['top10_pct'], 40.0)

    def test_unknown_holders_wait(self):
        self.assertEqual(self.go({'ok': None})[0], 0)
