"""Shadow paper trading: simulated exits on recorded curve trades, late fills, fees, own price impact; stored once per Hot entry."""
import asyncio, os, tempfile, time, unittest
from fastapi.testclient import TestClient
from tests.helpers import cfg, FakeStore
from tests.test_hot import buying
from tests.test_hot_calls import FakeMarket
from tests.test_engine_app import FakeNotifier, FakeJudge, FakeX
from narrative_alerts import shadow
from narrative_alerts.app import create_app
from narrative_alerts.db import DB
from narrative_alerts.engine import Engine
from narrative_alerts.hot import HotBoard

P0 = 3e-8      # ~32 SOL market cap, a fresh pump.fun curve


def tr(t, price, side='buy'):
    return {'t': t, 'slot': int(t), 'wallet': 'W', 'side': side, 'sol': 1, 'tokens': 1, 'price': price}


def path(points, t0=1000.0):
    """[(seconds after entry, price x)] -> trades, with one trade before the entry."""
    return [tr(t0 - 5, P0)] + [tr(t0 + s, P0 * x) for s, x in points]


class SimulateTest(unittest.TestCase):
    def test_take_profit_fills_late_and_pays_fees(self):
        # 1.6x at 60 s, then 1.4x one second later: the sale fills 2 s after the signal, at 1.4x, not at the 1.5x target
        r = shadow.simulate(path([(30, 1.2), (60, 1.6), (61, 1.4), (900, 3.0)]), 1000.0, size_sol=0.5)
        tp = r['tp50_sl20']
        self.assertEqual(tp['exit'], 'take_profit'); self.assertEqual(tp['exit_x'], 1.4)
        self.assertLess(tp['ret_pct'], 40)          # 1.4x minus fees both ways and our own price impact
        self.assertGreater(tp['ret_pct'], 30)
        self.assertEqual(r['tp100_sl30']['exit'], 'take_profit')          # 3x at 900 s
        self.assertEqual(r['hold_1h']['exit'], 'end_of_hour'); self.assertEqual(r['hold_1h']['exit_x'], 3.0)

    def test_dump_stop_fills_below_the_stop(self):
        r = shadow.simulate(path([(20, 0.75), (21, 0.4), (3000, 0.2)]), 1000.0)
        sl = r['tp50_sl20']
        self.assertEqual(sl['exit'], 'stop_loss'); self.assertEqual(sl['exit_x'], 0.4)    # the dump kept going while we reacted
        self.assertLess(sl['ret_pct'], -55)
        self.assertEqual(r['trail30']['exit'], 'stop_loss')
        self.assertLess(r['hold_1h']['ret_pct'], -75)

    def test_flat_coin_loses_the_fees(self):
        # 2.5% fees both ways + 0.2% network + ~3% own impact of 0.5 SOL on a 30 SOL curve
        r = shadow.simulate(path([(100, 1.0), (3500, 1.0)]), 1000.0)
        self.assertTrue(all(-7 < r[s]['ret_pct'] < -4 for s in shadow.STRATEGIES))

    def test_trailing_stop(self):
        r = shadow.simulate(path([(60, 2.0), (120, 1.3), (125, 1.3)]), 1000.0)
        self.assertEqual(r['trail30']['exit'], 'trailing'); self.assertEqual(r['trail30']['exit_x'], 1.3)

    def test_migration_sells_at_the_last_curve_price(self):
        r = shadow.simulate(path([(60, 1.3), (300, 1.45)]), 1000.0, migrated_t=1400.0)
        self.assertEqual(r['tp50_sl20']['exit'], 'migrated'); self.assertEqual(r['tp50_sl20']['exit_x'], 1.45)

    def test_no_recording_of_the_entry(self):
        self.assertIsNone(shadow.simulate([tr(1100, P0)], 1000.0))            # first trade after the entry (restart)
        self.assertIsNone(shadow.simulate([], 1000.0))

    def test_impossible_prices_and_quote_coins_are_not_simulated(self):
        self.assertIsNone(shadow.simulate(path([(60, 30.0)]), 1000.0))         # 900 SOL market cap: not the SOL curve
        q = path([(60, 1.2)]); q[1]['q'] = 'USDC'
        self.assertIsNone(shadow.simulate(q, 1000.0))
        good = shadow.simulate(path([(60, 2.2)]), 1000.0)
        bad = {**good, 'hold_1h': {**good['hold_1h'], 'exit_x': 500.0, 'ret_pct': 49000.0, 'pnl_sol': 245.0}}   # stored before the check
        rep = shadow.report([{'groups': ['all'], 'results': good}, {'groups': ['all'], 'results': bad}])
        self.assertEqual((rep['trades_simulated'], rep['left_out_bad_prices']), (1, 1))
        self.assertIn('left out, impossible curve prices: 1', shadow.format_table(rep))

    def test_groups_and_report(self):
        self.assertEqual(shadow.groups_of(False, {'fails': ['bundled_launch'], 'buyers': 45, 'net_buy_sol': 20}),
                         ['all', 'unsafe', 'bundled', 'buyers_40', 'net_15sol'])
        rows = [{'groups': ['all', 'safe'], 'results': shadow.simulate(path([(60, 2.2)]), 1000.0)},
                {'groups': ['all', 'unsafe'], 'results': shadow.simulate(path([(20, 0.5)]), 1000.0)}]
        t = {(r['group'], r['strategy']): r for r in shadow.report(rows)['table']}
        self.assertEqual(t[('all', 'tp100_sl30')]['trades'], 2); self.assertEqual(t[('all', 'tp100_sl30')]['win_pct'], 50.0)
        self.assertGreater(t[('safe', 'tp100_sl30')]['total_pnl_sol'], 0); self.assertLess(t[('unsafe', 'hold_1h')]['avg_ret_pct'], 0)
        self.assertIn('tp100_sl30', shadow.format_table(shadow.report(rows)))


class EngineShadowTest(unittest.TestCase):
    def test_recorded_once_when_the_hour_is_over(self):
        now = time.time() - 4000
        trades = {'papita': buying(now - 120, 30)}
        store = FakeStore({'papita': now - 800}, trades, {'papita': {'symbol': 'PAPITA', 'creator': 'DEV'}})
        db = DB(os.path.join(tempfile.mkdtemp(), 'sh.sqlite'))
        HotBoard(cfg(hot_enter_buyers=12, hot_enter_net_sol=3), store, db).update(now)
        p = trades['papita'][-1]['price']
        trades['papita'] += [tr(now + 600, p * 2.1), tr(now + 3000, p * 1.1, 'sell')]
        e = Engine(cfg(shadow=True), store, db, None, FakeX(), FakeJudge(50), FakeNotifier(), FakeMarket({}))
        asyncio.run(e.update_hot_outcomes(time.time()))
        asyncio.run(e.update_hot_outcomes(time.time()))               # already final: not simulated again
        rows = db.shadow_trades(0)
        self.assertEqual(len(rows), 1); self.assertIn('safe', rows[0]['groups'])
        self.assertEqual(rows[0]['results']['tp100_sl30']['exit'], 'take_profit')
        c = TestClient(create_app(cfg(admin_token='s3cret'), db))
        self.assertEqual(c.get('/api/shadow').status_code, 401)
        j = c.get('/api/shadow', headers={'x-access-key': 's3cret'}).json()
        self.assertEqual(j['trades_simulated'], 1)

    def test_entry_still_open_is_not_simulated(self):
        now = time.time() - 600
        trades = {'papita': buying(now - 120, 30)}
        store = FakeStore({'papita': now - 800}, trades, {'papita': {'symbol': 'PAPITA', 'creator': 'DEV'}})
        db = DB(os.path.join(tempfile.mkdtemp(), 'sh2.sqlite'))
        HotBoard(cfg(hot_enter_buyers=12, hot_enter_net_sol=3), store, db).update(now)
        e = Engine(cfg(shadow=True), store, db, None, FakeX(), FakeJudge(50), FakeNotifier(), FakeMarket({}))
        asyncio.run(e.update_hot_outcomes(time.time()))
        self.assertEqual(db.shadow_trades(0), [])


if __name__ == '__main__':
    unittest.main()
