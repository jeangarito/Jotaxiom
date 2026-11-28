import csv, gzip, json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from launch_risk.dataset import Dataset
from launch_risk.report import report, funders_block
from launch_risk.features import features

COLS = 'tipo,t_recv,t_bloque,slot,mint,lado,sol,tokens,wallet,vsol,vtok,rsol,rtok'.split(',')
M = 'TestMint' + 'x' * 36


def row(tipo, t, slot='', lado='', sol='', tokens='', wallet='', vsol='', vtok='', mint=M, rsol=None):
    rs = rsol if rsol is not None else (float(vsol) - 30 if vsol != '' else '')
    return dict(zip(COLS, [tipo, t, '', slot, mint, lado, sol, tokens, wallet, vsol, vtok, rs, '']))


class T(unittest.TestCase):
    def setUp(self):
        self.p = os.path.join(tempfile.mkdtemp(), 'ops.csv.gz')
        rows = [row('C', 1000), row('T', 1000, 10, 1, 1.0, 30_000_000, 'DEV', 31, 1.04e9), row('T', 1000.4, 10, 1, 2.0, 60_000_000, 'BUNDLE1', 33, 0.98e9),
                row('T', 1000.8, 11, 1, 2.0, 55_000_000, 'BUNDLE2', 35, 0.92e9), row('T', 1100, 50, 0, 1.0, 30_000_000, 'DEV', 34, 0.95e9),
                row('T', 1250, 80, 1, 0.5, 14_000_000, 'LATE', 34.5, 0.94e9), row('M', 1400), row('G', 1200, wallet='desconexion', mint=''),
                row('C', 500, mint='OtherMint' + 'y' * 35), row('T', 500, 3, 1, 0.1, 3_000_000, 'DEV', 30.1, 1.07e9, mint='OtherMint' + 'y' * 35)]
        with gzip.open(self.p, 'wt', newline='') as f:
            w = csv.DictWriter(f, fieldnames=COLS); w.writeheader(); w.writerows(rows)

    def test_report_facts(self):
        ds = Dataset.load(self.p); r = report(ds, M, age=300, creators=ds.creators())
        L = r['launch']; self.assertEqual(L['creator'], 'DEV'); self.assertEqual(L['creator_sold_fraction'], 1.0)
        self.assertAlmostEqual(L['bundle_pct_supply'], 11.5); self.assertEqual(L['launch_block_buyers'], 2); self.assertEqual(L['creator_tokens_last_24h'], 1)
        self.assertEqual(r['holders']['unique_buyers'], 4); self.assertEqual(r['data_quality']['recorder_gaps_in_window'], 1)
        self.assertFalse(r['migration']['migrated']); self.assertTrue(report(ds, M, age=500)['migration']['migrated'])
        self.assertIn('vs_launch_price_pct', r['activity']); self.assertIn('not a prediction', r['disclaimer'])
        json.dumps(r)                                                            # serializable
        self.assertEqual(r['quote'], 'SOL')
        B = r['launch_block']; self.assertTrue(B['observed']); self.assertAlmostEqual(B['others_pct_supply'], 6.0); self.assertAlmostEqual(B['total_pct_supply'], 9.0)
        self.assertEqual(B['other_buyers'], 1); self.assertEqual(B['bucket'], '5-15%'); self.assertEqual(r['context']['this_token_bucket'], '5-15%')
        self.assertIn('2026-12-04', r['context']['how']); self.assertTrue(r['context']['applies'])

    def test_block0_not_observed_is_null(self):
        ds = Dataset.load(self.p); ds.created.pop(M)                         # creación no grabada (hueco)
        B = report(ds, M, age=300)['launch_block']
        self.assertFalse(B['observed']); self.assertIsNone(B['others_pct_supply']); self.assertIsNone(B['bucket'])
        self.assertIsNone(report(ds, M, age=300)['context']['this_token_bucket'])

    def test_block0_buckets(self):
        from launch_risk.features import block0_bucket
        self.assertEqual([block0_bucket(x) for x in (None, 0, 4.99, 5, 14.9, 15, 60)], [None, 'none', '0-5%', '5-15%', '5-15%', '15%+', '15%+'])

    def test_non_sol_curve(self):
        p = os.path.join(tempfile.mkdtemp(), 'o.csv')
        with open(p, 'w', newline='') as f:
            w = csv.DictWriter(f, fieldnames=COLS); w.writeheader()
            w.writerow(row('T', 1, 1, 1, 1.0, 1e6, 'X', 17.2, 1.06e9, rsol=0.19)); w.writerow(row('T', 2, 2, 1, 1.0, 1e6, 'Y', 18.2, 1.05e9, rsol=1.19))
        r = report(Dataset.load(p), M)
        self.assertTrue(r['quote'].startswith('not SOL'))
        self.assertFalse(r['context']['applies']); self.assertIsNone(r['context']['this_token_bucket']); self.assertIn('SOL curves', r['context']['why_not'])

    def test_unknown_and_bad_prices(self):
        ds = Dataset.load(self.p); self.assertIn('error', report(ds, 'nope'))
        self.assertIsNone(features([{'t': 1, 'slot': 1, 'wallet': 'a', 'side': 'buy', 'sol': 1, 'tokens': 1, 'price': 0}], 5))

    def test_funders(self):
        rows = [{'estado': 'ok', 'wallet': 'A', 'funder': 'F1', 'funder_tipo': ''}, {'estado': 'ok', 'wallet': 'B', 'funder': 'F1', 'funder_tipo': ''},
                {'estado': 'ok', 'wallet': 'C', 'funder': 'CEX', 'funder_tipo': 'exchange'}, {'estado': 'ok', 'wallet': 'D', 'funder': 'CEX', 'funder_tipo': 'exchange'},
                {'estado': 'activa', 'wallet': 'E', 'funder': '', 'wallet_tipo': 'rugger'}]
        b = funders_block(rows)
        self.assertEqual([x['funder'] for x in b['shared_funders']], ['F1']); self.assertEqual(b['buyers_from_shared_funders'], 2); self.assertEqual(b['flagged_identities'], ['rugger'])


if __name__ == '__main__':
    unittest.main()
