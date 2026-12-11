"""Sample (made-up) ratings to preview the app with --demo. Not real tokens."""
import random, time

SAMPLES = [
    ('very_high', 91, 88, 95, 'SATO', 'Satoshi Email', ['btc_dev_or_og', 'breaking_news'],
     'An early Bitcoin developer just posted a never-seen 2009 email from Satoshi; the token is named after the leaked subject line.', 1_200_000, 18_400, 5_100, 1_300),
    ('high', 74, 78, 68, 'CLOWN', 'Clown Court', ['celebrity_controversy', 'satire_parody'],
     'Satire of a celebrity whose courtroom outburst went viral this morning, drawn as a clown judge.', 310_000, 6_200, 1_400, 520),
    ('high', 67, 72, 59, 'BLOB', 'Blobby the Fish', ['original_meme'],
     'An original hand-drawn character (a sad blobfish in a business suit) with a clear joke about Mondays.', 48_000, 2_100, 380, 140),
    ('regular', 52, 55, 47, 'PENGU2', 'Zoo Penguin Escape', ['animal_story'],
     'A zoo penguin filmed escaping its enclosure; the clip is spreading but two other tokens already use it.', 22_000, 640, 90, 55),
    ('low', 33, 30, 38, 'MOON', 'Moon Doge Inu', ['low_effort'],
     'Generic dog-moon name with an AI image and no story behind it.', 1_900, 22, 4, 9),
    ('very_bad', 12, 15, 8, 'OFFICIAL', 'Official Exchange Token', ['copycat'],
     'Claims to be an official exchange token; the linked post is from an unrelated account. Misleading.', 300, 2, 0, 1),
]


def seed(db):
    if db.feed(limit=1):
        return
    now = time.time(); rnd = random.Random(7)
    for i, (tier, score, story, eng, sym, name, cats, summary, views, likes, reposts, replies) in enumerate(SAMPLES):
        mint = ''.join(rnd.choice('123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz') for _ in range(40)) + 'pump'
        t = now - 60 * (3 + i * 7)
        mc = rnd.uniform(60, 400)
        x = {'kind': 'tweet', 'url': 'https://x.com/example/status/1', 'text': f'(demo) {summary}', 'views': views, 'likes': likes,
             'reposts': reposts, 'replies': replies, 'quotes': reposts // 10, 'created_ts': t - 1800, 'images': [],
             'author': {'name': 'Example account', 'handle': 'example', 'followers': rnd.randint(800, 250_000), 'verified': i < 2}}
        safety = {'passed': True, 'fails': [], 'warnings': [{'code': 'sniped_block0', 'detail': '18.2% sniped in block 0'}] if i == 2 else [],
                  'metrics': {'age_s': 420 + i * 60, 'mc_sol': round(mc, 1), 'n_trades': 300 + i * 40, 'unique_buyers': 120 - i * 10,
                              'top10_pct': round(rnd.uniform(14, 30), 1), 'bundle_pct': round(rnd.uniform(0, 20), 1), 'dev_hold_pct': round(rnd.uniform(0, 5), 1),
                              'creator_tokens_24h': 0, 'from_peak_pct': -round(rnd.uniform(5, 30), 1),
                              'volume_10m': {'trades': 220, 'unique_buyers': 95, 'top3_volume_share': 0.21, 'roundtrip_volume_share': 0.08,
                                             'buyers_per_trade': 0.43, 'dust_trade_share': 0.06, 'repeated_size_share': 0.04, 'volume_sol': 85.3}}}
        nar = {'summary': summary, 'categories': cats, 'people_mentioned': [], 'originality': max(1, story // 10), 'virality': max(1, story // 11),
               'timeliness': max(1, story // 12), 'clarity': max(1, story // 10), 'is_copycat': 'copycat' in cats,
               'red_flags': ['fake official claim'] if tier == 'very_bad' else [], 'story_score': story,
               'reasoning': '(demo data) ' + summary}
        eid = db.add_eval({'mint': mint, 'symbol': sym, 'name': name, 'created_t': t - 400, 'evaluated_t': t, 'status': 'rated', 'tier': tier,
                           'score': score, 'story_score': story, 'engagement_score': eng, 'safety_passed': True, 'alerted': score >= 65,
                           'data': {'narrative': nar, 'engagement': {'score': eng, 'parts': {}, 'flags': []}, 'x': x, 'safety': safety,
                                    'meta': {'description': '', 'links': {'twitter': x['url']}}, 'demo': True}})
        db.set_outcome(eid, {'mc_at_rating_sol': round(mc, 1), 'peak_mc_1h_sol': round(mc * (1 + score / 60), 1), 'mc_now_sol': round(mc * (0.4 + score / 90), 1),
                             'peak_x': round(1 + score / 60, 2), 'now_x': round(0.4 + score / 90, 2), 'trough_x': 0.7, 'minutes': 60, 'final': True})
    db.add_eval({'mint': 'demoBlocked' + 'x' * 30, 'symbol': 'RUG', 'name': 'Bundled token', 'created_t': now - 900, 'evaluated_t': now - 600,
                 'status': 'blocked', 'safety_passed': False, 'data': {'safety': {'passed': False, 'fails': [{'code': 'bundled_launch', 'detail': '52% bundled'}]}}})
