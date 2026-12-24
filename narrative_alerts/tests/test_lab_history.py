"""Lab on the recorder history: streams the hourly files, replays each coin once, skips what is already done."""
import glob, os, sqlite3, tempfile, unittest
from narrative_alerts import lab, lab_history

SAMPLE = os.path.join(os.path.dirname(__file__), '..', '..', 'launch_data', 'sample_data')


class TradeOfTest(unittest.TestCase):
    def test_sol_curve_only(self):
        sol = ['T', 1.0, 5, 'M', 1, 10**9, 10**12, 'W', 1, 42928792413, 749846414591535, 12928792413, 469946414591535, 's']
        other = ['T', 1.0, 5, 'M', 1, 10**9, 10**12, 'W', 1, 20996325276, 1051476969127835, 534899812, 771576969127835, 's']
        t = lab_history.trade_of(sol)
        self.assertAlmostEqual(t[6] * 1e9, 57.25, places=1)          # market cap in SOL
        self.assertIsNone(lab_history.trade_of(other))


@unittest.skipUnless(glob.glob(os.path.join(SAMPLE, '*.jsonl.gz')), 'sample data not present')
class RunTest(unittest.TestCase):
    def test_run_and_resume(self):
        path = os.path.join(tempfile.mkdtemp(), 'h.sqlite'); files = glob.glob(os.path.join(SAMPLE, '*.jsonl.gz'))
        n = lab_history.run(files, lab_history.Out(path), {}, lab.Costs(), fixed_sol=140, log=lambda s: None)
        self.assertGreater(n['traded'], 0)
        rows = sqlite3.connect(path).execute('SELECT COUNT(*) FROM lab_trades').fetchone()[0]
        self.assertEqual(rows, n['traded'])
        again = lab_history.run(files, lab_history.Out(path), {}, lab.Costs(), fixed_sol=140, log=lambda s: None)
        self.assertEqual(again['replayed'], 0); self.assertGreater(again['skipped_done'], 0)


if __name__ == '__main__':
    unittest.main()
