"""Demo agent logic with fake HTTP (no network, no money)."""
import asyncio, base64, json, os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import demo_agent as A

REP = {'mint': 'M1', 'name': 'Neko', 'symbol': 'NEKO', 'age_minutes': 2.0,
       'launch': {'creator_buy_pct_supply': 5.0, 'creator_sold_fraction': 0.0},
       'launch_block': {'observed': True, 'others_pct_supply': 19.7, 'other_buyers': 2, 'bucket': '15%+'},
       'holders': {'top10_pct_supply': 30, 'unique_buyers': 40, 'first10_buyers_already_selling': 0.3},
       'activity': {'trades': 200, 'buyers_last_minute': 23, 'market_cap_sol': 75.8, 'from_peak_pct': -22.5}, 'quote': 'SOL',
       'context': {'block0_base_rates': {'15%+': {'reached_200_sol_mc_pct': 15.4}}}}


class R:
    def __init__(self, code, body, headers=None): self.status_code, self._b, self.headers = code, body, headers or {}
    def json(self): return self._b


class Free:
    async def get(self, url, params=None):
        if url.endswith('/health'): return R(200, {'price_per_call': '$0.002', 'network': 'solana:devnet'})
        return R(200, {'tokens': [{'mint': f'M{i}', 'trades': t} for i, t in enumerate([5, 300, 120, 80, 50, 40], 0)]})


class Paid:
    def __init__(self): self.calls = []
    async def get(self, url):
        m = url.rsplit('/', 1)[1]; self.calls.append(m)
        if m == 'M3': return R(404, {'detail': 'no data'})
        hdr = base64.b64encode(json.dumps({'success': True, 'transaction': 'SIG' + m}).encode()).decode()
        return R(200, dict(REP, mint=m), {'payment-response': hdr})


class T(unittest.TestCase):
    def test_summary_is_plain_and_factual(self):
        s = '\n'.join(A.summarize(REP))
        self.assertIn('19.7%', s); self.assertIn('15.4%', s); self.assertIn('has not sold', s)
        self.assertNotIn('buy now', s.lower())
        r2 = dict(REP, launch_block={'observed': False}); self.assertIn('not observed', '\n'.join(A.summarize(r2)))
        r3 = dict(REP, quote='not SOL (other quote token)', context={'applies': False, 'block0_base_rates': REP['context']['block0_base_rates']})
        s3 = '\n'.join(A.summarize(r3)); self.assertNotIn('15.4%', s3); self.assertIn('do not apply', s3); self.assertIn('curve units, not SOL', s3); self.assertNotIn('75.8 SOL', s3)

    def test_creator_history_line(self):
        r = dict(REP, creator_history={'previous_tokens': 12, 'previous_tokens_24h': 7, 'migrated': 0, 'creator_sold_90pct_in_20m': 9, 'never_traded': 3})
        s = '\n'.join(A.summarize(r)); self.assertIn('12 earlier tokens (7 in 24h)', s); self.assertIn('9 where the creator sold 90%+', s)
        s2 = '\n'.join(A.summarize(dict(REP, creator_history={'previous_tokens': 0, 'recorded_since_utc': '2026-12-01 00:00'}))); self.assertIn('no earlier tokens', s2)

    def test_prefers_sol_curves(self):
        rec = [{'mint': 'A', 'trades': 300, 'sol_curve': False}, {'mint': 'B', 'trades': 50, 'sol_curve': True}, {'mint': 'C', 'trades': 40, 'sol_curve': True}]
        self.assertEqual([t['mint'] for t in A.pick(rec, 2, 20)], ['B', 'C']); self.assertEqual([t['mint'] for t in A.pick(rec, 2, 20, prefer_sol=False)], ['A', 'B'])

    def test_budget_and_no_charge_on_404(self):
        p = Paid(); logs = []
        spent, sigs = asyncio.run(A.run('http://x', 4, 0.005, 0.005, 20, Free(), p, logs.append))
        self.assertEqual(p.calls[:2], ['M1', 'M2'])                     # most active first; M0 (5 trades) skipped
        self.assertAlmostEqual(spent, 0.004); self.assertEqual(sigs, ['SIGM1', 'SIGM2'])
        self.assertTrue(any('budget reached' in l for l in logs))     # third call would exceed $0.005

    def test_404_not_counted(self):
        p = Paid(); spent, sigs = asyncio.run(A.run('http://x', 4, 1.0, 0.005, 20, Free(), p, lambda *a: None))
        self.assertIn('M3', p.calls); self.assertEqual(len(sigs), 3); self.assertAlmostEqual(spent, 0.006)

    def test_price_above_limit_stops(self):
        p = Paid(); spent, _ = asyncio.run(A.run('http://x', 3, 1.0, 0.001, 20, Free(), p, lambda *a: None))
        self.assertEqual(p.calls, []); self.assertEqual(spent, 0.0)


if __name__ == '__main__':
    unittest.main()
