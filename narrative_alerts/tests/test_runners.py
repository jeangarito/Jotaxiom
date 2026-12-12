"""'Still climbing': rated tokens that kept going up after the rating join, stay while they hold, and leave when they fall."""
import asyncio, os, tempfile, time, unittest
from tests.helpers import cfg
from narrative_alerts.db import DB
from narrative_alerts.runners import RunnerBoard


class FakeMarket:
    def __init__(self): self.mk = {}
    async def sol_usd(self): return 50.0
    async def tokens_many(self, mints): return {m: self.mk[m] for m in mints if m in self.mk}


def rate(db, mint, sym, t, mc_sol, tier='low'):
    db.add_eval({'mint': mint, 'symbol': sym, 'name': sym.title(), 'created_t': t - 300, 'evaluated_t': t, 'status': 'rated',
                 'tier': tier, 'score': 30, 'safety_passed': True, 'sol_usd': 50.0, 'data': {'safety': {'metrics': {'mc_sol': mc_sol}}}})


class RunnersTest(unittest.TestCase):
    def test_join_stay_leave(self):
        now = time.time(); db = DB(os.path.join(tempfile.mkdtemp(), 'r.sqlite')); mk = FakeMarket()
        rate(db, 'CEPH', 'CEPH', now - 3000, 116)          # $5.8k when rated
        rate(db, 'FLAT', 'FLAT', now - 3000, 100)
        rate(db, 'FALL', 'FALL', now - 3000, 100)
        rate(db, 'OLD', 'OLD', now - 90000, 100)            # outside the 24 h window
        b = RunnerBoard(cfg(runners_hours=24, runners_enter_x=2, runners_stay_x=1.5, runners_max_drawdown=0.4, runners_max=20), db, mk)
        ch = lambda m5, h1: {'m5': m5, 'h1': h1}
        mk.mk = {'CEPH': {'mc_usd': 46_400, 'change_pct': ch(-18.4, 84.3), 'dex': 'pumpswap', 'on_curve': False},
                 'FLAT': {'mc_usd': 5_200, 'change_pct': ch(1, 2)},
                 'FALL': {'mc_usd': 15_000, 'change_pct': ch(-2, -30)},        # 3x but falling over the hour: does not join
                 'OLD': {'mc_usd': 90_000, 'change_pct': ch(5, 50)}}
        items = asyncio.run(b.update(now))
        self.assertEqual([i['mint'] for i in items], ['CEPH'])
        self.assertAlmostEqual(items[0]['x'], 46_400 / 5_800, places=2); self.assertEqual(items[0]['dex'], 'pumpswap')
        # pulls back 30% from its best: still on the board (limit 40%)
        mk.mk['CEPH'] = {'mc_usd': 32_000, 'change_pct': ch(-10, 20)}
        self.assertEqual([i['mint'] for i in asyncio.run(b.update(now + 60))], ['CEPH'])
        # DexScreener has nothing this minute: kept, not dropped
        mk.mk.pop('CEPH')
        asyncio.run(b.update(now + 120)); self.assertIn('CEPH', b.members)
        # falls 45% from its best of 8x: leaves
        mk.mk['CEPH'] = {'mc_usd': 25_000, 'change_pct': ch(-20, -5)}
        self.assertEqual(asyncio.run(b.update(now + 180)), [])
        self.assertEqual(b.state()['rules']['max_drawdown_pct'], 40)


if __name__ == '__main__':
    unittest.main()
