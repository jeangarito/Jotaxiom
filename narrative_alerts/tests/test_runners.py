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

    def test_no_x_link_coins_join_unrated(self):
        """A coin that passed safety but had no X link (never rated, like $DMR) still joins, measured from that check."""
        from narrative_alerts.notify import runner_text
        now = time.time(); db = DB(os.path.join(tempfile.mkdtemp(), 'rx.sqlite')); mk = FakeMarket()
        db.add_eval({'mint': 'DMR', 'symbol': 'DMR', 'name': 'DeadManRolln', 'created_t': now - 3300, 'evaluated_t': now - 3000,
                     'status': 'no_x_link', 'safety_passed': True, 'sol_usd': 50.0, 'data': {'safety': {'metrics': {'mc_sol': 100}}}})
        db.add_eval({'mint': 'BLK', 'symbol': 'BLK', 'name': 'Blocked', 'created_t': now - 3300, 'evaluated_t': now - 3000,
                     'status': 'blocked', 'safety_passed': False, 'sol_usd': 50.0, 'data': {'safety': {'metrics': {'mc_sol': 100}}}})
        mk.mk = {'DMR': {'mc_usd': 1_200_000, 'change_pct': {'m5': 5, 'h1': 20}, 'dex': 'pumpswap', 'on_curve': False, 'txns_h1': 10_000},
                 'BLK': {'mc_usd': 900_000, 'change_pct': {'m5': 5, 'h1': 20}, 'txns_h1': 10_000}}
        c = dict(runners_hours=24, runners_enter_x=2, runners_stay_x=1.5, runners_max_drawdown=0.4, runners_max=20)
        items = asyncio.run(RunnerBoard(cfg(**c), db, mk).update(now))
        self.assertEqual([i['mint'] for i in items], ['DMR'])        # blocked coins never join
        i = items[0]; self.assertTrue(i['no_x_link']); self.assertIsNone(i['tier']); self.assertEqual(i['x'], 240.0)
        txt = runner_text({**i, 'alert_t': now}, 'https://pump.fun/coin/DMR')
        self.assertIn('since the bot scanned it', txt); self.assertIn('Not rated (no X link', txt)
        self.assertEqual(asyncio.run(RunnerBoard(cfg(runners_include_no_x=False, **c), db, mk).update(now)), [])

    def test_same_name_is_flagged(self):
        """Two coins with the same ticker (the real $DMR and a copy): both marked, so nobody buys the wrong contract."""
        from narrative_alerts.notify import runner_text
        from narrative_alerts.discord import Discord
        now = time.time(); db = DB(os.path.join(tempfile.mkdtemp(), 'rn.sqlite')); mk = FakeMarket()
        rate(db, 'REAL', 'DMR', now - 3000, 100); rate(db, 'COPY', 'dmr', now - 3500, 60); rate(db, 'SOLO', 'SOLO', now - 3000, 100)
        up = {'change_pct': {'m5': 5, 'h1': 20}, 'txns_h1': 500}
        mk.mk = {'REAL': {'mc_usd': 1_000_000, **up}, 'COPY': {'mc_usd': 30_000, **up}, 'SOLO': {'mc_usd': 20_000, **up}}
        b = RunnerBoard(cfg(runners_hours=24, runners_enter_x=2, runners_stay_x=1.5, runners_max_drawdown=0.4, runners_max=20), db, mk)
        items = {i['mint']: i for i in asyncio.run(b.update(now))}
        self.assertEqual((items['REAL']['same_name'], items['COPY']['same_name'], items['SOLO']['same_name']), (1, 1, 0))
        txt = runner_text({**items['COPY'], 'alert_t': now}, 'https://pump.fun/coin/COPY')
        self.assertIn('Same name as another coin', txt); self.assertIn('COPY', txt)
        self.assertNotIn('Same name', runner_text({**items['SOLO'], 'alert_t': now}, 'x'))
        self.assertIn('Same name', Discord(cfg(), None, None).runner_embed(items['REAL'])['description'])


if __name__ == '__main__':
    unittest.main()
