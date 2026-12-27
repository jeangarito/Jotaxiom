"""Two warnings from scam patterns: 'nobody has sold yet' (many wallets bought, none sold: honeypot sign) and a bought or recycled
X account (many followers but almost no likes, or a coin-named account created long before the coin)."""
import asyncio, os, tempfile, time, unittest
from tests.helpers import cfg, organic_trades
from tests.test_mc_alerts import McAlerts, Market, Notifier, store_with
from narrative_alerts import safety
from narrative_alerts.db import DB
from narrative_alerts.discord import Discord
from narrative_alerts.notify import mc_alert_text, runner_text

DAY = 86400


def only_buys(t0, n=60, creator='DEV'):
    out = [{'t': t0, 'slot': 100, 'wallet': creator, 'side': 'buy', 'sol': 0.5, 'tokens': 15_000_000, 'price': 3e-8}]
    p = 3e-8
    for i in range(1, n):
        p *= 1.012; sol = 0.1 + (i % 7) * 0.137
        out.append({'t': t0 + 2 * i, 'slot': 105 + i, 'wallet': f'B{i}', 'side': 'buy', 'sol': sol, 'tokens': sol / p, 'price': p})
    return out


class NoSellsTest(unittest.TestCase):
    def test_warns_when_many_buy_and_nobody_sells(self):
        t0 = time.time() - 300; L = only_buys(t0)
        s = safety.evaluate(L, L[-1]['t'] + 1, 'DEV', cfg())
        self.assertTrue(s['passed'])                                   # a warning, not a block
        self.assertIn('no_outside_sells', [w['code'] for w in s['warnings']])
        self.assertEqual(s['metrics']['outside_sellers'], 0)

    def test_creator_selling_does_not_count(self):
        t0 = time.time() - 300; L = only_buys(t0)
        L.append({'t': L[-1]['t'] + 1, 'slot': 999, 'wallet': 'DEV', 'side': 'sell', 'sol': 0.4, 'tokens': 1e6, 'price': L[-1]['price']})
        s = safety.evaluate(L, L[-1]['t'] + 1, 'DEV', cfg())
        self.assertIn('no_outside_sells', [w['code'] for w in s['warnings']])

    def test_no_warning_with_sells_or_few_buyers(self):
        t0 = time.time() - 300
        L = organic_trades(t0, 120)
        self.assertNotIn('no_outside_sells', [w['code'] for w in safety.evaluate(L, L[-1]['t'] + 1, 'DEV', cfg())['warnings']])
        L = only_buys(t0, 20)
        self.assertNotIn('no_outside_sells', [w['code'] for w in safety.evaluate(L, L[-1]['t'] + 1, 'DEV', cfg())['warnings']])

    def test_buying_now_alert_shows_the_line(self):
        t0 = time.time() - 300; L = only_buys(t0, 90)
        db = DB(os.path.join(tempfile.mkdtemp(), 'm.sqlite')); n = Notifier()
        a = McAlerts(cfg(), store_with({'coin': L}, t0), db, n, None, Market())
        # store_with names the creator 'DEVcoin': make the launch buy theirs
        L[0]['wallet'] = 'DEVcoin'
        self.assertEqual(asyncio.run(a.step(L[-1]['t'] + 1)), 1)
        i = n.items[0]
        self.assertIn('no_outside_sells', i['warnings'])
        self.assertIn('Nobody has sold yet', mc_alert_text(i, 'https://pump.fun/coin/coin'))
        self.assertIn('Nobody has sold yet', Discord(cfg(), db, None).mc_alert_embed(i)['description'])


def tweet(followers, likes, age_s=3600, joined_days=30, handle='someone', name='Someone', now=None):
    now = now or time.time()
    return {'kind': 'tweet', 'likes': likes, 'created_ts': now - age_s,
            'author': {'handle': handle, 'name': name, 'followers': followers, 'joined_ts': now - joined_days * DAY}}


class XAccountTest(unittest.TestCase):
    def codes(self, x, symbol='PEPE', name='Pepe Coin', now=None):
        return [w['code'] for w in safety.x_account_warnings(x, symbol, name, now or time.time(), cfg())]

    def test_followers_but_no_likes(self):
        self.assertEqual(self.codes(tweet(20_000, 4)), ['x_followers_mismatch'])
        self.assertEqual(self.codes(tweet(20_000, 40)), [])            # 0.2% of followers liked: normal
        self.assertEqual(self.codes(tweet(800, 0)), [])                # small account: nothing to say
        self.assertEqual(self.codes(tweet(20_000, 4, age_s=120)), [])  # too new to judge

    def test_profile_with_followers_and_no_posts(self):
        now = time.time()
        p = {'kind': 'profile', 'tweets': 3, 'author': {'handle': 'pepecto', 'followers': 12_000, 'joined_ts': now - 5 * DAY}}
        self.assertEqual(self.codes(p, now=now), ['x_followers_mismatch'])
        p['tweets'] = 400
        self.assertEqual(self.codes(p, now=now), [])

    def test_old_account_named_after_the_coin(self):
        x = tweet(300, 10, joined_days=3 * 365, handle='PepeCoinSol')
        self.assertEqual(self.codes(x), ['x_account_recycled'])
        self.assertIn('created in', safety.x_account_warnings(x, 'PEPE', 'Pepe Coin', time.time(), cfg())[0]['detail'])
        self.assertEqual(self.codes(tweet(300, 10, joined_days=20, handle='PepeCoinSol')), [])   # a new account for the coin is normal
        self.assertEqual(self.codes(tweet(300, 10, joined_days=3 * 365, handle='elonmusk')), [])  # old account not named after it

    def test_other_links_are_not_checked(self):
        self.assertEqual(self.codes({'kind': 'community', 'author': {}}), [])
        self.assertEqual(self.codes(None), [])

    def test_lines_in_posts(self):
        w = safety.x_account_warnings(tweet(20_000, 4), 'PEPE', 'Pepe', time.time(), cfg())
        self.assertIn('followers look bought', safety.warning_lines(w)[0])
        self.assertEqual(safety.warning_lines(['dust_buys']), [])
        i = {'mint': 'M', 'symbol': 'PEPE', 'x': 2.5, 'safety_warnings': ['x_followers_mismatch']}
        self.assertIn('X account', runner_text(i, 'https://pump.fun/coin/M'))
        self.assertIn('X account', Discord(cfg(), DB(os.path.join(tempfile.mkdtemp(), 'd.sqlite')), None).runner_embed(i)['description'])


class RunnerKeepsXWarningsTest(unittest.TestCase):
    def test_recheck_keeps_x_warnings(self):
        from narrative_alerts.runners import RunnerBoard as Runners
        db = DB(os.path.join(tempfile.mkdtemp(), 'r.sqlite'))
        fresh = {'passed': True, 'fails': [], 'warnings': [{'code': 'dev_sold'}], 'fresh': True}
        r = Runners(cfg(), db, None, recheck=lambda m, now: fresh)
        out = r._checked({'mint': 'M', 'safe': True, 'safety_warnings': ['x_account_recycled', 'dust_buys']}, time.time())
        self.assertEqual(out['safety_warnings'], ['dev_sold', 'x_account_recycled'])


if __name__ == '__main__':
    unittest.main()
