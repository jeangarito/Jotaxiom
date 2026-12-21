"""No X link in the launch metadata: the X account GMGN knows ($DMR: added later by the dev) lets the coin be rated."""
import asyncio, os, tempfile, time, unittest
from tests.helpers import cfg, organic_trades, FakeStore
from tests.test_engine_app import FakeX, FakeJudge, FakeNotifier
from narrative_alerts.db import DB
from narrative_alerts.engine import Engine
from narrative_alerts.gmgn import GMGN, x_from

INFO = {'code': 0, 'message': 'success', 'data': {
    'address': 'MINT1', 'symbol': 'DMR',
    'link': {'twitter_username': 'DeadManRolln', 'website': 'https://www.deadmanrolln.fun/'},
    'stat': {'top_bundler_trader_percentage': '0.2892', 'bot_degen_rate': '0.4357', 'fresh_wallet_rate': '0.1212',
             'creator_created_count': 2, 'top_10_holder_rate': '0.2057'}}}


class Resp:
    def __init__(self, status, body): self.status_code, self.body = status, body
    def json(self): return self.body


class FakeClient:
    def __init__(self, status=200, body=INFO): self.status, self.body, self.calls = status, body, []
    async def get(self, url, **kw):
        self.calls.append((url, kw)); return Resp(self.status, self.body)


class FlakyClient(FakeClient):
    """401 on the first call, then the normal answer (what an IPv6 connection followed by an IPv4 one looks like)."""
    async def get(self, url, **kw):
        self.calls.append((url, kw)); return Resp(401 if len(self.calls) == 1 else 200, self.body)


class RetryTest(unittest.TestCase):
    def test_one_401_is_retried(self):
        c = FlakyClient(); out = asyncio.run(GMGN(c, 'k').token('M', 1.0))
        self.assertEqual(len(c.calls), 2); self.assertIsNotNone(out)

    def test_two_401_give_up(self):
        c = FakeClient(401, {}); self.assertIsNone(asyncio.run(GMGN(c, 'k').token('M', 1.0))); self.assertEqual(len(c.calls), 2)


class XFromTest(unittest.TestCase):
    def test_forms(self):
        self.assertEqual(x_from('DeadManRolln'), {'kind': 'profile', 'user': 'DeadManRolln', 'url': 'https://x.com/DeadManRolln'})
        self.assertEqual(x_from('@abc_1')['user'], 'abc_1')
        self.assertEqual(x_from('https://x.com/a/status/1234567')['tweet_id'], '1234567')
        self.assertEqual(x_from('i/communities/9876543')['community_id'], '9876543')
        for bad in ('', None, 'not a handle!', 'https://example.com/x'):
            self.assertIsNone(x_from(bad))


class ClientTest(unittest.TestCase):
    def test_reads_x_and_stats_and_caches(self):
        c = FakeClient(); g = GMGN(c, 'k')
        r = asyncio.run(g.token('MINT1', 1000.0))
        self.assertEqual(r['x']['user'], 'DeadManRolln'); self.assertEqual(r['stats']['top_bundler_trader_percentage'], 0.2892)
        url, kw = c.calls[0]
        self.assertTrue(url.endswith('/v1/token/info')); self.assertEqual(kw['headers']['X-APIKEY'], 'k')
        self.assertEqual(kw['params']['address'], 'MINT1')
        asyncio.run(g.token('MINT1', 1300.0)); self.assertEqual(len(c.calls), 1)      # cached for 10 minutes
        asyncio.run(g.token('MINT1', 1700.0)); self.assertEqual(len(c.calls), 2)      # asked again later: the X may be new

    def test_failures_give_none(self):
        self.assertIsNone(asyncio.run(GMGN(FakeClient(429, {}), 'k').token('M', 1.0)))
        self.assertIsNone(asyncio.run(GMGN(FakeClient(200, {'code': 401, 'message': 'bad key'}), 'k').token('M', 1.0)))

        class Boom:
            async def get(self, *a, **k): raise TimeoutError()
        self.assertIsNone(asyncio.run(GMGN(Boom(), 'k').token('M', 1.0)))


async def meta_without_x(client, uri, gw): return {'description': 'd', 'image': '', 'links': {}, 'x': None}


class EngineGMGNTest(unittest.TestCase):
    def setUp(self):
        self.db = DB(os.path.join(tempfile.mkdtemp(), 'g.sqlite'))
        t0 = time.time() - 300
        self.store = FakeStore({'MINT1': t0}, {'MINT1': organic_trades(t0)}, {'MINT1': {'name': 'DeadManRolln', 'symbol': 'DMR', 'uri': 'ipfs://x', 'creator': 'DEV'}})
        import narrative_alerts.engine as eng
        eng.fetch_metadata = meta_without_x

        async def no_image(client, url, *a): return None
        eng.fetch_image = no_image

    def go(self, client, key='k'):
        judge = FakeJudge(60)
        e = Engine(cfg(min_trades=40, min_unique_buyers=20, min_mc_sol=1, gmgn_api_key=key), self.store, self.db, client, FakeX(), judge, FakeNotifier())
        return asyncio.run(e.evaluate('MINT1')), judge

    def test_x_from_gmgn_gets_rated(self):
        row, judge = self.go(FakeClient())
        self.assertEqual(row['status'], 'rated'); self.assertEqual(len(judge.calls), 1)
        m = row['data']['meta']
        self.assertEqual((m['x']['user'], m['x_source']), ('DeadManRolln', 'gmgn')); self.assertEqual(m['gmgn']['bot_degen_rate'], 0.4357)

    def test_gmgn_without_x_still_skipped(self):
        body = {'code': 0, 'data': {'link': {'twitter_username': ''}, 'stat': {'bot_degen_rate': '0.1'}}}
        row, judge = self.go(FakeClient(200, body))
        self.assertIsNone(row); self.assertEqual(judge.calls, [])
        ev = self.db.token('MINT1')[0]; self.assertEqual(ev['status'], 'no_x_link'); self.assertEqual(ev['data']['meta']['gmgn']['bot_degen_rate'], 0.1)

    def test_no_key_no_call(self):
        c = FakeClient(); row, _ = self.go(c, key='')
        self.assertIsNone(row); self.assertEqual(c.calls, [])

    def test_gmgn_down_still_skipped(self):
        row, _ = self.go(FakeClient(500, {}))
        self.assertIsNone(row); self.assertEqual(self.db.token('MINT1')[0]['status'], 'no_x_link')


if __name__ == '__main__':
    unittest.main()
