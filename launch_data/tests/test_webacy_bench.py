"""Webacy Benchmark on synthetic data: no network, no key."""
import json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from launch_risk import webacy, webacy_bench as wb
from launch_risk.survival import _day
from launch_risk.webacy_page import webacy_html, headline
from test_webacy import client, SAMPLE

T0 = 1764000000.0      # 2025-11-24, a migration time
NOW = T0 + 20 * 86400


def tokens(per_bucket=40):
    out = {}
    for b in wb.BUCKETS:
        for i in range(per_bucket):
            out[f'{b}-{i:03d}'] = {'migrated_t': T0, 'created_t': T0 - 600, 'creator': 'c', 'symbol': f'S{i}', 'bucket': b,
                                   'unknown_reason': None, 'curve': 'sol', 'pool_hint': None}
    out['unknown-1'] = dict(out['none-000'], bucket='unknown', unknown_reason='no_trades_20m')
    out['other-1'] = dict(out['none-000'], curve='other')
    return out


def lite(sp, bp):
    return {'status': 'ok', 'fetched': NOW, **webacy.summarize_trading_lite(dict(SAMPLE, SniperPercentageOnLaunch=sp, BundlerPercentageOnLaunch=bp))}


class Pick(unittest.TestCase):
    def test_stratified_seeded_and_skips_cached(self):
        tk = tokens(); p = wb.pick(tk, {}, 8)
        self.assertEqual(sorted(tk[m]['bucket'] for m in p), sorted(list(wb.BUCKETS) * 2))
        self.assertEqual(p, wb.pick(tk, {}, 8)); self.assertNotIn('unknown-1', p); self.assertNotIn('other-1', p)
        self.assertFalse(set(p) & set(wb.pick(tk, {m: {} for m in p}, 8)))

    def test_fetch_caches_and_stops_on_quota(self):
        tk = tokens()
        c, _, _ = client(SAMPLE, 404, (429, {'details': {'limitType': 'quota'}}), SAMPLE, per_second=0)
        cache = wb.fetch(tk, {}, c, 10, now=NOW, log=lambda *a: None)
        self.assertEqual(sorted(e['status'] for e in cache.values()), ['not_analyzed', 'ok'])   # stopped at the quota, 4th never asked
        self.assertEqual(c.calls, 3)


class Report(unittest.TestCase):
    def setUp(self):
        tk = tokens(); cg, wc = {}, {}
        for m, t in tk.items():
            if t['bucket'] not in wb.BUCKETS or t['curve'] != 'sol': continue
            i = int(m.split('-')[-1]); heavy = t['bucket'] == '15%+'
            alive = (i % 10 == 0) if heavy else (i % 2 == 0)                    # heavy: 10% alive on day 7, others: 50%
            cg[m] = {'status': 'ok', 'fetched': NOW, 'pool': {'address': 'p'}, 'daily_volume_usd': {_day(T0, 7): 5000.0 if alive else 10.0}}
            sp = {'none': 0, '0-5%': 2, '5-15%': 8, '15%+': 30}[t['bucket']]
            if t['bucket'] == '5-15%' and i < 10: sp = 20                         # Webacy calls 10 of these heavy
            wc[m] = lite(sp, 40 if heavy else 1)
        wc['none-039'] = {'status': 'not_analyzed', 'reason': 'token not found', 'fetched': NOW}
        self.tk, self.cg, self.wc = tk, cg, wc
        self.r = wb.bench_report(tk, cg, wc, now=NOW)

    def test_agreement(self):
        ag = self.r['agreement']
        self.assertEqual(self.r['counts']['analyzed'], 159); self.assertEqual(self.r['counts']['not_analyzed'], 1)
        self.assertEqual(ag['confusion_ours_vs_webacy']['5-15%']['15%+'], 10)
        self.assertEqual(ag['same_bucket_pct'], round(100 * 149 / 159, 1))
        self.assertEqual(ag['heavy_15'], {'both': 40, 'only_webacy': 10, 'only_ours': 0, 'webacy_catches_pct_of_ours': 100.0, 'ours_among_webacy_pct': 80.0})

    def test_survival_signal(self):
        h = self.r['heavy_vs_rest_day7']['ours_15']
        self.assertEqual((h['flagged']['n'], h['flagged']['alive_pct']), (40, 10.0)); self.assertEqual(h['verdict'], 'flagged_survive_less')
        self.assertEqual(self.r['survival_by_bucket']['7']['ours']['15%+']['alive_pct'], 10.0)
        self.assertEqual(self.r['survival_by_bucket']['14']['ours']['none']['n'], 39)          # day 14 complete too (age 20 days)
        self.assertEqual(self.r['survival_by_bucket']['30']['ours']['none']['n'], 0)            # day 30 not reached: not counted

    def test_page_and_small_samples(self):
        page = webacy_html(self.r)
        self.assertIn('Webacy Benchmark', page); self.assertIn('Risk data by Webacy', page); self.assertIn('Data provided by CoinGecko', page)
        self.assertNotIn('<script', page)
        few = wb.bench_report(self.tk, self.cg, dict(list(self.wc.items())[:12]), now=NOW)
        self.assertEqual(few['heavy_vs_rest_day7']['ours_15']['verdict'], 'not_enough_data'); self.assertIn('not there yet', headline(few)[1])
        self.assertIn('Not enough data', headline(wb.bench_report(self.tk, self.cg, {}, now=NOW))[0])

    def test_cli_report_and_routes(self):
        d = tempfile.mkdtemp()
        for n, o in (('tokens.json', self.tk), ('cg_cache.json', self.cg), ('webacy_cache.json', self.wc)):
            with open(os.path.join(d, n), 'w') as f: json.dump(o, f)
        wb.main(['report', '--data', d])
        with open(os.path.join(d, 'webacy_bench.json')) as f: self.assertEqual(json.load(f)['counts']['analyzed'], 159)
        try:
            from fastapi.testclient import TestClient
            from launch_risk.paid_api import build_app
            from launch_risk.live import LiveStore
            from test_paid_api import FakeFacilitator
        except ImportError: return
        os.environ['SURVIVAL_DIR'] = d
        try:
            c = TestClient(build_app(LiveStore(), FakeFacilitator(), start_listener=False))
            r = c.get('/v1/webacy'); self.assertEqual(r.status_code, 200); self.assertIn(webacy.ATTRIBUTION, r.json()['attribution'])
            self.assertIn('Webacy Benchmark', c.get('/webacy').text)
            os.remove(os.path.join(d, 'webacy_bench.json'))
            c2 = TestClient(build_app(LiveStore(), FakeFacilitator(), start_listener=False)); self.assertEqual(c2.get('/v1/webacy').status_code, 503)
        finally:
            del os.environ['SURVIVAL_DIR']


if __name__ == '__main__':
    unittest.main()
