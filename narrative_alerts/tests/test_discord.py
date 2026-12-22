"""Discord: each call posted once through the webhook, then after an hour the post is edited with the result and a result line
is added (losers too). Uses a fake Discord (httpx MockTransport)."""
import asyncio, json, os, tempfile, time, unittest
import httpx
from tests.helpers import cfg
from narrative_alerts.db import DB
from narrative_alerts.discord import Discord

HOOK = 'https://discord.com/api/webhooks/123/abc'
FREE = 'https://discord.com/api/webhooks/456/free'


class FakeDiscord:
    def __init__(self): self.reqs = []; self.n = 0
    def __call__(self, req):
        body = json.loads(req.content or b'{}'); self.reqs.append((req.method, str(req.url), body)); self.n += 1
        return httpx.Response(200, json={'id': f'msg{self.n}'})


class FakeMarket:
    def __init__(self): self.mk = {}
    async def tokens_many(self, mints): return {m: self.mk[m] for m in mints if m in self.mk}


def rated(db, t, mint='M1', sym='CLOWN', tier='high'):
    row = {'mint': mint, 'symbol': sym, 'name': 'Clown Court', 'created_t': t - 300, 'evaluated_t': t, 'status': 'rated', 'tier': tier,
           'score': 72.0, 'safety_passed': True, 'sol_usd': 50.0,
           'data': {'narrative': {'summary': 'Satire of a viral moment'}, 'safety': {'metrics': {'mc_sol': 100, 'unique_buyers': 40, 'top10_pct': 18}},
                    'x': {'kind': 'tweet', 'url': 'https://x.com/a/status/1', 'author': {'handle': 'a'}, 'views': 40000, 'likes': 900}}}
    row['id'] = db.add_eval(row); return row


class DiscordTest(unittest.TestCase):
    def setUp(self):
        self.db = DB(os.path.join(tempfile.mkdtemp(), 'd.sqlite')); self.fake = FakeDiscord()
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.fake))
        self.d = Discord(cfg(discord_webhook_url=HOOK, discord_recap_hour_utc=24), self.db, self.client)   # 24 = no recap during these tests

    def test_call_then_result(self):
        now = time.time(); row = rated(self.db, now - 4000)
        self.assertEqual(asyncio.run(self.d.call(row)), 'msg1')
        self.assertIsNone(asyncio.run(self.d.call({**row, 'id': row['id'] + 1})))        # same token re-rated: not reposted
        m, url, body = self.fake.reqs[0]
        self.assertEqual((m, url), ('POST', HOOK + '?wait=true')); self.assertEqual(body['allowed_mentions'], {'parse': []})
        e = body['embeds'][0]; self.assertIn('$CLOWN', e['title']); self.assertIn('jotax5', json.dumps(e)); self.assertIn('$5.0k', json.dumps(e))
        asyncio.run(self.d.results(now)); self.assertEqual(len(self.fake.reqs), 1)        # outcome not final yet
        self.db.set_outcome(row['id'], {'mc_at_rating_sol': 100, 'peak_mc_1h_sol': 250, 'mc_now_sol': 80, 'peak_x': 2.5, 'now_x': 0.8,
                                        'trough_x': 0.6, 'minutes': 60, 'final': True})
        asyncio.run(self.d.results(now))
        (m1, u1, b1), (m2, u2, b2) = self.fake.reqs[1:]
        self.assertEqual((m1, u1), ('PATCH', HOOK + '/messages/msg1'))
        self.assertIn('🔴 Peak **2.5x** · after 1 hour **0.8x** ($5.0k → $4.0k)', json.dumps(b1['embeds'][0], ensure_ascii=False))
        self.assertEqual(m2, 'POST'); self.assertIn('1h result · Narrative call $CLOWN', b2['content'])
        asyncio.run(self.d.results(now + 60)); self.assertEqual(len(self.fake.reqs), 3)  # published once

    def test_lower_tier_call_result_only_edits_the_post(self):
        # with the paid channel taking calls from the first rating, low-tier results edit the post without a second message
        now = time.time(); row = rated(self.db, now - 4000, tier='low')
        asyncio.run(self.d.call(row))
        self.db.set_outcome(row['id'], {'mc_at_rating_sol': 100, 'peak_mc_1h_sol': 150, 'mc_now_sol': 120, 'peak_x': 1.5, 'now_x': 1.2,
                                        'trough_x': 0.9, 'minutes': 60, 'final': True})
        asyncio.run(self.d.results(now))
        self.assertEqual([m for m, _u, _b in self.fake.reqs], ['POST', 'PATCH'])
        self.assertIn('🟢 Peak **1.5x**', json.dumps(self.fake.reqs[1][2]['embeds'][0], ensure_ascii=False))

    def test_runner_peak_and_result(self):
        mk = FakeMarket(); t0 = time.time()
        i = {'mint': 'R1', 'symbol': 'WEIGHTS', 'name': 'weights.sol', 'x': 2.1, 'mc_at_rating_usd': 2800, 'mc_usd': 6000, 'tier': 'very_bad',
             'change_pct': {'h1': 80}, 'liquidity_usd': 20000, 'dex': 'pumpswap'}
        asyncio.run(self.d.runner(i)); asyncio.run(self.d.runner(i)); self.assertEqual(len(self.fake.reqs), 1)
        mk.mk['R1'] = {'mc_usd': 30000}; asyncio.run(self.d.results(t0 + 600, mk))
        mk.mk['R1'] = {'mc_usd': 18000}; asyncio.run(self.d.results(t0 + 3700, mk))
        self.assertIn('🟢 Peak **5.0x** · after 1 hour **3.0x** ($6.0k → $18.0k)', json.dumps(self.fake.reqs[1][2], ensure_ascii=False))
        self.assertIn('Still climbing call $WEIGHTS', self.fake.reqs[2][2]['content'])

    def test_free_channel_gets_results_only(self):
        d = Discord(cfg(discord_webhook_url=HOOK, discord_free_webhook_url=FREE, discord_recap_hour_utc=24), self.db, self.client)
        now = time.time(); row = rated(self.db, now - 4000)
        asyncio.run(d.call(row)); self.assertEqual([u for _, u, _ in self.fake.reqs], [HOOK + '?wait=true'])   # live call: paid only
        self.db.set_outcome(row['id'], {'mc_at_rating_sol': 100, 'peak_mc_1h_sol': 300, 'mc_now_sol': 150, 'peak_x': 3.0, 'now_x': 1.5,
                                        'trough_x': 0.9, 'minutes': 60, 'final': True})
        asyncio.run(d.results(now))
        free = [(m, b) for m, u, b in self.fake.reqs if u == FREE]
        self.assertEqual(len(free), 1); e = free[0][1]['embeds'][0]
        self.assertIn('🏆 Highlight · Narrative call $CLOWN reached 3.0x', e['title']); self.assertIn('Peak **3.0x**', e['description'])
        self.assertIn('DM for access', e['description']); self.assertNotIn('pump.fun/coin', json.dumps(free))

    def test_free_skips_losers_and_daily_recap(self):
        d = Discord(cfg(discord_webhook_url=HOOK, discord_free_webhook_url=FREE, discord_recap_hour_utc=13), self.db, self.client)
        day = 1797206400.0                                        # a midnight UTC
        rows = [rated(self.db, day - 20000 + k * 100, f'M{k}', f'T{k}') for k in range(3)]
        for r in rows: asyncio.run(d.call(r))
        for r, (pk, nw) in zip(rows, ((1.2, 0.5), (2.6, 1.8), (8.1, 0.9))):
            self.db.set_outcome(r['id'], {'mc_at_rating_sol': 100, 'peak_mc_1h_sol': 100 * pk, 'mc_now_sol': 100 * nw, 'peak_x': pk, 'now_x': nw,
                                          'trough_x': 0.4, 'minutes': 60, 'final': True})
        asyncio.run(d.results(day + 3600))                       # before 13:00 UTC: no recap yet
        free = [b for _, u, b in self.fake.reqs if u == FREE]
        self.assertEqual(len(free), 2); self.assertNotIn('$T0', json.dumps(free))     # the 1.2x loser is not a highlight
        asyncio.run(d.results(day + 13 * 3600 + 5)); asyncio.run(d.results(day + 13 * 3600 + 65))
        recaps = [(u, b) for _, u, b in self.fake.reqs if 'Daily recap' in json.dumps(b)]
        self.assertEqual([u for u, _ in recaps], [HOOK, FREE])  # once a day, both channels
        txt = recaps[0][1]['embeds'][0]['description']
        for part in ('Calls: **3**', 'Up after 1 hour: **1**', 'Down: **2**', 'or more: **2**', 'best $T2 **8.1x**', 'Median after 1 hour: **0.9x**'):
            self.assertIn(part, txt)
        self.assertIn('DM for access', recaps[1][1]['embeds'][0]['description'])

    def test_tracking_and_weekly_leaderboard(self):
        BOARD = 'https://discord.com/api/webhooks/789/board'
        d = Discord(cfg(discord_webhook_url=HOOK, discord_leaderboard_webhook_url=BOARD, discord_recap_hour_utc=13), self.db, self.client)
        monday = 1797811200.0                       # Monday 2026-12-21 00:00 UTC
        self.assertEqual(time.gmtime(monday).tm_wday, 0)
        rows = [rated(self.db, monday - 3 * 86400 + k * 3600, f'M{k}', f'T{k}') for k in range(3)]   # $5k calls last Friday
        for r in rows: asyncio.run(d.call(r))
        for r, pk in zip(rows, (1.3, 2.2, 1.1)):
            self.db.set_outcome(r['id'], {'mc_at_rating_sol': 100, 'peak_mc_1h_sol': 100 * pk, 'mc_now_sol': 90, 'peak_x': pk, 'now_x': 0.9,
                                          'trough_x': 0.5, 'minutes': 60, 'final': True})
        mk = FakeMarket(); mk.mk = {'M0': {'mc_usd': 400_000}, 'M1': {'mc_usd': 3_000}}    # T0 ran to 80x two days later
        asyncio.run(d.results(monday - 2 * 86400, mk))
        mk.mk = {'M0': {'mc_usd': 90_000}}                                                      # fell back: the best is kept
        d._track_t = 0; asyncio.run(d.results(monday - 86400, mk))
        mk.mk = {'M0': {'mc_usd': 250}, 'M1': {'mc_usd': 6_000}}                               # T0 rugged since
        asyncio.run(d.results(monday + 13 * 3600 + 1, mk)); asyncio.run(d.results(monday + 13 * 3600 + 61, mk))
        lb = [b for _, u, b in self.fake.reqs if u == BOARD]
        self.assertEqual(len(lb), 1)                                                            # once per week
        txt = lb[0]['embeds'][0]['description']; self.assertIn('Weekly leaderboard', lb[0]['embeds'][0]['title'])
        self.assertTrue(txt.startswith('🥇 [$T0](https://dexscreener.com/solana/M0) **80.0x** best · now 0.05x 🔻'), txt)
        self.assertIn('**2.2x** best · now 1.20x ·', txt); self.assertIn("'now' is the price when this was posted", txt)
        self.assertIn('🥈 [$T1]', txt); self.assertIn('**2.2x**', txt); self.assertIn('narrative call at $5.0k', txt)
        self.assertIn('Calls: **3** · reached 2x or more: **2**', txt); self.assertIn('Down: **3**', txt)

    def test_off_without_webhook(self):
        d = Discord(cfg(), self.db, self.client); self.assertFalse(d.enabled)
        self.assertIsNone(asyncio.run(d.call(rated(self.db, time.time())))); self.assertEqual(self.fake.reqs, [])


if __name__ == '__main__':
    unittest.main()
