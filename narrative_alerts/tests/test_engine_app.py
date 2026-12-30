import asyncio, os, tempfile, time, unittest
from tests.helpers import cfg, organic_trades, FakeStore
from narrative_alerts.db import DB
from narrative_alerts.engine import Engine
from narrative_alerts.narrative import NarrativeRead, build_context, NarrativeJudge
from narrative_alerts.notify import alert_text
from narrative_alerts.xsource import parse_fx_tweet
from tests.test_core import FX


class FakeX:
    async def read(self, link): return parse_fx_tweet({**FX, 'tweet': {**FX['tweet'], 'created_timestamp': time.time() - 900}})
    async def mentions(self, mint, sym): return None


class FakeJudge:
    def __init__(self, score): self.score, self.calls = score, []
    async def judge(self, ctx, images):
        self.calls.append(ctx)
        return NarrativeRead(summary='Satire of a viral celebrity moment', categories=['celebrity_controversy', 'satire_parody'], people_mentioned=['Someone'],
                             originality=8, virality=9, timeliness=9, clarity=9, meme_appeal=5, is_copycat=False, red_flags=[], story_score=self.score, reasoning='clear and timely')


class FakeNotifier:
    def __init__(self): self.sent = []
    async def alert(self, ev): self.sent.append(ev); return {'push': 1, 'telegram': 1}


async def no_meta(client, uri, gw): return {'description': 'd', 'image': '', 'links': {'twitter': 'https://x.com/a/status/1'},
                                            'x': {'kind': 'tweet', 'user': 'a', 'tweet_id': '1', 'url': 'https://x.com/a/status/1'}}


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.db = DB(os.path.join(self.tmp, 't.sqlite'))
        t0 = time.time() - 300
        self.store = FakeStore({'MINT1': t0}, {'MINT1': organic_trades(t0)}, {'MINT1': {'name': 'Clown Court', 'symbol': 'CLOWN', 'uri': 'ipfs://x', 'creator': 'DEV'}})
        import narrative_alerts.engine as eng
        eng.fetch_metadata = no_meta

        async def no_image(client, url, *a): return None
        eng.fetch_image = no_image

    def run_engine(self, score, **kw):
        notifier, judge = FakeNotifier(), FakeJudge(score)
        e = Engine(cfg(min_trades=40, min_unique_buyers=20, min_mc_sol=1, **kw), self.store, self.db, None, FakeX(), judge, notifier)
        cands = e.candidates(time.time())
        self.assertEqual(cands, ['MINT1'])
        row = asyncio.run(e.evaluate('MINT1'))
        return e, row, notifier, judge

    def test_memory_stats_counts_what_is_held(self):
        e, row, notifier, judge = self.run_engine(9)
        ms = e.memory_stats()
        self.assertEqual(ms['store_created'], len(self.store.created)); self.assertGreater(ms['store_trades_rows'], 0)

    def test_high_story_alerts_once(self):
        e, row, notifier, judge = self.run_engine(90)
        self.assertEqual(row['status'], 'rated'); self.assertIn(row['tier'], ('very_high', 'high'))
        self.assertEqual(len(notifier.sent), 1)
        self.assertEqual(judge.calls[0]['x']['views'], 40000)
        self.assertEqual(self.db.feed()[0]['mint'], 'MINT1')
        self.assertEqual(e.candidates(time.time()), [])      # re-evaluated only after REEVAL_AFTER_MIN
        e.update_outcomes(time.time()); self.assertIsNotNone(self.db.token('MINT1')[0]['outcome'])
        txt = alert_text(row, cfg().pump_url('MINT1')); self.assertIn('$CLOWN', txt)
        self.assertIn('href="https://pump.fun/coin/MINT1"><b>See on pump</b>', txt); self.assertIn('jotax5 in the pump app', alert_text(row, 'u', 'jotax5'))
        self.assertEqual(cfg(pump_link='https://pump.fun/coin/{mint}?ref=jotax5').pump_url('M'), 'https://pump.fun/coin/M?ref=jotax5')

    def test_x_account_warning_reaches_claude_and_the_call(self):
        import tests.test_engine_app as me
        real = me.FakeX.read
        async def bought(self_, link):
            x = await real(self_, link); x['likes'] = 3; return x      # 12,000 followers, 3 likes
        me.FakeX.read = bought
        try:
            _e, row, _n, judge = self.run_engine(90)
        finally:
            me.FakeX.read = real
        self.assertIn('x_followers_mismatch', [w['code'] for w in row['data']['safety']['warnings']])
        self.assertIn('followers look bought', judge.calls[0]['x']['account_warnings'][0])
        self.assertIn('X account', alert_text(row, 'u'))

    def test_weak_story_no_alert(self):
        _e, row, notifier, _j = self.run_engine(15)
        self.assertIn(row['tier'], ('low', 'very_bad', 'regular')); self.assertEqual(notifier.sent, [])

    def test_unsafe_never_reaches_claude(self):
        self.store.trades['MINT1'][0]['tokens'] = 300_000_000    # creator holds 30%
        _e, row, notifier, judge = self.run_engine(99)
        self.assertIsNone(row); self.assertEqual(judge.calls, []); self.assertEqual(notifier.sent, [])
        self.assertEqual(self.db.token('MINT1')[0]['status'], 'blocked')


class JudgeTest(unittest.TestCase):
    def test_parse_call_shape_and_clamping(self):
        captured = {}

        class Resp:
            stop_reason = 'end_turn'
            parsed_output = NarrativeRead(summary='s', categories=['original_meme'] * 5, people_mentioned=[], originality=14, virality=-2, timeliness=5,
                                          clarity=5, meme_appeal=5, is_copycat=False, red_flags=[], story_score=130, reasoning='r')

        class Msgs:
            async def parse(self, **kw): captured.update(kw); return Resp()

        class Client:
            messages = Msgs()
            class beta: messages = Msgs()

        j = NarrativeJudge('claude-opus-5-5', 'low', client=Client())
        r = asyncio.run(j.judge(build_context({'name': 'n', 'symbol': 's'}, None, None, {}), []))
        self.assertEqual((r.originality, r.virality, r.story_score, len(r.categories)), (10, 0, 100, 3))
        self.assertEqual(captured['model'], 'claude-opus-5-5'); self.assertEqual(captured['fallbacks'], 'default')
        self.assertIs(captured['output_format'], NarrativeRead); self.assertIn('untrusted', captured['system'])
        captured.clear(); asyncio.run(NarrativeJudge('claude-haiku-5-5', client=Client()).judge({}, []))
        self.assertNotIn('fallbacks', captured)

    def test_unreadable_reply_is_a_failed_read(self):
        class Msgs:
            async def parse(self, **kw): raise ValueError('Invalid JSON: EOF while parsing a string')

        class Client:
            messages = Msgs()

        self.assertIsNone(asyncio.run(NarrativeJudge('claude-haiku-5-5', client=Client()).judge({}, [])))


class AppTest(unittest.TestCase):
    def test_api(self):
        from fastapi.testclient import TestClient
        from narrative_alerts.app import create_app
        from narrative_alerts.demo import seed
        tmp = tempfile.mkdtemp(); db = DB(os.path.join(tmp, 'a.sqlite')); seed(db)
        c = TestClient(create_app(cfg(admin_token=''), db))
        self.assertEqual(c.get('/').status_code, 200); self.assertEqual(c.head('/').status_code, 200)
        conf = c.get('/api/config').json(); self.assertEqual((conf['pump_link'], conf['pump_ref_code']), ('https://pump.fun/coin/{mint}', 'jotax5'))
        self.assertEqual([t['key'] for t in conf['tiers']], ['very_high', 'high', 'regular', 'low', 'very_bad'])
        items = c.get('/api/feed').json()['items']; self.assertEqual(len(items), 6)
        self.assertEqual({i['tier'] for i in c.get('/api/feed?tier=very_high,high').json()['items']}, {'very_high', 'high'})
        self.assertEqual(len(c.get('/api/feed?include_unsafe=1').json()['items']), 6)   # blocked rows are not "rated"
        self.assertEqual(c.get('/api/token/' + items[0]['mint']).status_code, 200)
        st = c.get('/api/stats').json(); self.assertEqual(st['tiers'][0]['reached_2x_pct'], 100.0)
        self.assertEqual(c.post('/api/push/subscribe', json={'subscription': {'endpoint': 'http://x'}}).status_code, 400)
        self.assertEqual(c.post('/api/push/subscribe', json={'subscription': {'endpoint': 'https://push.example/1', 'keys': {}}, 'min_tier': 'high'}).json()['ok'], True)
        locked = TestClient(create_app(cfg(admin_token='s3cret'), db))
        self.assertEqual(locked.get('/api/feed').status_code, 401); self.assertEqual(locked.get('/api/feed', headers={'x-access-key': 's3cret'}).status_code, 200)
