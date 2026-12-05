"""Webacy client and `webacy` block with a FAKE HTTP opener: no network, no key, no credits used."""
import io, json, os, sys, unittest, urllib.error
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from launch_risk import webacy
from launch_risk.live import LiveStore
from launch_risk.events import b58
from test_live import note, create_ev, trade_ev, MINT, DEV

KEY = 'test-key-not-real'
SAMPLE = {   # shape and values from the documented /trading-lite example (Solana)
    'CA': 'So11111111111111111111111111111111111111112', 'Top10Holders': 24.47, 'SniperPercentageOnLaunch': 5.49,
    'SniperAddresses': [{'address': 'a'}, {'address': 'b'}], 'BundlerAddresses': [{'address': 'c'}],
    'SniperPercentageHolding': 0.21, 'SniperConfidence': 5, 'BundlerPercentageOnLaunch': 10.8, 'BundlerPercentageHolding': 0.46,
    'TotalHolders': 14256, 'DexScreenerPaid': False, 'DevHoldingPercentage': 3.12, 'DevLaunched24Hours': 0,
    'mintable': False, 'freezable': False, 'analysisTimestamp': 1764900000,
    'buy_sell_taxes': {'buy_tax_percentage': 0, 'sell_tax_percentage': 0, 'transfer_tax_percentage': 0}, 'total_effective_fee_percentage': 1.25}


class Resp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): self.close()


class FakeOpener:
    """Plays back a list of outcomes: a dict (200 JSON), an int (HTTP error code) or (code, body) or an exception."""
    def __init__(self, *outcomes): self.outcomes, self.requests = list(outcomes), []

    def __call__(self, req, timeout=None):
        self.requests.append((req, timeout)); o = self.outcomes.pop(0)
        if isinstance(o, dict): return Resp(json.dumps(o).encode())
        if isinstance(o, BaseException): raise o
        code, body = o if isinstance(o, tuple) else (o, {})
        raise urllib.error.HTTPError(req.full_url, code, 'err', {}, io.BytesIO(json.dumps(body).encode()))


class Clock:
    def __init__(self): self.t, self.slept = 1000.0, []
    def __call__(self): return self.t
    def sleep(self, s): self.slept.append(round(s, 3)); self.t += s


def client(*outcomes, **kw):
    clk = Clock(); op = FakeOpener(*outcomes)
    return webacy.WebacyClient(KEY, opener=op, clock=clk, sleep=clk.sleep, **kw), op, clk


class T(unittest.TestCase):
    def test_request_shape_and_summary(self):
        c, op, _ = client(SAMPLE)
        b = webacy.token_block(c, 'MintAddr111')
        req, timeout = op.requests[0]
        self.assertEqual(req.full_url, 'https://api.webacy.com/trading-lite/MintAddr111?chain=sol')
        self.assertEqual(req.get_header('X-api-key'), KEY); self.assertLessEqual(timeout, 4)
        self.assertEqual(b['status'], 'ok')
        self.assertEqual(b['snipers'], {'launch_supply_pct': 5.49, 'holding_pct': 0.21, 'wallets': 2, 'confidence': 5})
        self.assertEqual(b['bundlers']['launch_supply_pct'], 10.8); self.assertEqual(b['bundlers']['wallets'], 1)
        self.assertEqual(b['holders'], {'total': 14256, 'top10_pct': 24.47})
        self.assertEqual(b['authority'], {'mintable': False, 'freezable': False}); self.assertEqual(b['total_fee_pct'], 1.25)
        self.assertIn('Webacy', b['attribution'])

    def test_minimal_variant_gives_nulls_not_errors(self):
        c, _, _ = client({'CA': 'x', 'Top10Holders': 53.27, 'TotalHolders': 4340})
        b = webacy.token_block(c, 'x')
        self.assertEqual(b['status'], 'ok'); self.assertIsNone(b['snipers']['launch_supply_pct']); self.assertIsNone(b['snipers']['wallets'])
        self.assertEqual(b['holders']['top10_pct'], 53.27)

    def test_cache_avoids_second_call(self):
        c, op, clk = client(SAMPLE, SAMPLE, ttl_s=900)
        webacy.token_block(c, 'm'); webacy.token_block(c, 'm'); self.assertEqual(c.calls, 1)
        clk.t += 901; webacy.token_block(c, 'm'); self.assertEqual(c.calls, 2)

    def test_pacing_one_per_second(self):
        c, _, clk = client(SAMPLE, SAMPLE, per_second=1.0)
        c.trading_lite('a'); c.trading_lite('b')
        self.assertEqual(clk.slept, [1.0])

    def test_retry_on_rate_limit_then_ok(self):
        c, _, _ = client((429, {'details': {'limitType': 'rate'}}), SAMPLE, per_second=0)
        self.assertEqual(webacy.token_block(c, 'm')['status'], 'ok'); self.assertEqual(c.calls, 2)

    def test_quota_used_up_is_not_retried(self):
        c, _, _ = client((429, {'details': {'limitType': 'quota', 'limit': '500'}}), SAMPLE, per_second=0)
        b = webacy.token_block(c, 'm')
        self.assertEqual((b['status'], b['reason']), ('unavailable', 'monthly quota used up')); self.assertEqual(c.calls, 1)

    def test_errors_become_unavailable(self):
        for outcome, reason in [(401, 'invalid API key'), (403, 'endpoint not in plan or key rejected'), (404, 'token not found'),
                                (422, 'token not analyzable yet')]:
            c, _, _ = client(outcome, per_second=0)
            self.assertEqual(webacy.token_block(c, 'm'), {'status': 'unavailable', 'reason': reason, 'attribution': webacy.ATTRIBUTION})
        c, _, _ = client(503, 503, 503, per_second=0)
        self.assertEqual(webacy.token_block(c, 'm')['reason'], 'HTTP 503'); self.assertEqual(c.calls, 3)
        c, _, _ = client(TimeoutError(), TimeoutError(), TimeoutError(), per_second=0)
        self.assertTrue(webacy.token_block(c, 'm')['reason'].startswith('network error'))

    def test_key_never_leaks(self):
        c, _, _ = client(401, per_second=0)
        self.assertNotIn(KEY, repr(c)); self.assertNotIn(KEY, json.dumps(webacy.token_block(c, 'm')))

    def test_from_env(self):
        self.assertIsNone(webacy.from_env({})); self.assertIsNone(webacy.from_env({'WEBACY_API_KEY': '  '}))
        c = webacy.from_env({'WEBACY_API_KEY': KEY, 'WEBACY_PER_SECOND': '5', 'WEBACY_TTL_S': '60'})
        self.assertEqual((c.min_gap, c.ttl_s, c.base_url), (0.2, 60.0, 'https://api.webacy.com'))


try:
    from test_paid_api import FakeFacilitator
    from launch_risk.paid_api import build_app
    from fastapi.testclient import TestClient
    HAVE = True
except ImportError:
    HAVE = False


@unittest.skipUnless(HAVE, 'x402[fastapi,svm] not installed')
class Paid(unittest.TestCase):
    def _app(self, risk):
        import time
        st = LiveStore(); st.on_notification(note('s1', 10, create_ev(), trade_ev(DEV, 1, 1.0, 30e6, 31.0, 1.043e9, 1.0)), time.time() - 60)
        app = build_app(st, FakeFacilitator(), start_listener=False, risk=risk)
        token = next(r.endpoint for r in app.routes if getattr(r, 'path', '') == '/v1/token/{mint}')   # the handler behind the x402 middleware
        return app, token

    def test_block_added_when_enabled(self):
        c, op, _ = client(SAMPLE, per_second=0)
        app, token = self._app(c)
        r = token(b58(MINT), None)
        self.assertEqual(r['symbol'], 'FLY'); self.assertEqual(r['webacy']['snipers']['launch_supply_pct'], 5.49)
        self.assertIn('/trading-lite/' + b58(MINT), op.requests[0][0].full_url)
        h = TestClient(app).get('/health').json()['webacy']; self.assertEqual(h, {'enabled': True, 'calls': 1})

    def test_upstream_failure_keeps_paid_response(self):
        c, _, _ = client(500, 500, 500, per_second=0)
        _, token = self._app(c)
        r = token(b58(MINT), None)
        self.assertEqual(r['symbol'], 'FLY'); self.assertEqual(r['webacy']['status'], 'unavailable')

    def test_no_key_no_block(self):
        os.environ.pop('WEBACY_API_KEY', None)
        app, token = self._app(None)
        self.assertNotIn('webacy', token(b58(MINT), None))
        self.assertEqual(TestClient(app).get('/health').json()['webacy'], {'enabled': False, 'calls': 0})


if __name__ == '__main__':
    unittest.main()
