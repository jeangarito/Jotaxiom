"""'Still climbing' alerts: once per token when it joins, only safe tokens with liquidity, never for tokens already on the board at start."""
import asyncio, os, tempfile, time, unittest
from tests.helpers import cfg
from tests.test_runners import FakeMarket, rate
from narrative_alerts.db import DB
from narrative_alerts.notify import runner_text
from narrative_alerts.runners import RunnerBoard


class FakeNotifier:
    def __init__(self): self.sent = []
    async def runner_alert(self, i): self.sent.append(i['mint']); return {}


class RunnerAlertTest(unittest.TestCase):
    def test_alert_once(self):
        now = time.time(); db = DB(os.path.join(tempfile.mkdtemp(), 'r.sqlite')); mk = FakeMarket(); n = FakeNotifier()
        c = cfg(runners_hours=24, runners_enter_x=2, runners_stay_x=1.5, runners_max_drawdown=0.4, runners_max=20)
        for m in ('OLD', 'NEW', 'THIN', 'BAD'):
            rate(db, m, m, now - 3000, 100)                 # $5k when rated
        db.add_eval({'mint': 'BAD', 'evaluated_t': now - 2900, 'status': 'rated', 'tier': 'low', 'safety_passed': False, 'sol_usd': 50.0,
                     'data': {'safety': {'metrics': {'mc_sol': 100}}}})
        up = lambda mc, liq=20_000: {'mc_usd': mc, 'change_pct': {'m5': 2, 'h1': 60}, 'liquidity_usd': liq, 'dex': 'pumpswap', 'txns_h1': 200, 'pair_created_t': now - 7200}
        db.add_runner_alert({'mint': 'OLD', 'x': 4}, now - 600, False)      # recorded without alert by an older version at a restart
        b = RunnerBoard(c, db, mk, n)
        mk.mk = {'OLD': up(20_000)}
        asyncio.run(b.update(now)); self.assertEqual(n.sent, ['OLD'])        # on the board at start: still alerted
        mk.mk.update(NEW=up(15_000), THIN=up(15_000, 900), BAD=up(15_000))
        asyncio.run(b.update(now + 60)); self.assertEqual(n.sent, ['OLD', 'NEW'])   # THIN: no liquidity, BAD: failed safety
        mk.mk.pop('NEW'); asyncio.run(b.update(now + 120))
        mk.mk['NEW'] = {'mc_usd': 6_000, 'change_pct': {'h1': -50}}; asyncio.run(b.update(now + 180))
        self.assertNotIn('NEW', b.members)
        mk.mk['NEW'] = up(30_000); asyncio.run(b.update(now + 240)); self.assertIn('NEW', b.members)
        self.assertEqual(n.sent, ['OLD', 'NEW'])                              # rejoining does not alert again
        b2 = RunnerBoard(c, db, mk, n); asyncio.run(b2.update(now + 300))
        self.assertEqual(n.sent, ['OLD', 'NEW'])                              # nor after a restart
        self.assertEqual({r['mint']: r['sent'] for r in db.runner_alerts(0)}, {'OLD': True, 'NEW': True})   # THIN, BAD not alerted

    def test_flat_hour_waits(self):
        """On the board at 4x but flat over the last hour: no alert yet; alerted once it really rises."""
        now = time.time(); db = DB(os.path.join(tempfile.mkdtemp(), 'r.sqlite')); mk = FakeMarket(); n = FakeNotifier()
        c = cfg(runners_hours=24, runners_enter_x=2, runners_stay_x=1.5, runners_max_drawdown=0.4, runners_max=20)
        rate(db, 'SOL', 'SOLAMAI', now - 3000, 100)
        b = RunnerBoard(c, db, mk, n); asyncio.run(b.update(now))
        mk.mk = {'SOL': {'mc_usd': 20_000, 'change_pct': {'h1': 1}, 'liquidity_usd': 9_500, 'txns_h1': 200, 'pair_created_t': now - 7200}}
        asyncio.run(b.update(now + 60)); self.assertIn('SOL', b.members); self.assertEqual(n.sent, [])
        mk.mk['SOL'] = {'mc_usd': 26_000, 'change_pct': {'h1': 25}, 'liquidity_usd': 9_500, 'txns_h1': 200, 'pair_created_t': now - 7200}
        asyncio.run(b.update(now + 120)); asyncio.run(b.update(now + 180)); self.assertEqual(n.sent, ['SOL'])

    def test_waits_after_migration_and_needs_trades(self):
        """Just migrated: no alert until the DEX pair is RUNNERS_ALERT_MIN_MINUTES_AFTER_MIGRATION old; too few trades: none;
        an absurd price with almost no trades never joins the board."""
        now = time.time(); db = DB(os.path.join(tempfile.mkdtemp(), 'r.sqlite')); mk = FakeMarket(); n = FakeNotifier()
        c = cfg(runners_hours=24, runners_enter_x=2, runners_stay_x=1.5, runners_max_drawdown=0.4, runners_max=20)
        for m in ('NEW', 'QUIET', 'JUNK'):
            rate(db, m, m, now - 3000, 100)
        b = RunnerBoard(c, db, mk, n); asyncio.run(b.update(now))
        row = lambda mc, created, tx=200: {'mc_usd': mc, 'change_pct': {'h1': 40}, 'liquidity_usd': 10_000, 'dex': 'pumpswap',
                                            'txns_h1': tx, 'pair_created_t': created}
        mk.mk = {'NEW': row(28_000, now - 120), 'QUIET': row(28_000, now - 7200, 5), 'JUNK': row(10**8, now - 7200, 1)}
        asyncio.run(b.update(now + 60)); self.assertEqual(n.sent, [])
        self.assertIn('NEW', b.members); self.assertNotIn('JUNK', b.members)
        asyncio.run(b.update(now + 3600)); self.assertEqual(n.sent, ['NEW'])     # an hour after migration, still rising

    def test_text(self):
        i = {'mint': 'M1', 'symbol': 'WEIGHTS', 'name': 'weights.sol', 'x': 2.4, 'mc_at_rating_usd': 2800, 'mc_usd': 6720, 'tier': 'very_bad',
             'change_pct': {'h1': 117, 'm5': 2}, 'dex': 'pumpswap', 'liquidity_usd': 38800, 'rated_t': 1000, 'alert_t': 1000 + 5 * 3600, 'safe': True}
        t = runner_text(i, 'https://pump.fun/coin/M1', 'jotax5')
        for s in ('STILL CLIMBING', '$WEIGHTS', '<b>2.4x</b> since the bot rated it 5.0 h ago', '$2.8k → $6.7k MC', '+117% 1h',
                  'Rated: Very bad narrative ·', 'See on pump', 'jotax5'):
            self.assertIn(s, t)
        self.assertNotIn('jotax5', runner_text({**i, 'launchpad': 'stonk'}, 'u', 'jotax5'))


if __name__ == '__main__':
    unittest.main()
