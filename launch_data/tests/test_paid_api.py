"""x402 route protection with a FAKE facilitator (no network, no money): an unpaid call gets 402 with our payment requirements."""
import base64, json, os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from fastapi.testclient import TestClient
    from x402.schemas.responses import SupportedResponse, SupportedKind
    from x402.mechanisms.svm.constants import SOLANA_DEVNET_CAIP2
    from launch_risk.paid_api import build_app, PAY_TO
    HAVE = True
except ImportError:
    HAVE = False
from launch_risk.live import LiveStore
from launch_risk.events import b58
from test_live import note, create_ev, trade_ev, MINT, DEV


class FakeFacilitator:
    def get_supported(self):
        return SupportedResponse(kinds=[SupportedKind(x402_version=2, scheme='exact', network=SOLANA_DEVNET_CAIP2, extra={'feePayer': '11111111111111111111111111111112'})])
    async def verify(self, *a, **k): raise AssertionError('not called in this test')
    async def settle(self, *a, **k): raise AssertionError('not called in this test')


@unittest.skipUnless(HAVE, 'x402[fastapi,svm] not installed')
class T(unittest.TestCase):
    def setUp(self):
        import time
        st = LiveStore(); t0 = time.time() - 60
        st.on_notification(note('s1', 10, create_ev(), trade_ev(DEV, 1, 1.0, 30e6, 31.0, 1.043e9, 1.0)), t0)
        self.c = TestClient(build_app(st, FakeFacilitator(), start_listener=False))

    def test_health_free(self):
        r = self.c.get('/health'); self.assertEqual(r.status_code, 200); self.assertEqual(r.json()['pay_to'], PAY_TO)

    def test_unpaid_gets_402_with_requirements(self):
        r = self.c.get('/v1/token/' + b58(MINT)); self.assertEqual(r.status_code, 402)
        hdr = r.headers.get('payment-required') or r.headers.get('PAYMENT-REQUIRED')
        self.assertTrue(hdr, dict(r.headers))
        req = json.loads(base64.b64decode(hdr)); acc = req['accepts'][0]
        self.assertEqual((acc['payTo'], acc['network'], acc['scheme']), (PAY_TO, SOLANA_DEVNET_CAIP2, 'exact'))
        self.assertEqual(acc['asset'], '4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU')           # USDC devnet
        self.assertEqual(acc['amount'] if 'amount' in acc else acc.get('maxAmountRequired'), '2000')   # $0.002 = 2000 (6 decimals)
        self.assertEqual(acc['extra']['feePayer'], '11111111111111111111111111111112')

    def test_recent_free(self):
        r = self.c.get('/v1/recent'); self.assertEqual(r.status_code, 200)
        toks = r.json()['tokens']; self.assertEqual(toks[0]['mint'], b58(MINT)); self.assertGreaterEqual(toks[0]['trades'], 1); self.assertIn('sol_curve', toks[0])

    def test_stats_free(self):
        r = self.c.get('/v1/stats'); self.assertEqual(r.status_code, 200); self.assertIn('totals', r.json())
        p = self.c.get('/stats'); self.assertEqual(p.status_code, 200); self.assertIn('Block 0 Watch', p.text)

    def test_survival_free(self):
        import tempfile
        from test_survival import synthetic_report
        d = tempfile.mkdtemp(); os.environ['SURVIVAL_DIR'] = d
        try:
            c = TestClient(build_app(LiveStore(), FakeFacilitator(), start_listener=False))
            self.assertEqual(c.get('/v1/survival').status_code, 503)                     # not ready yet: no crash
            with open(os.path.join(d, 'survival.json'), 'w') as f: json.dump(synthetic_report(), f)
            r = c.get('/v1/survival'); self.assertEqual(r.status_code, 200); self.assertIn('CoinGecko', r.json()['attribution'])
            self.assertIn('<b>SOL curves (main view)</b>', c.get('/survival').text)   # default view is SOL curves
            p = c.get('/survival?g=sol_curve_only&t=10000'); self.assertEqual(p.status_code, 200); self.assertIn('Launch Survival', p.text)
            self.assertNotIn('payment-required', {k.lower() for k in p.headers})
        finally:
            del os.environ['SURVIVAL_DIR']

    def test_bad_payment_header_rejected(self):
        r = self.c.get('/v1/token/' + b58(MINT), headers={'PAYMENT-SIGNATURE': 'not-base64!!'}); self.assertIn(r.status_code, (400, 402))


if __name__ == '__main__':
    unittest.main()
