import base64, os, struct, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from launch_risk.events import D_TRADE, D_CREATE, D_COMPLETE, b58, events_from_logs
from launch_risk.live import LiveStore
from launch_risk.report import report

K = lambda c: bytes([c]) * 32
MINT, CURVE, DEV, B1, B2 = K(1), K(2), K(3), K(4), K(5)


def s(x): x = x.encode(); return struct.pack('<I', len(x)) + x


def create_ev(): return D_CREATE + s('Fly Coin') + s('FLY') + s('ipfs://x') + MINT + CURVE + DEV + DEV


def trade_ev(user, buy, sol, tok, vs, vt, rs):
    return D_TRADE + MINT + struct.pack('<QQ', int(sol * 1e9), int(tok * 1e6)) + bytes([1 if buy else 0]) + user + struct.pack('<q', 0) + \
           struct.pack('<QQQQ', int(vs * 1e9), int(vt * 1e6), int(rs * 1e9), int((vt - 279_900_000) * 1e6))


def note(sig, slot, *evs, err=None):
    return {'method': 'logsNotification', 'params': {'context': {'slot': slot}, 'result': {'context': {'slot': slot}, 'value': {
        'signature': sig, 'err': err, 'logs': ['Program log: x'] + ['Program data: ' + base64.b64encode(e).decode() for e in evs]}}}}


class T(unittest.TestCase):
    def test_parse_and_report(self):
        st = LiveStore(); t0 = 1_000_000.0
        st.on_notification(note('s1', 10, create_ev(), trade_ev(DEV, 1, 1.0, 30e6, 31.0, 1.043e9, 1.0)), t0)
        st.on_notification(note('s2', 10, trade_ev(B1, 1, 2.0, 60e6, 33.0, 0.983e9, 3.0)), t0 + 0.4)
        st.on_notification(note('s2', 10, trade_ev(B1, 1, 2.0, 60e6, 33.0, 0.983e9, 3.0)), t0 + 0.5)   # duplicate (2nd connection)
        st.on_notification(note('s3', 40, trade_ev(DEV, 0, 1.0, 30e6, 32.0, 1.013e9, 2.0)), t0 + 60)
        st.on_notification(note('s4', 41, trade_ev(B2, 1, 0.5, 14e6, 32.5, 0.999e9, 2.5)), t0 + 70, )
        st.on_notification(note('bad', 42, trade_ev(B2, 1, 9, 9, 99, 1e9, 69), err={'x': 1}), t0 + 80)        # failed tx ignored
        st.on_notification(note('s5', 43, D_COMPLETE + DEV + MINT), t0 + 90)
        m = b58(MINT); self.assertEqual(len(st.trades[m]), 4)   # creation buy, B1, dev sell, B2 (duplicate and failed tx ignored)
        self.assertEqual(st.creator_of(m), b58(DEV)); self.assertEqual(st.meta[m]['symbol'], 'FLY')
        r = report(st, m, t=t0 + 95, creators={b58(DEV): [(t0 - 100, 'older'), (t0, m)]})
        self.assertEqual(r['symbol'], 'FLY'); self.assertEqual(r['launch']['creator'], b58(DEV)); self.assertEqual(r['launch']['creator_sold_fraction'], 1.0)
        self.assertEqual(r['launch']['creator_tokens_last_24h'], 1); self.assertEqual(r['data_quality']['creator_source'], 'CreateEvent (exact)')
        self.assertTrue(r['migration']['migrated']); self.assertEqual(r['quote'], 'SOL'); self.assertAlmostEqual(r['launch']['bundle_pct_supply'], 6.0)

    def test_memory_bounds(self):
        st = LiveStore(keep_s=100, max_tokens=5)
        for i in range(10):
            st.trades[f'm{i}'] = []; st.created[f'm{i}'] = 1000.0 + i
        st._prune(1000.0 + 50); self.assertEqual(len(st.trades), 5)
        st._prune(1200.0); self.assertEqual(len(st.trades), 0)

    def test_garbage_logs(self):
        self.assertEqual(events_from_logs(['Program data: !!!', 'Program data: ' + base64.b64encode(b'short').decode(), None and 'x']), [])


if __name__ == '__main__':
    unittest.main()
