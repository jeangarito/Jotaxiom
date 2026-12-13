"""Hot board entries are recorded once, measured over the next hour, and summed up in the Results stats."""
import asyncio, os, tempfile, time, unittest
from tests.helpers import cfg, FakeStore
from tests.test_hot import buying
from tests.test_engine_app import FakeNotifier, FakeJudge, FakeX
from narrative_alerts.app import tier_stats
from narrative_alerts.db import DB
from narrative_alerts.engine import Engine
from narrative_alerts.hot import HotBoard


class FakeMarket:
    def __init__(self, mk): self.mk = mk
    async def sol_usd(self): return 50.0
    async def tokens_many(self, mints): return {m: self.mk[m] for m in mints if m in self.mk}


class HotCallsTest(unittest.TestCase):
    def test_record_measure_stats(self):
        now = time.time() - 4000                      # joined more than an hour ago: outcomes are final
        trades = {'papita': buying(now - 120, 30), 'mig': buying(now - 120, 20)}
        meta = {m: {'name': m.title(), 'symbol': m.upper(), 'creator': 'DEV' + m} for m in trades}
        store = FakeStore({m: now - 800 for m in trades}, trades, meta)
        db = DB(os.path.join(tempfile.mkdtemp(), 'hc.sqlite'))
        b = HotBoard(cfg(hot_enter_buyers=12, hot_enter_net_sol=3, hot_stay_buyers=5, hot_stay_net_sol=0.5), store, db)
        b.update(now); b.update(now + 10)                                # second update: already a member, not recorded again
        calls = db.hot_calls(0)
        self.assertEqual(sorted(c['mint'] for c in calls), ['mig', 'papita'])
        mc0 = {c['mint']: c['mc_sol'] for c in calls}
        # papita doubles then falls back to 1.2x within the hour; 'mig' moves to PumpSwap, DexScreener says 4x at the end
        p0 = trades['papita'][-1]['price']
        trades['papita'] += [{'t': now + 600, 'slot': 1, 'wallet': 'X', 'side': 'buy', 'sol': 1, 'tokens': 1, 'price': p0 * 2},
                             {'t': now + 3000, 'slot': 2, 'wallet': 'Y', 'side': 'sell', 'sol': 1, 'tokens': 1, 'price': p0 * 1.2}]
        store.migrated['mig'] = now + 900
        e = Engine(cfg(), store, db, None, FakeX(), FakeJudge(50), FakeNotifier(),
                   FakeMarket({'mig': {'mc_usd': mc0['mig'] * 50 * 4}}))
        asyncio.run(e.update_hot_outcomes(time.time()))
        out = {c['mint']: c['outcome'] for c in db.hot_calls(0)}
        self.assertAlmostEqual(out['papita']['peak_x'], 2.0, places=1); self.assertAlmostEqual(out['papita']['now_x'], 1.2, places=1)
        self.assertTrue(out['papita']['final'])
        self.assertTrue(out['mig']['migrated']); self.assertEqual(out['mig']['now_source'], 'dexscreener'); self.assertAlmostEqual(out['mig']['now_x'], 4.0, places=1)
        s = tier_stats(db, hours=24)['hot']['safe']
        self.assertEqual((s['entered'], s['outcomes_1h'], s['reached_2x_pct']), (2, 2, 100.0))


if __name__ == '__main__':
    unittest.main()
