import asyncio, os, struct, tempfile, time, unittest
from tests.helpers import cfg, organic_trades, FakeStore
from narrative_alerts import onchain, safety
from narrative_alerts.db import DB
from narrative_alerts.engine import Engine
from launch_risk.events import parse_trade, b58
import narrative_alerts.engine as eng


class FakeRPC:
    """httpx-like client answering JSON-RPC calls from a dict method -> result (or 'error429')."""
    def __init__(self, answers): self.answers, self.calls = answers, []

    async def post(self, url, json=None, timeout=None):
        m = json['method']; self.calls.append(m); a = self.answers.get(m)
        class R:
            status_code = 200
            def json(self_inner): return {'error': {'code': 429}} if a == 'error429' else {'result': a}
        return R()


class AdoptTest(unittest.TestCase):
    def test_trade_event_creator(self):
        body = bytes(32) + struct.pack('<QQ', 10**9, 10**6) + b'\x01' + bytes(32) + struct.pack('<q', 1) + struct.pack('<QQQQ', 1, 1, 1, 1)
        self.assertNotIn('creator', parse_trade(body))
        body += bytes(48) + b'\x07' * 32
        self.assertEqual(parse_trade(body)['creator'], b58(b'\x07' * 32))

    def test_mayhem_flag(self):
        body = bytes(32) + struct.pack('<QQ', 10**9, 10**6) + b'\x01' + bytes(32) + struct.pack('<q', 1) + struct.pack('<QQQQ', 1, 1, 1, 1)
        body += bytes(48) + b'\x07' * 32 + bytes(49) + struct.pack('<I', 3) + b'buy' + b'\x01'
        self.assertTrue(parse_trade(body)['mayhem'])
        now = time.time(); tr = organic_trades(now - 300)
        w = safety.evaluate(tr, now, 'DEV', cfg(), mayhem=True)
        self.assertTrue(w['passed']); self.assertIn('mayhem_mode', [x['code'] for x in w['warnings']]); self.assertTrue(w['metrics']['mayhem'])
        self.assertIn('mayhem_mode', [x['code'] for x in safety.evaluate(tr, now, 'DEV', cfg(block_mayhem=True), mayhem=True)['fails']])

    def test_holders_drops_curve_account_not_whales(self):
        curve_tokens = 600_000_000
        rpc = FakeRPC({'getTokenLargestAccounts': {'value': [{'uiAmount': curve_tokens + onchain.CURVE_RESERVED}, {'uiAmount': 250_000_000},
                                                            {'uiAmount': 30_000_000}]},
                       'getTokenAccountsByOwner': {'value': [{'account': {'data': {'parsed': {'info': {'tokenAmount': {'uiAmount': 30_000_000}}}}}}]}})
        h = asyncio.run(onchain.holders(rpc, 'u', 'M', 'DEV', curve_tokens))
        self.assertEqual((h['top10_pct'], h['dev_hold_pct']), (28.0, 3.0))      # the 25% whale stays counted
        self.assertEqual(asyncio.run(onchain.holders(FakeRPC({'getTokenLargestAccounts': 'error429'}), 'u', 'M', None, 1))['ok'], None)

    def test_safety_for_a_launch_we_did_not_see(self):
        now = time.time(); tr = organic_trades(now - 300)
        miss = safety.evaluate(tr, now, 'DEV', cfg(), onchain={'ok': None})
        self.assertFalse(miss['passed']); self.assertEqual(miss['fails'][0]['code'], 'holders_unavailable')
        whale = safety.evaluate(tr, now, 'DEV', cfg(), onchain={'ok': True, 'top10_pct': 52.0, 'dev_hold_pct': 1.0})
        self.assertIn('top10_concentration', [f['code'] for f in whale['fails']])
        ok = safety.evaluate(tr, now, 'DEV', cfg(), onchain={'ok': True, 'top10_pct': 20.0, 'dev_hold_pct': 1.0})
        self.assertTrue(ok['passed']); self.assertIn('launch_not_seen', [w['code'] for w in ok['warnings']])

    def test_engine_adopts_orphan_and_skips_old_ones(self):
        now = time.time()
        store = FakeStore({}, {'ORPH': organic_trades(now - 100), 'OLD': organic_trades(now - 200, creator='D2')}, {})
        store.orphan_creator = {'ORPH': 'DEVX'}
        e = Engine(cfg(min_trades=40, min_unique_buyers=20, min_mc_sol=1), store, DB(os.path.join(tempfile.mkdtemp(), 'a.sqlite')),
                   None, None, None, None)
        async def meta(c, u, m): return {'name': 'Heartbeat', 'symbol': 'BEAT', 'uri': 'https://x/m.json'}
        async def first(c, u, m): return (now - 300, True) if m == 'ORPH' else (now - 7200, True)
        old_meta, old_first = eng.onchain.token_metadata, eng.onchain.first_seen_time
        eng.onchain.token_metadata, eng.onchain.first_seen_time = meta, first
        try:
            asyncio.run(e.adopt_orphans(now))
        finally:
            eng.onchain.token_metadata, eng.onchain.first_seen_time = old_meta, old_first
        self.assertEqual(store.created.get('ORPH'), now - 300); self.assertNotIn('OLD', store.created)
        self.assertEqual((store.meta['ORPH']['creator'], store.meta['ORPH']['adopted']), ('DEVX', True))
        self.assertEqual(e.orphans(now), [])        # not looked up again for 10 minutes


if __name__ == '__main__':
    unittest.main()
