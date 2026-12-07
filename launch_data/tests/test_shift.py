import gzip, json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from launch_risk import shift as SH, survival as S
from test_survival import trade, T0, DEV, SNIPER, B


def C(t, slot, mint): return ['C', t, slot, mint, 'curve', DEV, DEV, 'N', 'S', 'uri', 'sig']


def write(d, rows, name='2026-11-10_05.jsonl.gz'):
    with gzip.open(os.path.join(d, name), 'wt') as f:
        for r in rows: f.write(json.dumps(r) + '\n')


class Shift(unittest.TestCase):
    def rows(self):
        b0, b1, late, other, quiet = ('M%d' % i * 4 for i in range(5))
        return [C(T0, 100, b0), trade(T0 + .1, 100, b0, True, 30_000_000, DEV), trade(T0 + .1, 100, b0, True, 200_000_000, SNIPER),
                C(T0 + 5, 200, b1), trade(T0 + 5.5, 201, b1, True, 200_000_000, SNIPER),            # nobody in block 0, 20% in block 1
                C(T0 + 9, 300, late), trade(T0 + 9.1, 300, late, True, 10_000_000, DEV), trade(T0 + 10.5, 304, late, True, 60_000_000, B),
                C(T0 + 12, 400, other), trade(T0 + 12.1, 400, other, True, 200_000_000, SNIPER, vsol=50.0, rsol=1.0),  # not a SOL curve
                C(T0 + 13, 450, 'MIX' * 10), trade(T0 + 13.1, 450, 'MIX' * 10, True, 200_000_000, SNIPER),
                trade(T0 + 60, 900, 'MIX' * 10, True, 1_000_000, B, vsol=35.0, rsol=0.5),      # later trades show another curve
                C(T0 + 14, 500, quiet),                                                              # never traded
                ['P', T0 + 2000, 72.0]], (b0, b1, late, other, quiet)

    def test_windows_from_the_exact_creation_slot(self):
        with tempfile.TemporaryDirectory() as d:
            rows, _ = self.rows(); write(d, rows)
            days = SH.scan_days([os.path.join(d, f) for f in os.listdir(d)], log=lambda *a: None)
            s = SH.summary(days['2026-11-10'])
            self.assertEqual((s['launches'], s['sol_curves'], s['not_sol'], s['no_trades']), (6, 3, 2, 1))
            self.assertEqual(s['block0']['heavy_15_pct'], 33.3)            # only the first token
            self.assertEqual(s['blocks1_2']['heavy_15_pct'], 33.3)         # the one that moved to block 1
            self.assertEqual(s['blocks3_5']['any_pct'], 33.3)              # 6% at slot +4
            self.assertEqual(s['blocks0_5']['heavy_15_pct'], 66.7)
            self.assertEqual(s['block0_empty_but_bought_in_blocks1_2_pct'], 33.3)
            self.assertEqual(s['dev_block0']['any_pct'], 66.7)            # the creator's own block-0 buys: 3% and 1%, never counted as sniping
            self.assertEqual(s['dev_block0']['heavy_15_pct'], 0.0)
            self.assertEqual(s['dev_block0']['avg_share_pct'], 1.33)

    def test_unreadable_lines_are_skipped_and_counted(self):
        with tempfile.TemporaryDirectory() as d:
            rows, _ = self.rows()
            bad = ['["T", %.1f, 101, "M0M0M0M0", tru' % (T0 + 1),                # cut in the middle, token still open
                   '["C", %.1f]' % (T0 + 2),                                      # missing fields
                   '["T", %.1f, 201, "M1M1M1M1", 1, null, null, null, 0, null, 0, null, 0, "s"]' % (T0 + 6),   # wrong types
                   'not json at all']                                             # not a C/T/P/M/W line: never read
            with gzip.open(os.path.join(d, '2026-11-10_05.jsonl.gz'), 'wt') as f:
                for r in rows[:-1]: f.write(json.dumps(r) + '\n')
                for b in bad: f.write(b + '\n')
                f.write(json.dumps(rows[-1]) + '\n')
            SH.BAD_LINES.clear(); logs = []
            days = SH.scan_days([os.path.join(d, f) for f in os.listdir(d)], log=logs.append)
            self.assertEqual(SH.summary(days['2026-11-10'])['sol_curves'], 3)   # same result as without the bad lines
            self.assertEqual(SH.BAD_LINES, {'2026-11-10_05.jsonl.gz': 3})       # 'not json' is not a C/T/P/M/W line: never read
            self.assertTrue(any('skipping unreadable lines in 2026-11-10_05' in x for x in logs))
            with tempfile.TemporaryDirectory() as out:
                rep = SH.update(d, out, log=lambda *a: None)
                self.assertEqual(rep['unreadable_lines_skipped'], {'2026-11-10_05.jsonl.gz': 3})

    def test_block0_watch_rule_would_hide_the_move(self):
        """Why this module exists: the first-trade rule calls a lone block-1 sniper 'block 0'."""
        rows, (b0, b1, *_ ) = self.rows()
        tr = [S.trade_from_event(r) for r in rows if r[0] == 'T' and r[3] == b1]
        self.assertEqual(S.bucket_of(T0 + 5, tr, DEV)[0], '15%+')

    def test_update_caches_days_and_redoes_only_recent(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as out:
            rows, _ = self.rows()
            for day in ('2026-11-09', '2026-11-10', '2026-11-11', '2026-11-12'):
                shift_t = (int(day[-2:]) - 10) * 86400
                write(d, [[r[0], r[1] + shift_t] + r[2:] for r in rows], f'{day}_05.jsonl.gz')
            rep = SH.update(d, out, log=lambda *a: None)
            self.assertEqual(sorted(rep['days']), ['2026-11-10', '2026-11-11', '2026-11-12'])   # first day is partial: left out
            calls = []
            orig = SH.scan_days
            SH.scan_days = lambda files, log=print: (calls.append(sorted(os.path.basename(f) for f in files)), orig(files, log))[1]
            try: rep2 = SH.update(d, out, log=lambda *a: None)
            finally: SH.scan_days = orig
            self.assertEqual(calls, [['2026-11-11_05.jsonl.gz', '2026-11-12_05.jsonl.gz']])
            self.assertEqual(rep2['days'], rep['days'])
            with open(os.path.join(out, 'shift.json')) as f: old = json.load(f)
            old['version'] = 1                                                  # cache written before dev_block0 existed
            with open(os.path.join(out, 'shift.json'), 'w') as f: json.dump(old, f)
            calls.clear(); SH.scan_days = lambda files, log=print: (calls.append(len(files)), orig(files, log))[1]
            try: rep3 = SH.update(d, out, log=lambda *a: None)
            finally: SH.scan_days = orig
            self.assertEqual(calls, [4])                                        # older cache: every day re-read
            self.assertEqual(rep3['version'], SH.VERSION); self.assertEqual(rep3['days'], rep['days'])


    def test_page_section(self):
        from launch_risk.survival_page import survival_html
        from test_survival import synthetic_report
        r = synthetic_report()
        self.assertNotIn('did sniping move', survival_html(r))                 # no shift data yet: no section
        day = lambda h0, h1, n=1000: {'sol_curves': n, 'block0': {'heavy_15_pct': h0}, 'blocks1_2': {'heavy_15_pct': h1},
                                      'blocks3_5': {'heavy_15_pct': 1.0}, 'blocks0_5': {'heavy_15_pct': h0 + h1},
                                      'block0_empty_but_bought_in_blocks1_2_pct': h1}
        r['shift'] = {'fee_day': '2026-12-04', 'days': {'2026-12-02': day(20.0, 1.0), '2026-12-03': day(22.0, 1.0, 3000),
                                                         '2026-12-04': day(10.0, 12.0)}}
        h = survival_html(r)
        self.assertIn('did sniping move to block 1?', h); self.assertIn('Dec 4 (1% from 21:09)', h)
        self.assertIn('Dec 4, 21:09 UTC at 1%', h); self.assertIn('Dec 4 is a mixed day', h); self.assertIn('No full day with the fee yet', h)
        self.assertIn('<th>Week before</th><td>4,000</td><td>21.5%</td><td>1%</td>', h); self.assertIn('<th>Dev B0</th>', h)
        r['shift']['days']['2026-12-05'] = dict(day(9.0, 13.0), dev_block0={'heavy_15_pct': 4.0})
        h = survival_html(r); self.assertIn('Dec 5 (fee 1%)', h); self.assertIn('<td>4%</td></tr>', h); self.assertNotIn('No full day', h)
        r.pop('fee_steps'); h = survival_html(r); self.assertIn('Dec 4 (fee)', h)    # older report without fee steps still renders
        self.assertIn('no CoinGecko data in this table', h)

    def test_fee_start_is_the_exact_time(self):
        import calendar
        self.assertEqual(S.FEE_TS, calendar.timegm((2026, 12, 4, 21, 9, 0)))   # pump.fun's post: 5:09 p.m. Atlantic time
        self.assertEqual(S.FEE_STEPS[0][0], '2026-12-04T21:09Z')


if __name__ == '__main__':
    unittest.main()
