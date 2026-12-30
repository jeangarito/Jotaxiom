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


QUOTE = K(9)   # a token the coin is paired with instead of SOL (USDC, a tokenized stock...)


def trade_v3(user, buy, tok, q_raw, vq_raw, vt, quote=QUOTE, shareholders=1):
    """TradeEvent as pump.fun emits it today: SOL fields 0 for a quote-paired coin, the quote at the end."""
    d = MINT + struct.pack('<QQ', 0, int(tok * 1e6)) + bytes([1 if buy else 0]) + user + struct.pack('<q', 0) + \
        struct.pack('<QQQQ', 0, int(vt * 1e6), 0, int((vt - 279_900_000) * 1e6))
    d += K(7) + struct.pack('<QQ', 95, 1) + DEV + struct.pack('<QQ', 30, 1) + b'\x01' + struct.pack('<QQQq', 0, 0, 0, 0) + s('buy_v3') + b'\x00'
    d += struct.pack('<QQQQ', 0, 0, 5000, 2) + struct.pack('<I', shareholders) + (K(8) + struct.pack('<H', 10000)) * shareholders
    d += quote + struct.pack('<QQQ', q_raw, vq_raw, vq_raw - 20_000_000) + struct.pack('<QQQQQ', 0, 0, 0, 0, 0)
    return D_TRADE + d


def create_v2(quote=QUOTE):
    return create_ev() + struct.pack('<q', 0) + struct.pack('<QQQQ', 1, 1, 1, 1) + K(6) + b'\x00\x00' + quote + struct.pack('<QQ?B', 1, 0, False, 0)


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

    def test_quote_paired_coin(self):
        """A coin paired with another token: its trades are kept, unpriced until the quote's price is known, then in SOL."""
        ev = dict(events_from_logs(['Program data: ' + base64.b64encode(trade_v3(B1, True, 1_000_000, 50_000, 24_000_000, 900_000_000)).decode()]))['T']
        self.assertEqual((ev['quote_mint'], ev['quote_raw'], ev['vquote_raw'], ev['side']), (b58(QUOTE), 50_000, 24_000_000, 'buy'))
        c = dict(events_from_logs(['Program data: ' + base64.b64encode(create_v2()).decode()]))['C']
        self.assertEqual(c['quote_mint'], b58(QUOTE))
        # SOL-paired coins say wrapped SOL (or nothing): no quote
        wsol = __import__('launch_risk.events', fromlist=['x']).WSOL
        from launch_risk.events import b58 as _b
        ALF = '123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz'
        raw = (lambda n: n.to_bytes(32, 'big'))(sum(ALF.index(ch) * 58 ** i for i, ch in enumerate(reversed(wsol))))
        self.assertEqual(_b(raw), wsol)
        self.assertNotIn('quote_mint', dict(events_from_logs(['Program data: ' + base64.b64encode(trade_v3(B1, True, 1, 1, 24_000_000, 9e8, quote=raw)).decode()]))['T'])

        st = LiveStore(); m = b58(MINT)
        st.on_notification(note('c', 1, create_v2()), t_recv=1000.0)
        st.on_notification(note('a', 2, trade_v3(B1, True, 1_000_000, 50_000, 24_000_000, 900_000_000, shareholders=0)), t_recv=1001.0)
        st.on_notification(note('b', 3, trade_v3(B2, True, 2_000_000, 100_000, 24_100_000, 898_000_000)), t_recv=1002.0)
        self.assertEqual(st.meta[m]['quote'], b58(QUOTE)); self.assertIn(b58(QUOTE), st.quote_seen)
        L = st.trades[m]; self.assertEqual(len(L), 2); self.assertFalse(any(x['sol_curve'] for x in L)); self.assertEqual(L[0]['sol'], 0.0)
        st.set_quote(b58(QUOTE), 'SPCX', 6, 2.5)               # 1 SPCX = 2.5 SOL
        self.assertTrue(all(x['sol_curve'] for x in L))
        self.assertAlmostEqual(L[0]['sol'], 0.05 * 2.5); self.assertAlmostEqual(L[0]['price'], 24.0 / 900_000_000 * 2.5)
        st.on_notification(note('d', 4, trade_v3(B1, False, 500_000, 20_000, 24_080_000, 898_500_000)), t_recv=1003.0)
        self.assertTrue(L[-1]['sol_curve']); self.assertAlmostEqual(L[-1]['sol'], 0.02 * 2.5); self.assertEqual(L[-1]['side'], 'sell')
        self.assertEqual(st.quote_of(m)[1]['symbol'], 'SPCX')
        self.assertEqual(st.quote_of('nothing'), (None, None))

    def test_mayhem_curve_counts(self):
        """Mayhem-mode curves start with more virtual SOL than 30: still a SOL curve the bot can measure."""
        import struct as st_
        ev = trade_ev(B1, True, 0.5, 1e6, 173.2, 800_000_000, 0.0)
        ev += K(7) + st_.pack('<QQ', 95, 1) + DEV + st_.pack('<QQ', 30, 1) + b'\x01' + st_.pack('<QQQq', 0, 0, 0, 0) + s('buy') + b'\x01'
        st = LiveStore(); st.on_notification(note('m', 1, ev), t_recv=10.0)
        x = st.trades[b58(MINT)][0]
        self.assertTrue(x['sol_curve']); self.assertTrue(x['mayhem']); self.assertGreater(x['rtok'], 0)
        st.on_notification(note('n', 2, trade_ev(B2, True, 0.5, 1e6, 173.2, 800_000_000, 0.0)), t_recv=11.0)
        self.assertFalse(st.trades[b58(MINT)][1]['sol_curve'])     # not mayhem and not 30 SOL: still excluded

    def test_garbage_logs(self):
        self.assertEqual(events_from_logs(['Program data: !!!', 'Program data: ' + base64.b64encode(b'short').decode(), None and 'x']), [])


if __name__ == '__main__':
    unittest.main()


class ConnectViaTest(unittest.TestCase):
    def test_direct_and_through_a_tunnel(self):
        from launch_risk.live import connect_kwargs
        self.assertNotIn('host', connect_kwargs())
        kw = connect_kwargs('127.0.0.1:8900')
        self.assertEqual((kw['host'], kw['port'], kw['proxy']), ('127.0.0.1', 8900, None))
        self.assertNotIn('server_hostname', kw)      # TLS still checks the URL's host


class OldCoinsTest(unittest.TestCase):
    """A coin past keep_s that keeps trading must not come back as an orphan whose trade list grows without end."""
    def test_old_coin_trades_are_ignored(self):
        st = LiveStore(); t0 = 1_000_000.0; m = b58(MINT)
        st.on_notification(note('c', 10, create_ev(), trade_ev(DEV, 1, 1.0, 30e6, 31.0, 1.043e9, 1.0)), t0)
        self.assertIn(m, st.trades)
        for i in range(50):                                   # 3 h later it is still trading
            st.on_notification(note(f'x{i}', 100 + i, trade_ev(B1, 1, 0.1, 3e6, 31.1, 1.04e9, 1.1)), t0 + 3 * 3600 + 10 + i)
        self.assertNotIn(m, st.trades); self.assertNotIn(m, st.created); self.assertIn(m, st.expired)

    def test_orphan_keeps_only_recent_trades(self):
        st = LiveStore(); t0 = 1_000_000.0; m = b58(MINT)
        for i in range(400):                                  # never saw its launch: one trade every 30 s for 3.3 h
            st.on_notification(note(f'o{i}', 100 + i, trade_ev(B1, 1, 0.1, 3e6, 31.1, 1.04e9, 1.1)), t0 + 30 * i)
        L = st.trades[m]
        self.assertGreater(L[0]['t'], t0 + 30 * 399 - 3 * 3600 - 61)    # trimmed to the last 3 h (checked once a minute)
        st.expire_locked(m)                                   # the engine found it too old to adopt
        st.on_notification(note('late', 999, trade_ev(B1, 1, 0.1, 3e6, 31.1, 1.04e9, 1.1)), t0 + 30 * 401)
        self.assertNotIn(m, st.trades)


class LaunchOnlyFeedTest(unittest.TestCase):
    def test_listen_subscribes_to_the_account_given(self):
        import asyncio, json, sys, types
        from launch_risk import live
        sent = []

        class WS:
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            async def send(self, m): sent.append(json.loads(m))
            async def recv(self): raise asyncio.CancelledError
        fake = types.SimpleNamespace(connect=lambda url, **kw: WS())
        old = sys.modules.get('websockets'); sys.modules['websockets'] = fake
        try:
            st = live.LiveStore()
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(live.listen(st, 'wss://x', log=lambda *a: None, account=live.PUMP_MINT_AUTHORITY, gaps=False))
        finally:
            if old is not None: sys.modules['websockets'] = old
        self.assertEqual(sent[0]['params'][0]['mentions'], [live.PUMP_MINT_AUTHORITY])


class OrphanKeepTest(unittest.TestCase):
    def test_orphans_keep_only_the_last_20_minutes(self):
        from launch_risk import live
        st = live.LiveStore(); now = 100_000.0
        st.trades['OLDCOIN'] = [{'t': now - 3000 + k * 10, 'price': 1e-7} for k in range(300)]      # 50 min of trades, still trading
        st.trades['QUIET'] = [{'t': now - 1500, 'price': 1e-7}]                                     # quiet for 25 min
        st._prune(now)
        self.assertNotIn('QUIET', st.trades)
        self.assertGreaterEqual(min(x['t'] for x in st.trades['OLDCOIN']), now - live.ORPHAN_KEEP_S)
