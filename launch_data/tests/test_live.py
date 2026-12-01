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
    def test_hourly_stats_block0(self):
        import tempfile, json
        path = os.path.join(tempfile.mkdtemp(), 'stats.json')
        st = LiveStore(stats_path=path); t0 = 1_000_000.0
        st.on_notification(note('s1', 10, create_ev(), trade_ev(DEV, 1, 1.0, 30e6, 31.0, 1.043e9, 1.0)), t0)
        st.on_notification(note('s2', 10, trade_ev(B1, 1, 5.0, 160e6, 36.0, 0.88e9, 6.0)), t0 + 0.4)          # 16% in block 0 by another wallet
        st.on_notification(note('s3', 50, trade_ev(B2, 1, 80.0, 500e6, 116.0, 0.28e9, 86.0)), t0 + 300)     # MC > 200 SOL in 5 min
        self.assertEqual(st.stats.report(1e6, now=t0 + 400)['totals']['sol_observed'], 0)                  # not finalized before 20 min
        st.on_notification(note('s4', 900, trade_ev(B2, 0, 1.0, 1e6, 115.0, 0.281e9, 85.0)), t0 + 1300)    # time passes -> finalize
        st.stats.prune_and_save(t0 + 1300, force=True)
        r = st.stats.report(1e6, now=t0 + 1300)['totals']
        self.assertEqual(r['sol_observed'], 1); self.assertEqual(r['with_block0_sniping_pct'], 100.0)
        self.assertEqual(r['buckets']['15%+'], {'n': 1, 'reached_200_pct': 100.0})
        self.assertEqual(LiveStore(stats_path=path).stats.report(1e6, now=t0 + 1300)['totals']['sol_observed'], 1)   # survives a restart

    def test_creator_history(self):
        from launch_risk.creators import CreatorDB
        db = CreatorDB(); t0 = 1_000_000.0
        T = lambda t, slot, w, side, tok, price: {'t': t, 'slot': slot, 'wallet': w, 'side': side, 'tokens': tok, 'price': price, 'sol_curve': True}
        db.add('A', 'DEV', t0, 'AAA', [T(t0, 5, 'DEV', 'buy', 50e6, 3e-8), T(t0, 5, 'S1', 'buy', 200e6, 5e-8), T(t0 + 60, 9, 'DEV', 'sell', 50e6, 2.5e-7)])
        db.add('B', 'DEV', t0 + 3600, 'BBB', [])                                          # never traded
        db.add('C', 'OTHER', t0, 'CCC', [T(t0, 5, 'OTHER', 'buy', 10e6, 3e-8)])
        db.migrated('A', t0 + 7200)
        h = db.history('DEV', now=t0 + 10_000, as_of=t0 + 10_000)
        self.assertEqual((h['previous_tokens'], h['never_traded'], h['migrated'], h['reached_200_sol_in_20m']), (2, 1, 1, 1))
        self.assertEqual((h['creator_sold_90pct_in_20m'], h['heavy_block0_15pct']), (1, 1))
        self.assertEqual(h['last'][1]['block0_bucket'], '15%+'); self.assertEqual(h['last'][1]['creator_sold_pct_20m'], 100)
        self.assertEqual(db.history('DEV', now=t0 + 10_000, as_of=t0 + 5000)['migrated'], 0)    # migration not yet happened at that time
        self.assertEqual(db.history('DEV', now=t0 + 1, exclude='A')['previous_tokens'], 0)    # only tokens created before
        self.assertEqual(db.history('NOBODY', now=t0 + 10_000)['previous_tokens'], 0)

    def test_live_feeds_creator_history(self):
        st = LiveStore(); t0 = 1_000_000.0
        st.on_notification(note('s1', 10, create_ev(), trade_ev(DEV, 1, 1.0, 30e6, 31.0, 1.043e9, 1.0)), t0)
        st.on_notification(note('s9', 900, trade_ev(B2, 1, 0.1, 1e6, 31.1, 1.04e9, 1.1)), t0 + 1300)          # 20 min later -> finalized
        h = st.creator_db.history(b58(DEV), now=t0 + 2000)
        self.assertEqual(h['previous_tokens'], 1); self.assertEqual(h['last'][0]['symbol'], 'FLY')
        r = report(st, b58(MINT), t=t0 + 1300)
        self.assertIn('creator_history', r); self.assertEqual(r['creator_history']['previous_tokens'], 0)   # its own token is excluded

    def test_late_first_trade_is_none_not_unknown(self):
        from launch_risk.stats import HourlyStats
        h = HourlyStats(); t0 = 1_000_000.0
        T = lambda t, slot, w, tok, price: {'t': t, 'slot': slot, 'wallet': w, 'side': 'buy', 'tokens': tok, 'price': price, 'sol_curve': True}
        h.add(t0, [T(t0 + 30, 99, 'X', 50e6, 3e-8)], 'DEV')                       # nobody bought at creation: first trade 30 s later
        h.add(t0, [], 'DEV')                                                       # never traded
        r = h.report(1e6, now=t0 + 2000)['totals']
        self.assertEqual(r['sol_observed'], 1); self.assertEqual(r['buckets']['none']['n'], 1); self.assertEqual(r['with_block0_sniping_pct'], 0.0)
        self.assertEqual(r['no_trades'], 1); self.assertEqual(r['late_first_trade_counted_as_none'], 1); self.assertEqual(r['not_observed'], 0)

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
