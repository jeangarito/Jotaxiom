"""Strategy lab: every strategy replayed on each coin with real costs; walk-forward report; fake $100 wallets."""
import asyncio, os, tempfile, time, unittest
from tests.helpers import cfg
from tests.test_scanner import tr, launch, climb
from narrative_alerts import lab
from narrative_alerts.db import DB


def runner():
    return (launch() + climb() + [tr(110 + 5 * k, 'C%d' % k, 'buy', 1.0, 1.1e-7 + 0.05e-7 * k) for k in range(6)]
            + [tr(200, 'B0', 'sell', 3.0, 1.25e-7), tr(260, 'B1', 'sell', 3.0, 1.15e-7), tr(4000, 'B2', 'sell', 1.0, 1e-7)])


class LabTest(unittest.TestCase):
    def test_user_rules_and_grid_trade_the_runner(self):
        r = lab.replay(runner(), 0, 60, lab.Costs())
        self.assertIn('user', r)
        self.assertGreater(r['user'][2], 0)                     # the user's rules made money on this climb
        self.assertGreater(len(r), 10)

    def test_costs_are_paid(self):
        cheap = lab.replay(runner(), 0, 60, lab.Costs(pump_fee_pct=0, app_fee_pct=0, tx_sol=0))['user'][2]
        real = lab.replay(runner(), 0, 60, lab.Costs())['user'][2]
        self.assertLess(real, cheap - 4)                        # ~4.5% round trip in fees

    def test_coin_under_every_line_is_skipped(self):
        self.assertEqual(lab.replay(launch(), 0, 60, lab.Costs()), {})

    def test_walk_forward_and_wallets(self):
        day = 86400
        rows = []
        for k in range(80):
            good = {'user': [k * 3600, k * 3600 + 600, -20.0, -0.03, 0.17], 'A': [k * 3600, k * 3600 + 600, 30.0 if k < 40 else -10.0, 0, 0.17],
                    'B': [k * 3600, k * 3600 + 600, 5.0, 0, 0.17]}
            rows.append({'t': k * 3600, 'v': good})
        rep = lab.report(rows, min_n=10)
        self.assertEqual(rep['pick'], 'A')                     # best while learning
        self.assertLess(rep['top_train'][0]['test']['avg_pct'], 0)   # ...and it does not hold on the unseen days
        self.assertEqual(rep['wallets']['user']['taken'], 40)
        self.assertAlmostEqual(rep['wallets']['user']['final_usd'], 100 - 40 * 2.0, places=1)
        self.assertIn('fake $100 wallet', lab.format_report(rep))

    def test_wallet_skips_when_cash_is_tied_up(self):
        trades = [[k, 1000, 0.0, 0, 0] for k in range(12)]     # 12 overlapping trades of $10 from $100
        w = lab.wallet(trades, 100, 10, None)
        self.assertEqual((w['taken'], w['skipped']), (10, 2))

    def test_paper_step_stores_results(self):
        from tests.helpers import FakeStore
        db = DB(os.path.join(tempfile.mkdtemp(), 'l.sqlite'))
        now = time.time(); t0 = now - 3 * 3600
        L = [dict(x, t=x['t'] + t0) for x in runner()]
        st = FakeStore({'M': t0}, {'M': L}, {})
        p = lab.LabPaper(cfg(), st, db); p.started_t = t0 - 1
        self.assertEqual(asyncio.run(p.step(now, 60)), 1)
        rows = db.lab_trades(0)
        self.assertEqual(rows[0]['mint'], 'M'); self.assertIn('user', rows[0]['v'])
        self.assertEqual(asyncio.run(p.step(now, 60)), 0)       # once per coin


if __name__ == '__main__':
    unittest.main()
