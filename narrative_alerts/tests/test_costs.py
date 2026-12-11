import asyncio, os, tempfile, time, unittest
from types import SimpleNamespace
from tests.helpers import cfg, organic_trades, FakeStore
from tests.test_engine_app import FakeX, FakeJudge, FakeNotifier, no_meta
from narrative_alerts.db import DB
from narrative_alerts.engine import Engine
from narrative_alerts.narrative import call_cost
import narrative_alerts.engine as eng


class CostJudge(FakeJudge):
    async def judge(self, ctx, images):
        r = await super().judge(ctx, images); self.last_cost = {'model': 'claude-opus-5-5', 'usd': 0.02}; return r


class CostTest(unittest.TestCase):
    def setUp(self):
        eng.fetch_metadata = no_meta

        async def no_image(*a): return None
        eng.fetch_image = no_image
        self.db = DB(os.path.join(tempfile.mkdtemp(), 'c.sqlite')); t0 = time.time() - 300
        meta = lambda n: {'name': n, 'symbol': n[:4].upper(), 'uri': 'ipfs://x', 'creator': 'DEV' + n}
        self.store = FakeStore({'ORIG': t0, 'COPY': t0 + 30}, {'ORIG': organic_trades(t0), 'COPY': organic_trades(t0 + 30, creator='DEVCOPY')},
                               {'ORIG': meta('Clown Court'), 'COPY': meta('Clown Kourt')})

    def engine(self, score=90, **kw):
        self.judge = CostJudge(score)
        return Engine(cfg(min_trades=40, min_unique_buyers=20, min_mc_sol=1, reeval_after_s=0, **kw), self.store, self.db, None, FakeX(), self.judge, FakeNotifier())

    def test_price_math(self):
        u = SimpleNamespace(input_tokens=3000, output_tokens=500, cache_read_input_tokens=0, cache_creation_input_tokens=0)
        self.assertAlmostEqual(call_cost('claude-opus-5-5', u)['usd'], 0.022)
        self.assertAlmostEqual(call_cost('claude-haiku-5-5', u)['usd'], 0.00055)

    def test_later_copy_skipped_original_kept_and_cost_saved(self):
        e = self.engine()
        asyncio.run(e.evaluate('ORIG')); asyncio.run(e.evaluate('COPY'))
        self.assertEqual(len(self.judge.calls), 1)                          # the copy did not reach Claude
        self.assertEqual(self.db.token('COPY')[0]['status'], 'copy_skipped')
        self.assertEqual(self.db.token('ORIG')[0]['data']['claude']['usd'], 0.02)
        asyncio.run(e.evaluate('ORIG'))                                     # the original is still read again
        self.assertEqual(len(self.judge.calls), 2)
        self.assertEqual(self.db.claude_usd(0), {'calls': 2, 'usd': 0.04})

    def test_no_reread_when_far_from_alert_and_daily_cap(self):
        e = self.engine(score=20)
        asyncio.run(e.evaluate('ORIG'))
        self.assertNotIn('ORIG', e.candidates(time.time()))                 # scored ~18: not worth a second read
        capped = self.engine(max_claude_usd_per_day=0.01)
        self.assertFalse(capped._claude_budget_ok(time.time()))             # 0.02 already spent today


if __name__ == '__main__':
    unittest.main()
