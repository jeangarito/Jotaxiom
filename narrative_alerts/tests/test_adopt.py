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

    def test_holders_finds_the_curve_by_its_owner_when_the_estimate_is_off(self):
        class RPC(FakeRPC):
            async def post(self, url, json=None, timeout=None):
                if json['method'] == 'getAccountInfo':
                    addr = json['params'][0]
                    a = {'CURVE_ATA': {'value': {'data': {'parsed': {'info': {'owner': 'BONDING'}}}}},
                         'BONDING': {'value': {'owner': onchain.PUMP_PROGRAM}}}.get(addr, {'value': None})
                    class R:
                        status_code = 200
                        def json(self_inner): return {'result': a}
                    return R()
                return await super().post(url, json, timeout)
        rpc = RPC({'getTokenLargestAccounts': {'value': [{'address': 'CURVE_ATA', 'uiAmount': 750_000_000},
                                                        {'address': 'W1', 'uiAmount': 40_000_000}, {'address': 'W2', 'uiAmount': 20_000_000}]}})
        h = asyncio.run(onchain.holders(rpc, 'u', 'M', None, 400_000_000))      # estimate far off: 606.9M expected, 750M real
        self.assertEqual(h['top10_pct'], 6.0)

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
        e = Engine(cfg(min_trades=40, min_unique_buyers=20, min_mc_sol=1, backfill=False), store, DB(os.path.join(tempfile.mkdtemp(), 'a.sqlite')),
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

    def _adopt(self, first, market=None, rounds=(0,)):
        now = time.time()
        store = FakeStore({}, {'ORPH': organic_trades(now - 100)}, {})
        store.orphan_creator = {'ORPH': 'DEVX'}
        e = Engine(cfg(min_trades=40, min_unique_buyers=20, min_mc_sol=1, backfill=False), store, DB(os.path.join(tempfile.mkdtemp(), 'a.sqlite')),
                   None, None, None, None, market=market)
        async def meta(c, u, m): return {'name': 'Heartbeat', 'symbol': 'BEAT', 'uri': 'https://x/m.json'}
        old_meta, old_first = eng.onchain.token_metadata, eng.onchain.first_seen_time
        eng.onchain.token_metadata, eng.onchain.first_seen_time = meta, first
        try:
            for dt in rounds:
                asyncio.run(e.adopt_orphans(now + dt))
        finally:
            eng.onchain.token_metadata, eng.onchain.first_seen_time = old_meta, old_first
        return now, store, e

    def test_incomplete_lookup_uses_the_pair_creation_time(self):
        class M:
            async def tokens_many(self, ms): return {'ORPH': {'pair_created_t': T0}}
        T0 = time.time() - 1800
        async def first(c, u, m): return (time.time() - 240, False)       # stopped at 5,000 transactions: 4 min ago
        now, store, e = self._adopt(first, M())
        self.assertEqual(store.created.get('ORPH'), T0)                    # 30 min old, not 4

    def test_incomplete_lookup_without_pair_time_is_skipped_after_3_tries(self):
        async def first(c, u, m): return (time.time() - 240, False)
        now, store, e = self._adopt(first, None, rounds=(0, 61, 122))
        self.assertNotIn('ORPH', store.created)
        self.assertNotIn('ORPH', str(e.orphans(now + 200)))

    def test_unknown_launch_time_is_retried_not_guessed(self):
        now = time.time()
        store = FakeStore({}, {'ORPH': organic_trades(now - 100)}, {})
        store.orphan_creator = {'ORPH': 'DEVX'}
        e = Engine(cfg(min_trades=40, min_unique_buyers=20, min_mc_sol=1, backfill=False), store, DB(os.path.join(tempfile.mkdtemp(), 'a.sqlite')),
                   None, None, None, None)
        async def meta(c, u, m): return {'name': 'Heartbeat', 'symbol': 'BEAT', 'uri': 'https://x/m.json'}
        async def first(c, u, m): return (None, False)                    # the chain lookup failed
        old_meta, old_first = eng.onchain.token_metadata, eng.onchain.first_seen_time
        eng.onchain.token_metadata, eng.onchain.first_seen_time = meta, first
        try:
            asyncio.run(e.adopt_orphans(now))
        finally:
            eng.onchain.token_metadata, eng.onchain.first_seen_time = old_meta, old_first
        self.assertNotIn('ORPH', store.created)                            # not adopted with the first trade as its launch
        self.assertEqual(e.orphans(now), [])
        self.assertIn('ORPH', str(e.orphans(now + 61)))                    # retried a minute later


K = lambda c: bytes([c]) * 32
MINT_B, CURVE_B, DEV_B = K(1), K(2), K(3)
_s = lambda x: struct.pack('<I', len(x.encode())) + x.encode()


def _create():
    from launch_risk.events import D_CREATE
    return D_CREATE + _s('Fly Coin') + _s('FLY') + _s('ipfs://x') + MINT_B + CURVE_B + DEV_B + DEV_B


def _trade(user, buy, sol, tok, vs, vt, rs):
    from launch_risk.events import D_TRADE
    return D_TRADE + MINT_B + struct.pack('<QQ', int(sol * 1e9), int(tok * 1e6)) + bytes([1 if buy else 0]) + user + struct.pack('<q', 0) + \
        struct.pack('<QQQQ', int(vs * 1e9), int(vt * 1e6), int(rs * 1e9), int((vt - 279_900_000) * 1e6))


def _logs(*evs):
    import base64
    return ['Program log: x'] + ['Program data: ' + base64.b64encode(e).decode() for e in evs]


class SigTxRPC:
    """getSignaturesForAddress -> sigs (newest first); getTransaction -> txs[signature]."""
    def __init__(self, sigs, txs): self.sigs, self.txs, self.calls = sigs, txs, []

    async def post(self, url, json=None, timeout=None):
        m = json['method']; self.calls.append(m)
        res = self.sigs if m == 'getSignaturesForAddress' else self.txs.get(json['params'][0])
        class R:
            status_code = 200
            def json(self_inner): return {'result': res}
        return R()


class BackfillTest(unittest.TestCase):
    def test_launch_recovered_from_the_chain(self):
        """The websocket dropped for 3 s at launch: the CreateEvent and the creator's 28.5% buy are read back from the chain,
        so the coin is treated as seen live (real creator, launch checks) instead of 'launch not seen'."""
        from launch_risk.live import LiveStore
        mint, dev = b58(MINT_B), b58(DEV_B)
        t0 = time.time() - 120; store = LiveStore()
        for i in range(60):            # what the feed saw after the drop
            w = K(100 + i)
            store.on_notification({'method': 'logsNotification', 'params': {'context': {'slot': 20 + i}, 'result': {'context': {'slot': 20 + i},
                'value': {'signature': f'live{i}', 'err': None, 'logs': _logs(_trade(w, 1, 0.3, 9e6, 40 + i * 0.3, 0.8e9 - i * 1e6, 10 + i * 0.3))}}}},
                t0 + 4 + i)
        self.assertNotIn(mint, store.created)
        launch = {'slot': 10, 'blockTime': int(t0), 'meta': {'err': None, 'logMessages': _logs(_create(), _trade(DEV_B, 1, 9.0, 285e6, 39.0, 0.79e9, 9.0))}}
        sigs = [{'signature': f'live{i}', 'err': None, 'blockTime': int(t0 + 4 + i), 'slot': 20 + i} for i in reversed(range(60))]
        sigs += [{'signature': 'failed', 'err': {'x': 1}, 'blockTime': int(t0 + 1), 'slot': 11},
                 {'signature': 'launch', 'err': None, 'blockTime': int(t0), 'slot': 10}]
        rpc = SigTxRPC(sigs, {'launch': launch})
        txs, oldest, exact = asyncio.run(onchain.launch_backfill(rpc, 'S', 'T', mint, t0 + 4))
        self.assertTrue(exact); self.assertEqual(oldest, int(t0)); self.assertEqual([x['signature'] for x in txs], ['launch'])
        e = Engine(cfg(min_trades=40, min_unique_buyers=20, min_mc_sol=1), store, DB(os.path.join(tempfile.mkdtemp(), 'b.sqlite')),
                   None, None, None, None)
        e.c = SigTxRPC(sigs, {'launch': launch})
        asyncio.run(e.adopt_orphans(time.time()))
        self.assertIn(mint, store.created); self.assertEqual(e.backfilled, 1)
        meta = store.meta[mint]
        self.assertEqual((meta['symbol'], meta['creator']), ('FLY', dev)); self.assertNotIn('adopted', meta)
        L = store.trades[mint]; self.assertEqual((L[0]['wallet'], L[0]['side']), (dev, 'buy')); self.assertEqual(len(L), 61)
        self.assertIn('dev_holds_too_much', {f['code'] for f in safety.evaluate(L, time.time(), dev, cfg())['fails']})

    def test_long_gap_is_left_to_adoption(self):
        sigs = [{'signature': f's{i}', 'err': None, 'blockTime': 1000 + i} for i in reversed(range(300))]
        txs, oldest, exact = asyncio.run(onchain.launch_backfill(SigTxRPC(sigs, {}), 'S', 'T', 'M', 1290, max_txs=150))
        self.assertIsNone(txs); self.assertEqual((oldest, exact), (1000, True))


if __name__ == '__main__':
    unittest.main()
