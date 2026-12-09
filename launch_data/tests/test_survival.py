import gzip, io, json, os, sys, tempfile, unittest
from datetime import datetime, timezone
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from launch_risk import survival as S

T0 = datetime(2026, 11, 10, 5, tzinfo=timezone.utc).timestamp()
DEV, SNIPER, B = 'D' * 44, 'S' * 44, 'B' * 44


def trade(t, slot, mint, buy, tok, wallet, vsol=31.0, rsol=1.0):
    # ['T', t_recv, slot, mint, is_buy, sol_lamports, token_units, wallet, block_ts, vsol, vtok, rsol, rtok, sig]
    return ['T', t, slot, mint, 1 if buy else 0, int(0.5e9), int(tok * 1e6), wallet, int(t), int(vsol * 1e9), int(1e9 * 1e6), int(rsol * 1e9), int(7e8 * 1e6), 'sig']


def write_backup(d):
    sniped, clean, old = 'A' * 40 + 'pump', 'C' * 40 + 'pump', 'O' * 40 + 'pump'
    h1 = [['C', T0, 100, sniped, 'curve', DEV, DEV, 'Sniped', 'SNP', 'uri', 'sig'],
          trade(T0 + 0.1, 100, sniped, True, 30_000_000, DEV),
          trade(T0 + 0.2, 100, sniped, True, 200_000_000, SNIPER),          # 20% in block 0 by another wallet -> 15%+
          ['C', T0 + 10, 150, clean, 'curve', DEV, DEV, 'Clean', 'CLN', 'uri', 'sig'],
          trade(T0 + 10.1, 150, clean, True, 10_000_000, DEV),
          trade(T0 + 60, 300, clean, True, 50_000_000, B),                   # later buyer: block 0 only the creator -> none
          trade(T0 + 61, 301, 'X' * 40 + 'pump', True, 1, B),               # not migrated: ignored
          ['G', T0 + 70, T0 + 71, 'desconexion'], ['P', T0 + 80, 72.0], ['Q', T0 + 81, sniped, 1, 2]]
    h2 = [['M', T0 + 3600, 999, sniped, 'sig'], ['W', T0 + 3601, sniped, 'POOL_A'],
          ['M', T0 + 3700, 1000, clean, 'sig'], ['M', T0 + 3800, 1001, old, 'sig']]   # 'old' was created before the backup
    for name, rows in (('2026-11-10_05.jsonl.gz', h1), ('2026-11-10_06.jsonl.gz', h2)):
        with gzip.open(os.path.join(d, name), 'wt') as f:
            for r in rows: f.write(json.dumps(r) + '\n')
    return sniped, clean, old


class FakeResp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False


def fake_opener(pools, ohlcv):
    calls = []
    def op(req, timeout=20):
        url = req.full_url; calls.append(url)
        assert req.get_header('X-cg-pro-api-key') == 'k'
        if '/tokens/' in url:
            mint = url.split('/tokens/')[1].split('/')[0]
            return FakeResp(json.dumps(pools.get(mint, {'data': []})).encode())
        pool = url.split('/pools/')[1].split('/')[0]
        return FakeResp(json.dumps(ohlcv[pool]).encode())
    op.calls = calls
    return op


def pools_json(addr, dex='pumpswap', liq=1500.0):
    return {'data': [{'attributes': {'address': addr, 'reserve_in_usd': str(liq), 'pool_created_at': 'x'},
                      'relationships': {'dex': {'data': {'id': dex}}}}]}


def ohlcv_json(vol_by_day):
    rows = [[int(datetime.strptime(d, '%Y-%m-%d').replace(tzinfo=timezone.utc).timestamp()), 1, 1, 1, 1, v] for d, v in vol_by_day.items()]
    return {'data': {'attributes': {'ohlcv_list': sorted(rows, reverse=True)}}}


class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.sniped, self.clean, self.old = write_backup(self.d)

    def test_scan_buckets_match_block0_watch_rule(self):
        tok = S.scan([os.path.join(self.d, f) for f in os.listdir(self.d)], log=lambda *a: None)
        self.assertEqual(set(tok), {self.sniped, self.clean, self.old})
        self.assertEqual(tok[self.sniped]['bucket'], '15%+'); self.assertEqual(tok[self.sniped]['pool_hint'], 'POOL_A')
        self.assertEqual(tok[self.clean]['bucket'], 'none'); self.assertEqual(tok[self.clean]['creator'], DEV)
        self.assertEqual(tok[self.old]['bucket'], 'unknown'); self.assertEqual(tok[self.old]['unknown_reason'], 'created_before_backup')

    def test_damaged_files_are_skipped(self):
        import random
        rnd = random.Random(1)
        good = [os.path.join(self.d, f) for f in os.listdir(self.d)]
        bad1 = os.path.join(self.d, '2026-11-09_01.jsonl.gz'); bad2 = os.path.join(self.d, '2026-11-09_02.jsonl.gz')
        with gzip.open(bad1, 'wt') as g:
            for i in range(20000): g.write(json.dumps(['P', i, rnd.random()]) + '\n')
        raw = bytearray(open(bad1, 'rb').read()); raw[len(raw) // 2: len(raw) // 2 + 64] = bytes(64); open(bad1, 'wb').write(bytes(raw))
        open(bad2, 'wb').write(bytes(raw[:len(raw) // 3]))                    # cut off
        S.BAD_FILES.clear()
        tok = S.scan(good + [bad1, bad2], log=lambda *a: None)
        self.assertEqual(set(tok), {self.sniped, self.clean, self.old}); self.assertEqual(S.BAD_FILES, {bad1, bad2})

    def test_non_sol_curve_gets_a_bucket(self):
        m = 'N' * 40 + 'pump'
        rows = [['C', T0, 100, m, 'curve', DEV, DEV, 'Usd', 'USD', 'uri', 'sig'],
                trade(T0 + 0.1, 100, m, True, 80_000_000, SNIPER, vsol=2.5, rsol=0.2),   # 8% in block 0, curve not quoted in SOL
                ['M', T0 + 999, 101, m, 'sig']]
        f = os.path.join(self.d, '2026-11-10_07.jsonl.gz')
        with gzip.open(f, 'wt') as g:
            for r in rows: g.write(json.dumps(r) + '\n')
        tok = S.scan([f], log=lambda *a: None)
        self.assertEqual(tok[m]['bucket'], '5-15%'); self.assertEqual(tok[m]['curve'], 'other')

    def test_compact_accumulator_matches_full_list(self):
        import random
        rnd = random.Random(7)
        for _ in range(300):
            ct = T0; L = []; t = ct + rnd.choice([0.05, 0.3, 7.0]); slot = 500
            for k in range(rnd.randint(0, 40)):
                if rnd.random() < 0.3: slot += rnd.randint(1, 3); t += rnd.random() * 30
                L.append({'t': t, 'slot': slot, 'wallet': rnd.choice([DEV, SNIPER, B]), 'side': rnd.choice(['buy', 'sell']),
                          'sol': 0.1, 'tokens': rnd.random() * 1e8, 'price': rnd.random() * 1e-6, 'sol_curve': True})
            acc = S._Acc()
            for x in L: acc.add(x)
            self.assertEqual(S.bucket_of(ct, L, DEV)[:2], S.bucket_of(ct, acc.trades(ct), DEV)[:2])

    def test_enrich_and_report(self):
        tok = S.scan([os.path.join(self.d, f) for f in os.listdir(self.d)], log=lambda *a: None)
        now = T0 + 20 * 86400
        op = fake_opener({self.sniped: pools_json('PA'), self.clean: pools_json('PC'), self.old: pools_json('PO', dex='pump-fun')},
                         {'PA': ohlcv_json({'2026-11-10': 50000, '2026-11-11': 3000, '2026-11-13': 0.001}),
                          'PC': ohlcv_json({'2026-11-10': 9000, '2026-11-11': 5000, '2026-11-13': 2000, '2026-11-17': 1500})})
        cg = S.CoinGecko('k', per_minute=60000, opener=op)
        cache = S.enrich(tok, {}, cg, now=now, log=lambda *a: None)
        self.assertEqual(cache[self.old]['status'], 'no_pumpswap_pool')
        self.assertEqual(len(op.calls), 5)                                    # 3 pool lookups + 2 OHLCV
        r = S.survival_report(tok, cache, now=now)
        a = r['survival']['all']
        self.assertEqual(a['15%+']['1']['alive_1000'], 1); self.assertEqual(a['15%+']['3']['alive_1000'], 0)   # dust on day 3 does not count
        self.assertEqual(a['none']['3']['alive_1000'], 1); self.assertEqual(a['none']['7']['alive_1000'], 1)
        self.assertEqual(a['none']['14']['alive_100'], 0)
        self.assertEqual(a['none']['30']['n'], 0)                             # day 30 not complete yet: not counted
        self.assertEqual(r['counts']['no_pumpswap_pool'], 1); self.assertEqual(r['counts']['checked'], 2)
        self.assertEqual(r['survival']['after_fee']['none']['1']['n'], 0)     # created before the fee day

    def test_refetch_only_on_new_milestone(self):
        tok = S.scan([os.path.join(self.d, f) for f in os.listdir(self.d)], log=lambda *a: None)
        op = fake_opener({self.sniped: pools_json('PA'), self.clean: pools_json('PC')}, {'PA': ohlcv_json({}), 'PC': ohlcv_json({})})
        cg = S.CoinGecko('k', per_minute=60000, opener=op)
        cache = S.enrich(tok, {}, cg, now=T0 + 5 * 86400, log=lambda *a: None); n = len(op.calls)
        S.enrich(tok, cache, cg, now=T0 + 5.5 * 86400, log=lambda *a: None)
        self.assertEqual(len(op.calls), n)                                    # same milestone: nothing fetched
        S.enrich(tok, cache, cg, now=T0 + 8.5 * 86400, log=lambda *a: None)
        self.assertEqual(len(op.calls), n + 3)                                # day 7 complete: OHLCV only for the 2 (pool cached) + 1 retry of the no-pool token after 3 days

    def test_timeouts_skip_token_and_retry_next_run(self):
        import urllib.error
        from unittest import mock
        tok = S.scan([os.path.join(self.d, f) for f in os.listdir(self.d)], log=lambda *a: None)
        good = fake_opener({self.sniped: pools_json('PA'), self.clean: pools_json('PC')}, {'PA': ohlcv_json({}), 'PC': ohlcv_json({})})
        def flaky(req, timeout=20):
            if '/pools/PA/' in req.full_url: raise urllib.error.HTTPError(req.full_url, 408, 'Request Timeout', {}, None)
            return good(req, timeout)
        with mock.patch.object(S.time, 'sleep'):
            cache = S.enrich(tok, {}, S.CoinGecko('k', per_minute=60000, opener=flaky), now=T0 + 5 * 86400, log=lambda *a: None)
        self.assertEqual(cache[self.sniped]['status'], 'pending'); self.assertEqual(cache[self.sniped]['pool']['address'], 'PA')
        self.assertEqual(cache[self.clean]['status'], 'ok')
        self.assertEqual(S.survival_report(tok, cache, now=T0 + 5 * 86400)['counts']['waiting'], 1)
        with mock.patch.object(S.time, 'sleep'):
            cache = S.enrich(tok, cache, S.CoinGecko('k', per_minute=60000, opener=good), now=T0 + 5 * 86400, log=lambda *a: None)
        self.assertEqual(cache[self.sniped]['status'], 'ok')

    def test_auth_error_stops_the_run(self):
        import urllib.error
        tok = S.scan([os.path.join(self.d, f) for f in os.listdir(self.d)], log=lambda *a: None)
        def denied(req, timeout=20): raise urllib.error.HTTPError(req.full_url, 401, 'Unauthorized', {}, None)
        with self.assertRaises(urllib.error.HTTPError):
            S.enrich(tok, {}, S.CoinGecko('k', per_minute=60000, opener=denied), now=T0 + 5 * 86400, log=lambda *a: None)

    def test_budget_stops_cleanly(self):
        tok = S.scan([os.path.join(self.d, f) for f in os.listdir(self.d)], log=lambda *a: None)
        op = fake_opener({self.sniped: pools_json('PA'), self.clean: pools_json('PC')}, {'PA': ohlcv_json({}), 'PC': ohlcv_json({})})
        cache = S.enrich(tok, {}, S.CoinGecko('k', per_minute=60000, max_calls=2, opener=op), now=T0 + 5 * 86400, log=lambda *a: None)
        self.assertEqual(len(op.calls), 2); self.assertEqual(len(cache), 1)


def synthetic_report(now=None):
    """150 'none' tokens of which 30 trade $5k on day 7, 150 '15%+' tokens of which 3 do, plus 5 '5-15%' (few tokens)."""
    now = now or T0 + 40 * 86400; tok, cache = {}, {}
    for b, n, alive in (('none', 150, 30), ('15%+', 150, 3), ('5-15%', 5, 1)):
        for i in range(n):
            m = f'{b}{i}'.ljust(40, 'x') + 'pump'; tm = T0 + i * 600
            tok[m] = {'migrated_t': tm, 'created_t': tm - 3600, 'creator': DEV, 'symbol': f'<S{i}>', 'bucket': b, 'unknown_reason': None, 'curve': 'sol', 'pool_hint': None}
            vol = {S._day(tm, d): (5000.0 if i < alive else 0.5) for d in S.DAYS}
            cache[m] = {'status': 'ok', 'pool': {'address': 'P' + m[:10], 'created': 'x', 'liquidity_usd': 1500.0}, 'daily_volume_usd': vol, 'fetched': now}
    return S.survival_report(tok, cache, now=now)


class Plans(unittest.TestCase):
    def test_demo_and_pro_keys_use_their_own_host_and_header(self):
        import io
        seen = []
        def op(req, timeout):
            seen.append((req.full_url, {k.lower(): v for k, v in req.header_items()})); return io.BytesIO(b'{}')
        for plan, host, hdr in (('pro', 'pro-api.coingecko.com', 'x-cg-pro-api-key'), ('demo', '//api.coingecko.com', 'x-cg-demo-api-key')):
            S.CoinGecko('k', per_minute=60000, opener=op, plan=plan).get('/pools/x')
            url, h = seen[-1]
            self.assertIn(host, url); self.assertEqual(h.get(hdr), 'k'); self.assertEqual(len([k for k in h if k.startswith('x-cg')]), 1)


class Page(unittest.TestCase):
    def test_page_states_finding_and_credits_coingecko(self):
        from launch_risk.survival_page import survival_html, insight
        r = synthetic_report()
        head, detail = insight(r)
        self.assertIn('sniped 15%+ in block 0 survive 10x less often', head); self.assertIn('on day 7', head)
        self.assertIn('2.0%', head); self.assertIn('20.0%', head); self.assertIn('Median minutes from creation to migration: none 60', detail)
        h = survival_html(r, meta={'damaged_files_skipped': ['2026-11-02_00.jsonl.gz']})
        self.assertIn('Data provided by CoinGecko', h); self.assertIn('few tokens', h); self.assertIn('2026-11-02_00', h)
        self.assertIn('&lt;S0&gt;', h); self.assertNotIn('<S0>', h)                 # token symbols are escaped
        self.assertIn('geckoterminal.com/solana/pools/', h)

    def test_small_difference_is_not_called_a_finding(self):
        from launch_risk.survival_page import insight
        r = synthetic_report()
        for b in ('0-5%', '5-15%'):
            r['survival']['sol_curve_only'][b]['7'].update(n=0, alive_1000=0)
        for b, a in (('15%+', 88), ('none', 83)):                            # real numbers of day 7: 1.7% of 5203 vs 1.3% of 6370
            c = r['survival']['sol_curve_only'][b]['7']; c['n'] = 5203 if b == '15%+' else 6370; c['alive_1000'] = a
            c['alive_1000_pct'] = round(100 * a / c['n'], 1)
        head, detail = insight(r)
        self.assertIn('no clear difference', head + detail)

    def test_finding_always_uses_sol_curves_and_shows_decimals(self):
        from launch_risk.survival_page import survival_html, insight
        r = synthetic_report(); s = r['survival']['sol_curve_only']
        for b, n, a in (('15%+', 5202, 88), ('none', 1292, 84), ('0-5%', 309, 33), ('5-15%', 547, 54)):
            s[b]['7'].update(n=n, alive_1000=a, alive_1000_pct=round(100 * a / n, 1))
        head = insight(r)[0]
        self.assertIn('survive 4.7x less often', head); self.assertIn('1.7%', head)
        r['survival']['all'] = {b: {d: dict(v, alive_1000=0, alive_1000_pct=0.0) for d, v in row.items()} for b, row in s.items()}
        h = survival_html(r, 'all')
        self.assertIn('survive 4.7x less often', h); self.assertIn('The finding above uses SOL curves', h)

    def test_not_enough_data_says_so(self):
        from launch_risk.survival_page import insight
        r = S.survival_report({}, {}, now=T0)
        self.assertIn('Not enough data', insight(r)[0])

    def test_bad_query_params_fall_back(self):
        from launch_risk.survival_page import survival_html
        h = survival_html(synthetic_report(), group='<script>', t=7)
        self.assertNotIn('g=<script>', h); self.assertEqual(h.count('<script>'), 1); self.assertIn('$1,000/day', h)   # only our own script


if __name__ == '__main__':
    unittest.main()
