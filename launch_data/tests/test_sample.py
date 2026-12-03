import os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from launch_risk import survival as S
from launch_risk.sample import make_sample
from test_survival import write_backup


class Sample(unittest.TestCase):
    def test_sample_scans_like_the_full_backup(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as out:
            sniped, clean, old = write_backup(d)
            pick = make_sample(d, '2026-11-10', 2, 1, out, log=lambda *a: None)
            self.assertEqual(len(pick), 2)
            full = S.scan([os.path.join(d, f) for f in os.listdir(d)], log=lambda *a: None)
            small = S.scan([os.path.join(out, f) for f in os.listdir(out)], log=lambda *a: None)
            self.assertEqual(set(small), pick)
            for m in pick: self.assertEqual(small[m], full[m])           # same bucket, times, creator, pool
            again = make_sample(d, '2026-11-10', 2, 1, tempfile.mkdtemp(), log=lambda *a: None)
            self.assertEqual(again, pick)                                 # same seed, same tokens

    def test_keeps_only_what_scan_reads(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as out:
            write_backup(d); make_sample(d, '2026-11-10', 9, 1, out, log=lambda *a: None)
            import gzip
            kinds = {l[2] for f in os.listdir(out) for l in gzip.open(os.path.join(out, f), 'rt')}
            self.assertLessEqual(kinds, {'C', 'T', 'M', 'W'})


if __name__ == '__main__':
    unittest.main()
