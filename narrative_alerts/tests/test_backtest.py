import gzip, json, os, sqlite3, tempfile, unittest

from narrative_alerts import backtest as bt
from narrative_alerts.db import DB

P0 = 30 / 1_073_000_000


def curve(t0, xs, dt=10):
    return [{'t': t0 + i * dt, 'price': P0 * x} for i, x in enumerate(xs)]


class SimulateTest(unittest.TestCase):
    def test_stop_lock_and_gap(self):
        L = curve(1000, [1, 1, 0.95, 0.85, 0.5])
        self.assertEqual(bt.simulate(L, 1000, 0.10, True)['reason'], 'stop_loss')
        self.assertEqual(bt.simulate(L, 1000, 0.30, True)['reason'], 'stop_loss')
        up = curve(1000, [1, 1, 2.5, 1.6, 1.4])
        r = bt.simulate(up, 1000, 0.30, True)
        self.assertEqual(r['reason'], 'locked_profit'); self.assertGreater(r['pnl_sol'], 0)
        dump = curve(1000, [1, 1, 2.65, 0.58])
        self.assertEqual(bt.simulate(dump, 1000, 0.30, True)['reason'], 'lock_gapped')
        self.assertEqual(bt.simulate(curve(1000, [1, 1, 1.2]), 1000, None, False)['reason'], 'horizon')
        self.assertEqual(bt.simulate(curve(1000, [1, 1, 3, 4]), 1000, None, False, migrated_t=1025)['reason'], 'migrated')
        self.assertIsNone(bt.simulate([], 1000, 0.1, True))

    def test_costs_make_a_flat_trade_lose(self):
        r = bt.simulate(curve(1000, [1, 1, 1, 1]), 1000, None, False)
        self.assertLess(r['pnl_sol'], -0.05)


class EndToEndTest(unittest.TestCase):
    def test_reads_db_and_recorder_files(self):
        d = tempfile.mkdtemp(); path = os.path.join(d, 'a.sqlite'); db = DB(path)
        db.add_mc_alert({'mint': 'GOOD', 'symbol': 'G', 't': 1000, 'risk': 'healthy'})
        db.add_mc_alert({'mint': 'GREY', 'symbol': 'Y', 't': 1000, 'risk': 'healthy'})
        db.add_eval({'mint': 'GOOD', 'symbol': 'G', 'evaluated_t': 990, 'status': 'rated', 'tier': 'low', 'safety_passed': True, 'data': {}})
        db.add_eval({'mint': 'GREY', 'symbol': 'Y', 'evaluated_t': 990, 'status': 'no_x_link', 'safety_passed': True, 'data': {}})
        rec = os.path.join(d, 'rec'); os.makedirs(rec)
        with gzip.open(os.path.join(rec, 'ops_2026-12-30_00.jsonl.gz'), 'wt') as f:
            for m in ('GOOD', 'GREY'):
                for i, x in enumerate([1, 1, 2.5, 1.4]):
                    vt = 1_073_000_000 / x
                    f.write(json.dumps(['T', 1000 + i * 10, 1, m, 1, 0, 0, 'w', 0, 30e9, vt * 1e6, 0, 0, 's']) + '\n')
        alerts, runners = bt.load_alerts(path, 0, 2000)
        self.assertEqual({a['mint']: a['status'] for a in alerts}, {'GOOD': 'rated', 'GREY': 'no_x_link'})
        trades, mig, other, n = bt.load_trades(rec, {'GOOD', 'GREY'}, 0, 1e10)
        out = bt.run(alerts, runners, trades, mig, other)
        self.assertEqual(out['coverage']['priced'], 2)
        live = [r for r in out['rows'] if r['entry'] == 'alert' and r['filter'] == 'healthy, not grey (live rule)' and r['stop'] == '-10%' and r['lock']][0]
        allr = [r for r in out['rows'] if r['entry'] == 'alert' and r['filter'] == 'all alerts' and r['stop'] == '-10%' and r['lock']][0]
        self.assertEqual((live['trades'], allr['trades']), (1, 2))
        self.assertIn('pnl SOL', bt.table(out, top=3))
