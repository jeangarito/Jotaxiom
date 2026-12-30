"""The Paper page: the scanner's fake wallet (start balance + each trade booked when it ends), only trades of the current size."""
import os, tempfile, time, unittest
from tests.helpers import cfg
from narrative_alerts import scanner
from narrative_alerts.db import DB


def trade(mint, t, ret, cost=2.0, hold=600):
    return {'mint': mint, 'entry_t': t, 'groups': ['all', 'sol'],
            'result': {'symbol': mint.upper(), 'entry_t': t, 'hold_s': hold, 'ret_pct': ret, 'pnl_sol': round(cost * ret / 100, 4),
                       'cost_sol': cost, 'entry_mc_usd': 6000, 'age_at_entry_s': 90, 'exits': ['sellers_half', 'sellers_rest'],
                       'peak_x': 1.3, 'added': False}}


class PaperPageTest(unittest.TestCase):
    def test_wallet_books_trades_when_they_end(self):
        now = time.time()
        rows = [trade('a', now - 3000, 50, hold=2000), trade('b', now - 2500, -20, hold=100), trade('old', now - 2800, 30, cost=1.0)]
        p = scanner.page(rows, 2.0, 20.0, 100.0)
        self.assertEqual(p['trades'], 2)                                  # the 1 SOL trade from an older size is left out
        self.assertEqual(p['balance_sol'], 20.6); self.assertEqual(p['pnl_usd'], 60.0)
        self.assertEqual([c[1] for c in p['curve']], [19.6, 20.6])        # b ended first (short hold)
        self.assertEqual((p['lowest_sol'], p['highest_sol']), (19.6, 20.6))
        self.assertEqual(p['items'][0]['mint'], 'a')                      # newest exit first
        self.assertEqual(p['best']['symbol'], 'A'); self.assertEqual(p['wins'], 1); self.assertIsNone(p['broke_t'])
        bust = scanner.page([trade(f'l{i}', now - 5000 + i * 100, -30) for i in range(40)], 2.0, 20.0, None)
        self.assertLess(bust['balance_sol'], 0); self.assertIsNotNone(bust['broke_t'])

    def test_whale_add_still_counts_and_empty_is_fine(self):
        self.assertEqual(scanner.page([trade('w', time.time(), 10, cost=2.5)], 2.0, 20, None)['trades'], 1)
        e = scanner.page([], 2.0, 20, None)
        self.assertEqual((e['trades'], e['balance_sol'], e['avg_ret_pct']), (0, 20, None))

    def test_real_costs_by_default(self):
        r = scanner.Rules(cfg())
        self.assertAlmostEqual(r.fee, 0.0225); self.assertAlmostEqual(r.tx_cost, 0.0042)

    def test_api(self):
        from fastapi.testclient import TestClient
        from narrative_alerts.app import create_app
        db = DB(os.path.join(tempfile.mkdtemp(), 'p.sqlite'))
        for r in [trade('a', time.time() - 3000, 50), trade('b', time.time() - 2000, -10)]:
            db.add_scan(r['mint'], r['entry_t'], r['groups'], r['result'])
        c = TestClient(create_app(cfg(admin_token='k', scan_size_sol=2.0), db))
        self.assertEqual(c.get('/api/scan/page').status_code, 401)
        j = c.get('/api/scan/page?hours=24', headers={'x-access-key': 'k'}).json()
        self.assertEqual((j['trades'], j['size_sol'], j['start_sol'], j['fee_pct']), (2, 2.0, 20, 2.25))


class ResetTest(unittest.TestCase):
    def test_since(self):
        self.assertEqual(scanner.since_t(''), 0.0)
        self.assertEqual(scanner.since_t('2026-12-29T13:45'), 1798551900.0)
        self.assertEqual(scanner.since_t('1798551900'), 1798551900.0)

    def test_api_counts_only_trades_after_the_reset(self):
        from fastapi.testclient import TestClient
        from narrative_alerts.app import create_app
        db = DB(os.path.join(tempfile.mkdtemp(), 'p.sqlite')); now = time.time()
        for r in [trade('old', now - 5000, 50), trade('new', now - 1000, -10)]:
            db.add_scan(r['mint'], r['entry_t'], r['groups'], r['result'])
        c = TestClient(create_app(cfg(admin_token='', scan_size_sol=2.0, scan_wallet_since=str(now - 2000)), db))
        j = c.get('/api/scan/page?hours=24').json()
        self.assertEqual([i['mint'] for i in j['items']], ['new']); self.assertEqual(j['balance_sol'], 19.8)


if __name__ == '__main__':
    unittest.main()
