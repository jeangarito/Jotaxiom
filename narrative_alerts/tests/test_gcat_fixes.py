"""GCAT case: creator dump, bot activity, Hot board verdict kept, 'Still climbing' re-checked at alert time, honest footer."""
import asyncio, os, tempfile, time, unittest
from tests.helpers import cfg, organic_trades, FakeStore
from tests.test_runners import FakeMarket, rate
from tests.test_runner_alerts import FakeNotifier
from narrative_alerts import safety
from narrative_alerts.db import DB
from narrative_alerts.notify import runner_text
from narrative_alerts.runners import RunnerBoard


def dumped(t0):
    tr = organic_trades(t0)
    tr[0]['tokens'] = 285_000_000                 # creator bought 28.5% at launch
    p = tr[30]['price']
    tr.insert(31, {'t': t0 + 61, 'slot': 136, 'wallet': 'DEV', 'side': 'sell', 'sol': 9.0, 'tokens': 285_000_000, 'price': p})
    return tr


class DevDump(unittest.TestCase):
    def test_creator_dump_fails(self):
        t0 = time.time() - 300; r = safety.evaluate(dumped(t0), t0 + 260, 'DEV', cfg())
        codes = {f['code'] for f in r['fails']}
        self.assertIn('dev_dumped', codes)
        self.assertNotIn('dev_sold', {w['code'] for w in r['warnings']})
        self.assertEqual(r['metrics']['dev_dump']['buy_pct'], 28.5)

    def test_small_or_late_sell_is_not_a_dump(self):
        t0 = time.time() - 900
        small = organic_trades(t0); small.insert(5, {**small[0], 't': t0 + 9, 'side': 'sell'})       # 1.5% bought, all sold
        self.assertNotIn('dev_dumped', {f['code'] for f in safety.evaluate(small, t0 + 260, 'DEV', cfg())['fails']})
        late = dumped(t0); late[31]['t'] = t0 + 400                                                   # sold after 5 min
        late.sort(key=lambda x: x['t'])
        self.assertNotIn('dev_dumped', {f['code'] for f in safety.evaluate(late, t0 + 410, 'DEV', cfg())['fails']})

    def test_can_be_a_warning(self):
        t0 = time.time() - 300; r = safety.evaluate(dumped(t0), t0 + 260, 'DEV', cfg(dev_dump_block=False))
        self.assertNotIn('dev_dumped', {f['code'] for f in r['fails']})
        self.assertIn('dev_dumped', {w['code'] for w in r['warnings']})


class Bots(unittest.TestCase):
    def test_busy_wallets_and_dust_buys_warn(self):
        t0 = time.time() - 300; tr = organic_trades(t0)
        p = tr[-1]['price']
        for i in range(240):                       # one wallet: dust buys every half second; another flipping
            w = 'DUST' if i % 2 else 'FLIP'
            side = 'buy' if (w == 'DUST' or i % 4 == 0) else 'sell'
            sol = 0.001 if w == 'DUST' else 0.05
            tr.append({'t': t0 + 215 + i * 0.25, 'slot': 900 + i, 'wallet': w, 'side': side, 'sol': sol, 'tokens': sol / p, 'price': p})
        r = safety.evaluate(tr, t0 + 275, 'DEV', cfg())
        warns = {w['code'] for w in r['warnings']}
        self.assertTrue({'bot_wallets', 'dust_buys'} <= warns, warns)
        self.assertGreater(r['metrics']['volume_10m']['busy_wallet_share'], 0.5)

    def test_organic_has_no_bot_warnings(self):
        t0 = time.time() - 300; r = safety.evaluate(organic_trades(t0), t0 + 260, 'DEV', cfg())
        self.assertFalse({w['code'] for w in r['warnings']} & set(safety.BOT_WARNINGS))


def engine_for(db, trades, now):
    from narrative_alerts.engine import Engine
    e = Engine.__new__(Engine)
    e.cfg, e.db = cfg(runners_safety_fresh_s=600), db
    e.store = FakeStore(created={'M': trades[0]['t']}, trades={'M': trades}, meta={'M': {'creator': 'DEV', 'symbol': 'GCAT'}})
    return e


class Recheck(unittest.TestCase):
    def setUp(self):
        self.db = DB(os.path.join(tempfile.mkdtemp(), 'g.sqlite'))

    def test_hot_board_unsafe_is_kept(self):
        now = time.time(); tr = organic_trades(now - 300)
        self.db.add_hot_call({'mint': 'M', 'entered_t': now - 298, 'safe': False, 'data': {'fails': ['dev_holds_too_much', 'volume_from_few_wallets']}})
        s = engine_for(self.db, tr, now).recheck('M', now - 40)
        self.assertTrue(s['passed'])
        w = [x for x in s['warnings'] if x['code'] == 'hot_board_unsafe']
        self.assertEqual(len(w), 1); self.assertIn('dev holds too much', w[0]['detail'])

    def test_dev_dump_survives_restart(self):
        now = time.time(); tr = organic_trades(now - 300)
        self.db.add_eval({'mint': 'M', 'evaluated_t': now - 600, 'status': 'blocked', 'safety_passed': False,
                          'data': {'safety': {'fails': [{'code': 'dev_dumped', 'detail': 'the creator bought 15% and sold 100%'}], 'warnings': []}}})
        s = engine_for(self.db, tr, now).recheck('M', now - 40)
        w = [x for x in s['warnings'] if x['code'] == 'dev_dumped']
        self.assertEqual(len(w), 1); self.assertIn('earlier check', w[0]['detail'])
        self.assertIsNone(self.db.past_flag('OTHER', 'dev_dumped'))

    def test_fresh_flag(self):
        now = time.time(); tr = organic_trades(now - 300)      # last trade ~62 s ago
        e = engine_for(self.db, tr, now)
        self.assertTrue(e.recheck('M', now)['fresh'])
        self.assertFalse(e.recheck('M', now + 1200)['fresh'])
        self.assertIsNone(e.recheck('OTHER', now))

    def _board(self, recheck):
        now = time.time(); mk = FakeMarket(); n = FakeNotifier()
        c = cfg(runners_hours=24, runners_enter_x=2, runners_stay_x=1.5, runners_max_drawdown=0.4, runners_max=20)
        rate(self.db, 'M', 'GCAT', now - 3000, 100)
        b = RunnerBoard(c, self.db, mk, n, recheck=recheck); asyncio.run(b.update(now))
        mk.mk = {'M': {'mc_usd': 38_000, 'change_pct': {'h1': 300}, 'liquidity_usd': 20_000, 'dex': 'pumpswap', 'txns_h1': 200, 'pair_created_t': now - 7200}}
        asyncio.run(b.update(now + 60))
        return b, n, now

    def test_runner_held_when_recheck_fails(self):
        bad = lambda m, now: {'passed': False, 'fails': [{'code': 'dev_dumped'}], 'warnings': [], 'fresh': True}
        b, n, now = self._board(bad)
        self.assertEqual(n.sent, []); self.assertFalse(self.db.runner_alert_exists('M'))     # checked again next minute
        b.recheck = lambda m, now: {'passed': True, 'fails': [], 'warnings': [], 'fresh': True}
        asyncio.run(b.update(now + 120)); self.assertEqual(n.sent, ['M'])

    def test_runner_held_on_bot_warnings(self):
        bots = lambda m, now: {'passed': True, 'fails': [], 'warnings': [{'code': 'dust_buys'}], 'fresh': True}
        _b, n, _ = self._board(bots); self.assertEqual(n.sent, [])

    def test_rating_warnings_carried(self):
        b, n, now = self._board(lambda m, now: None)
        self.assertEqual(b.items[0]['safety_warnings'], [])

    def test_rating_bot_warnings_hold_when_no_recheck(self):
        """$PARTY: dust buys seen at the rating, coin no longer in memory (no re-check): the alert stays held."""
        now = time.time(); mk = FakeMarket(); n = FakeNotifier()
        self.db.add_eval({'mint': 'P', 'symbol': 'PARTY', 'name': 'Party', 'created_t': now - 3300, 'evaluated_t': now - 3000,
                          'status': 'rated', 'tier': 'low', 'score': 30, 'safety_passed': True, 'sol_usd': 50.0,
                          'data': {'safety': {'metrics': {'mc_sol': 100}, 'warnings': [{'code': 'launch_not_seen'}, {'code': 'dust_buys'}]}}})
        mk.mk = {'P': {'mc_usd': 38_000, 'change_pct': {'h1': 300}, 'liquidity_usd': 20_000, 'dex': 'pumpswap', 'txns_h1': 200, 'pair_created_t': now - 7200}}
        b = RunnerBoard(cfg(runners_hours=24, runners_enter_x=2, runners_stay_x=1.5, runners_max_drawdown=0.4, runners_max=20),
                        self.db, mk, n, recheck=lambda m, t: None)
        asyncio.run(b.update(now))
        self.assertEqual(n.sent, []); self.assertIn('dust_buys (seen when rated)', b.held['P'])

    def test_hold_survives_restart(self):
        """$TRUMPEDO: held for top10 by a re-check, then a restart emptied the trades (no re-check): still held."""
        bad = lambda m, now: {'passed': False, 'fails': [{'code': 'top10_concentration'}], 'warnings': [], 'fresh': True}
        b, n, now = self._board(bad)
        self.assertEqual(n.sent, [])
        b2 = RunnerBoard(b.cfg, self.db, b.market, n, recheck=lambda m, t: None)      # after the restart
        asyncio.run(b2.update(now + 120))
        self.assertEqual(n.sent, []); self.assertIn('top10_concentration (held before a restart)', b2.held['M'])
        b2.recheck = lambda m, t: {'passed': True, 'fails': [], 'warnings': [], 'fresh': True}     # passes again: released
        asyncio.run(b2.update(now + 180)); self.assertEqual(n.sent, ['M'])

    def test_runner_without_feed_data_still_alerts_but_says_so(self):
        _b, n, _ = self._board(lambda m, now: None); self.assertEqual(n.sent, ['M'])


class Footer(unittest.TestCase):
    def test_lines(self):
        i = {'mint': 'M1', 'symbol': 'GCAT', 'name': 'Google Cat', 'x': 4.7, 'mc_at_rating_usd': 8000, 'mc_usd': 38000, 'safe': True}
        self.assertIn('safety checked only when rated, not re-checked', runner_text(i, 'u'))
        self.assertIn('curve trades only', runner_text({**i, 'safety_rechecked': True, 'safety_fresh': False}, 'u'))
        self.assertIn('✅ safety re-checked at alert time', runner_text({**i, 'safety_rechecked': True, 'safety_fresh': True}, 'u'))
        self.assertNotIn('passed the safety checks when rated', runner_text(i, 'u'))

    def test_dev_dump_line(self):
        from narrative_alerts.discord import Discord
        i = {'mint': 'M1', 'symbol': 'GCAT', 'name': 'Google Cat', 'x': 4.7, 'mc_at_rating_usd': 8000, 'mc_usd': 38000, 'safe': True}
        self.assertNotIn('creator sold', runner_text(i, 'u'))
        d = {**i, 'safety_warnings': ['dev_sold', 'dev_dumped']}
        self.assertIn('The creator sold their whole launch buy', runner_text(d, 'u'))
        self.assertIn('The creator sold their whole launch buy', Discord(cfg(), None, None).runner_embed(d)['description'])


if __name__ == '__main__':
    unittest.main()
