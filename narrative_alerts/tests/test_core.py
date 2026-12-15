import asyncio, time, unittest
from tests.helpers import cfg, organic_trades, FakeStore
from narrative_alerts.tiers import tier_for, at_least, INFO
from narrative_alerts.metadata import parse_x_link, normalize, gateway_url
from narrative_alerts.xsource import parse_fx_tweet, parse_fx_user
from narrative_alerts.engagement import engagement
from narrative_alerts import safety
from narrative_alerts.engine import combine


class Tiers(unittest.TestCase):
    def test_cut_points_and_colors(self):
        self.assertEqual([tier_for(s) for s in (95, 80, 79.9, 65, 50, 45, 30, 25, 10, 0)],
                         ['very_high', 'very_high', 'high', 'high', 'regular', 'regular', 'low', 'low', 'very_bad', 'very_bad'])
        self.assertEqual({k: v['color'] for k, v in INFO.items()},
                         {'very_high': '#a855f7', 'high': '#3b82f6', 'regular': '#f8fafc', 'low': '#facc15', 'very_bad': '#ef4444'})
        self.assertTrue(at_least('very_high', 'high')); self.assertFalse(at_least('regular', 'high')); self.assertTrue(at_least('high', 'high'))


class Links(unittest.TestCase):
    def test_x_links(self):
        self.assertEqual(parse_x_link('https://x.com/javierthedev/status/2124220370701951123?s=20')['tweet_id'], '2124220370701951123')
        self.assertEqual(parse_x_link('twitter.com/abc/statuses/123456789')['kind'], 'tweet')
        # $gambul on Dec 15: a post link without its author (x.com/i/web/status/ID) was taken for "no X link"
        g = parse_x_link('https://x.com/i/web/status/2132694704303300982')
        self.assertEqual((g['kind'], g['tweet_id'], g['user']), ('tweet', '2132694704303300982', 'i'))
        self.assertEqual(parse_x_link('https://twitter.com/i/status/123456789')['tweet_id'], '123456789')
        self.assertEqual(parse_x_link('https://x.com/i/communities/1891234567890')['kind'], 'community')
        self.assertEqual(parse_x_link('https://x.com/CHEDDOSOl')['user'], 'CHEDDOSOl')
        self.assertIsNone(parse_x_link('https://x.com/search?q=abc'))
        self.assertIsNone(parse_x_link('https://t.me/group'))

    def test_metadata_finds_x_link_anywhere(self):
        m = normalize({'description': 'story here https://x.com/a/status/99999 lol', 'twitter': '', 'website': 'https://news.example'})
        self.assertEqual(m['x']['tweet_id'], '99999')
        self.assertEqual(gateway_url('https://cf-ipfs.com/ipfs/QmAbc', 'https://ipfs.io/ipfs/'), 'https://ipfs.io/ipfs/QmAbc')
        self.assertEqual(gateway_url('ipfs://QmAbc', 'https://gw/ipfs/'), 'https://gw/ipfs/QmAbc')
        from narrative_alerts.metadata import candidate_urls
        self.assertEqual(candidate_urls('https://ipfs.io/ipfs/QmAbc', 'https://a/ipfs/,https://ipfs.io/ipfs/,https://b/ipfs'),
                         ['https://a/ipfs/QmAbc', 'https://b/ipfs/QmAbc'])
        self.assertEqual(candidate_urls('https://j7m.io/metadata/1.json', 'https://a/ipfs/'), ['https://j7m.io/metadata/1.json'])


FX = {'code': 200, 'tweet': {'id': '1', 'url': 'https://x.com/a/status/1', 'text': 'WE GOT THE CHINESE WOJAK', 'created_timestamp': 1_000_000,
      'author': {'name': 'A', 'screen_name': 'a', 'followers': 12000, 'joined': 'Mon Jan 01 00:00:00 +0000 2018'},
      'views': 40000, 'likes': 900, 'retweets': 150, 'replies': 80, 'quotes': 20,
      'media': {'photos': [{'url': 'https://pbs.twimg.com/a.jpg'}]}}}


class XParse(unittest.TestCase):
    def test_tweet(self):
        x = parse_fx_tweet(FX)
        self.assertEqual((x['views'], x['likes'], x['reposts'], x['replies']), (40000, 900, 150, 80))
        self.assertEqual(x['author']['followers'], 12000); self.assertEqual(x['images'], ['https://pbs.twimg.com/a.jpg'])
        self.assertIsNone(parse_fx_tweet({'code': 404}))

    def test_user(self):
        u = parse_fx_user({'user': {'name': 'N', 'screen_name': 'n', 'followers': 50, 'tweets': 3, 'description': 'bio'}})
        self.assertEqual((u['kind'], u['author']['followers']), ('profile', 50))


class Engagement(unittest.TestCase):
    def test_bigger_is_better_and_bought_views_penalized(self):
        now = 1_000_000 + 1800
        small = engagement(parse_fx_tweet({**FX, 'tweet': {**FX['tweet'], 'views': 800, 'likes': 10, 'retweets': 1, 'replies': 2, 'quotes': 0}}), now=now)
        big = engagement(parse_fx_tweet(FX), now=now)
        fake = engagement(parse_fx_tweet({**FX, 'tweet': {**FX['tweet'], 'views': 400000, 'likes': 30, 'retweets': 300, 'replies': 5, 'quotes': 0}}), now=now)
        self.assertLess(small['score'], big['score'])
        self.assertIn('views_without_interaction', fake['flags']); self.assertIn('more_reposts_than_likes', fake['flags'])
        self.assertIsNone(engagement(None)['score'])
        self.assertLessEqual(engagement({'kind': 'profile', 'author': {'followers': 10**7}, 'tweets': 10**5})['score'], 60)


class Safety(unittest.TestCase):
    def test_organic_passes(self):
        t0 = time.time() - 300; tr = organic_trades(t0)
        r = safety.evaluate(tr, t0 + 260, 'DEV', cfg())
        self.assertTrue(r['passed'], r['fails'])

    def test_wash_trading_and_few_wallets_fail(self):
        t0 = time.time() - 300; tr = organic_trades(t0, n=30)
        for i in range(100):     # 3 wallets ping-ponging
            w = f'BOT{i % 3}'; side = 'buy' if i % 2 == 0 else 'sell'
            tr.append({'t': t0 + 70 + i, 'slot': 200 + i, 'wallet': w, 'side': side, 'sol': 2.0, 'tokens': 2.0 / 4e-8, 'price': 4e-8})
        codes = {f['code'] for f in safety.evaluate(tr, t0 + 200, 'DEV', cfg())['fails']}
        self.assertTrue({'wash_trading', 'volume_from_few_wallets'} <= codes, codes)

    def test_rug_signals(self):
        t0 = time.time() - 300; tr = organic_trades(t0)
        tr[0]['tokens'] = 200_000_000       # creator holds 20%
        r = safety.evaluate(tr, t0 + 260, 'DEV', cfg(), creator_tokens_24h=9, creator_history={'creator_sold_90pct_in_20m': 5},
                            mint={'ok': True, 'mint_authority': 'X', 'freeze_authority': None, 'dangerous_extensions': ['permanentDelegate']})
        codes = {f['code'] for f in r['fails']}
        self.assertTrue({'dev_holds_too_much', 'serial_launcher', 'creator_dumps_history', 'mint_authority_active', 'dangerous_token_extensions'} <= codes, codes)

    def test_dump_and_dust(self):
        t0 = time.time() - 300; tr = organic_trades(t0)
        p = tr[-1]['price'] * 0.2
        tr += [{'t': t0 + 250 + i * 0.1, 'slot': 900 + i, 'wallet': f'D{i}', 'side': 'buy', 'sol': 0.001, 'tokens': 0.001 / p, 'price': p} for i in range(300)]
        codes = {f['code'] for f in safety.evaluate(tr, t0 + 290, 'DEV', cfg())['fails']}
        self.assertIn('already_dumped', codes); self.assertIn('dust_trade_spam', codes)


class Combine(unittest.TestCase):
    def test_story_led_score(self):
        c = cfg()
        self.assertEqual(combine(80, 50, {}, c), 80.0)            # average engagement: story as is
        self.assertEqual(combine(80, 10, {}, c), 67.2)            # strong story, tiny fresh post: still blue (High)
        self.assertEqual(combine(80, 100, {}, c), 96.0)
        self.assertEqual(combine(80, None, {}, c), 68.0)
        self.assertEqual(combine(24, 2.9, {'red_flags': ['a', 'b', 'c']}, c), 19.5)   # flags not subtracted twice (was 0.6)
        self.assertEqual(combine(95, 95, {'is_copycat': True}, c), 44)


class LinkedSource(unittest.TestCase):
    def test_small_dev_post_scored_by_linked_viral_post(self):
        from narrative_alerts.xsource import linked_status
        now = 1_000_000 + 1800
        dev = parse_fx_tweet({'tweet': {**FX['tweet'], 'id': '5', 'text': 'NEW BABY MONKEY going viral https://x.com/zoo_official/status/777777',
                                        'views': 43, 'likes': 0, 'retweets': 0, 'replies': 0, 'quotes': 0, 'author': {'followers': 50}}})
        self.assertEqual(linked_status(dev)['tweet_id'], '777777')
        own = engagement(dev, now=now)['score']
        dev['source_post'] = parse_fx_tweet(FX)
        e = engagement(dev, now=now)
        self.assertGreater(e['score'], own); self.assertIn('scored_from_linked_source_post', e['flags'])


class EnvComments(unittest.TestCase):
    def test_inline_comments_ignored(self):
        import os
        from narrative_alerts.config import Config
        os.environ['ANTHROPIC_MODEL'] = 'claude-opus-5-5     # cheaper: sonnet'
        os.environ['MIN_TRADES'] = '40 # comment'
        try:
            c = Config(); self.assertEqual((c.anthropic_model, c.min_trades), ('claude-opus-5-5', 40))
        finally:
            del os.environ['ANTHROPIC_MODEL'], os.environ['MIN_TRADES']
