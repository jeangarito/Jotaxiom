"""Webacy Benchmark: Webacy's Solana sniper/bundler flags against our on-chain ground truth.

For migrated pump.fun tokens we already know, from our own recorder, how much of the supply other wallets bought in the creation
block (block-0 bucket, the Block 0 Watch rule), and from CoinGecko whether the token still traded on day 1/3/7/14/30 after
migrating (Launch Survival). This adds Webacy's view of the same tokens (GET /trading-lite/{mint}?chain=sol) and asks two things:
  1. Agreement: how often does Webacy's "sniper share at launch" land in the same bucket as our block-0 measurement?
  2. Signal: do tokens Webacy rates as heavily sniped / bundled survive less, and how does that compare with our block-0 buckets
     on the SAME tokens?
Webacy's definitions are its own (its snipers are not limited to block 0), so disagreement is information, not an error.

Steps (resumable, call budget, reuses survival_data/ files):
  fetch   pick a stratified, seeded sample of migrated SOL-curve tokens -> webacy_cache.json (one call per token, kept for good)
  report  join tokens.json + cg_cache.json + webacy_cache.json         -> webacy_bench.json (served by the free /webacy page)
Env: WEBACY_API_KEY (never printed or saved). Demo plan: 500 calls/month at 1 rps, so the default budget is small."""
import argparse, json, os, random, sys, time
from .features import block0_bucket
from .survival import DAYS, MAIN_THRESHOLD, _age_days, _day, _load, _save
from . import webacy

BUCKETS = ('none', '0-5%', '5-15%', '15%+')
BUNDLE_HEAVY = 15.0          # bundler share at launch (%) we call "heavily bundled"; same cut as our heavy block-0 bucket
MIN_N = 30                   # a group needs this many tokens before a survival comparison is stated


# ---------------------------------------------------------------- fetch

def eligible(tokens):
    """Migrated tokens with a known block-0 bucket on a SOL curve (the main view of Launch Survival)."""
    return {m: t for m, t in tokens.items() if t.get('bucket') in BUCKETS and t.get('curve') == 'sol' and t.get('unknown_reason') is None}


def pick(tokens, cache, n, seed=1):
    """Up to n tokens not fetched yet, the same number from each block-0 bucket where possible (heavily sniped tokens are only
    ~15% of launches; without stratifying, a small budget would leave too few of them to compare). Seeded, so reruns pick the same."""
    rng = random.Random(seed); by = {b: [] for b in BUCKETS}
    for m in sorted(eligible(tokens)):
        if m not in cache: by[tokens[m]['bucket']].append(m)
    for L in by.values(): rng.shuffle(L)
    out = []
    while len(out) < n and any(by.values()):
        for b in BUCKETS:
            if by[b] and len(out) < n: out.append(by[b].pop())
    return out


def fetch(tokens, cache, client, n, now=None, log=print, checkpoint=None, seed=1):
    now = now or time.time(); todo = pick(tokens, cache, n, seed)
    log(f'fetch: {len(todo)} tokens to ask Webacy about ({len(cache)} already cached)')
    for i, m in enumerate(todo):
        try:
            cache[m] = {'status': 'ok', 'fetched': now, **webacy.summarize_trading_lite(client.trading_lite(m, deadline_s=30))}
        except webacy.WebacyError as e:
            if e.status in (401, 403) or e.reason == 'monthly quota used up':
                log(f'fetch: stopped after {i} tokens: {e.reason}'); break
            if e.status in (404, 422): cache[m] = {'status': 'not_analyzed', 'reason': e.reason, 'fetched': now}   # do not pay twice
            else: log(f'fetch: {m[:8]}… skipped ({e.reason}), retried next run')
        if checkpoint and i and i % 25 == 0: checkpoint(cache)
    log(f'fetch: {client.calls} Webacy calls this run')
    return cache


# ---------------------------------------------------------------- report

def _alive(t, cg, d, threshold=MAIN_THRESHOLD):
    """True/False if day d after migration is complete and known; None if not (no pool data yet, too young, no PumpSwap pool)."""
    if not cg or cg.get('status') != 'ok' or _age_days(t['migrated_t'], cg['fetched']) < d + 1: return None
    return cg['daily_volume_usd'].get(_day(t['migrated_t'], d), 0.0) >= threshold


def _rate(xs):
    xs = [x for x in xs if x is not None]
    return {'n': len(xs), 'alive_pct': round(100.0 * sum(xs) / len(xs), 1) if xs else None}


def _z(a, n, b, m):
    if not n or not m: return 0.0
    p = (a + b) / (n + m); se = (p * (1 - p) * (1 / n + 1 / m)) ** 0.5
    return 0.0 if se == 0 else (a / n - b / m) / se


def _compare(yes, no):
    """Survival of two groups at day 7 with a two-proportion z test. Only called a difference with MIN_N+ each side and |z| >= 1.96."""
    a, b = [x for x in yes if x is not None], [x for x in no if x is not None]
    out = {'flagged': _rate(a), 'others': _rate(b), 'z': round(_z(sum(a), len(a), sum(b), len(b)), 2)}
    out['verdict'] = ('not_enough_data' if len(a) < MIN_N or len(b) < MIN_N else
                      'flagged_survive_less' if out['z'] <= -1.96 else 'flagged_survive_more' if out['z'] >= 1.96 else 'no_clear_difference')
    if out['verdict'] in ('flagged_survive_less', 'flagged_survive_more') and out['flagged']['alive_pct']:
        out['ratio'] = round(out['others']['alive_pct'] / out['flagged']['alive_pct'], 1) if out['flagged']['alive_pct'] else None
    return out


def bench_report(tokens, cg_cache, wb_cache, now=None):
    now = now or time.time()
    confusion = {o: {w: 0 for w in BUCKETS + ('missing',)} for o in BUCKETS}
    surv_days = {str(d): {'ours': {b: [] for b in BUCKETS}, 'webacy': {b: [] for b in BUCKETS + ('missing',)}} for d in DAYS}
    heavy = {'ours_15': ([], []), 'webacy_snipers_15': ([], []), 'webacy_bundlers_15': ([], []), 'either_webacy_15': ([], [])}
    counts = {'asked': len(wb_cache), 'analyzed': 0, 'not_analyzed': 0, 'with_survival_day7': 0}
    pairs, examples = [], []
    for m, w in wb_cache.items():
        t = tokens.get(m)
        if not t or t.get('bucket') not in BUCKETS: continue
        if w.get('status') != 'ok': counts['not_analyzed'] += 1; continue
        counts['analyzed'] += 1
        ours, sp, bp = t['bucket'], w['snipers']['launch_supply_pct'], w['bundlers']['launch_supply_pct']
        wb = block0_bucket(sp) if sp is not None else 'missing'
        confusion[ours][wb] += 1
        if sp is not None: pairs.append((ours, sp))
        cg = cg_cache.get(m)
        for d in DAYS:
            a = _alive(t, cg, d); surv_days[str(d)]['ours'][ours].append(a); surv_days[str(d)]['webacy'][wb].append(a)
        a7 = _alive(t, cg, 7)
        if a7 is not None: counts['with_survival_day7'] += 1
        for k, flag in (('ours_15', ours == '15%+'), ('webacy_snipers_15', sp is not None and sp >= 15),
                        ('webacy_bundlers_15', bp is not None and bp >= BUNDLE_HEAVY),
                        ('either_webacy_15', (sp or 0) >= 15 or (bp or 0) >= BUNDLE_HEAVY)):
            heavy[k][0 if flag else 1].append(a7)
        examples.append({'mint': m, 'symbol': t.get('symbol'), 'migrated_utc': _day(t['migrated_t'], 0), 'our_block0_bucket': ours,
                             'webacy_sniper_launch_pct': sp, 'webacy_bundler_launch_pct': bp, 'webacy_confidence': w['snipers'].get('confidence'),
                             'alive_day7': a7})
    rank = {}                                   # interleave buckets so the first rows show every bucket, not just one
    for x in examples: b = x['our_block0_bucket']; rank[b] = rank.get(b, -1) + 1; x['_k'] = (rank[b], BUCKETS.index(b))
    examples = [{k: v for k, v in x.items() if k != '_k'} for x in sorted(examples, key=lambda x: x['_k'])[:200]]
    total = sum(sum(r.values()) for r in confusion.values())
    known = sum(confusion[o][w] for o in BUCKETS for w in BUCKETS)
    same = sum(confusion[b][b] for b in BUCKETS)
    hv = [(o == '15%+', sp >= 15) for o, sp in pairs]
    tp = sum(1 for a, b in hv if a and b); fp = sum(1 for a, b in hv if b and not a); fn = sum(1 for a, b in hv if a and not b)
    return {
        'generated_utc': time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime(now)),
        'counts': counts,
        'agreement': {
            'confusion_ours_vs_webacy': confusion, 'tokens': total, 'with_webacy_sniper_value': known,
            'same_bucket_pct': round(100.0 * same / known, 1) if known else None,
            'heavy_15': {'both': tp, 'only_webacy': fp, 'only_ours': fn,
                         'webacy_catches_pct_of_ours': round(100.0 * tp / (tp + fn), 1) if tp + fn else None,     # recall vs our block 0
                         'ours_among_webacy_pct': round(100.0 * tp / (tp + fp), 1) if tp + fp else None},     # precision vs our block 0
        },
        'survival_by_bucket': {d: {s: {b: _rate(v) for b, v in g.items()} for s, g in x.items()} for d, x in surv_days.items()},
        'heavy_vs_rest_day7': {k: _compare(*v) for k, v in heavy.items()},
        'examples': examples,
        'definition': f'alive on day N = PumpSwap pool traded >= ${MAIN_THRESHOLD} during UTC day (migration day + N), from CoinGecko. '
                      f'Our block-0 bucket = share of supply bought by non-creator wallets in the first-trade slot (Block 0 Watch rule). '
                      f'Webacy bucket = SniperPercentageOnLaunch from /trading-lite, cut at the same points (0, 5, 15%). '
                      f'Heavily bundled = BundlerPercentageOnLaunch >= {BUNDLE_HEAVY:g}%.',
        'sample': 'migrated SOL-curve pump.fun tokens with a known block-0 bucket, the same number per bucket where possible (seeded), '
                  'so bucket shares here are NOT launch base rates.',
        'sources': {'webacy': webacy.ATTRIBUTION, 'coingecko': 'Data provided by CoinGecko (https://www.coingecko.com/en/api)',
                    'solana': 'pump.fun program events recorded by Jotaxiom'},
    }


# ---------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('step', choices=('fetch', 'report', 'all'))
    ap.add_argument('--data', default='survival_data', help='folder with tokens.json and cg_cache.json from launch_risk.survival')
    ap.add_argument('--max-calls', type=int, default=100, help='Webacy calls this run (Demo plan: 500/month)')
    ap.add_argument('--seed', type=int, default=1)
    a = ap.parse_args(argv)
    P = lambda n: os.path.join(a.data, n)
    tokens = _load(P('tokens.json'), {})
    if not tokens: sys.exit(f'no tokens.json in {a.data}: run `python -m launch_risk.survival scan` first')
    if a.step in ('fetch', 'all'):
        client = webacy.from_env()
        if client is None: sys.exit('WEBACY_API_KEY is not set')
        cache = _load(P('webacy_cache.json'), {})
        try: fetch(tokens, cache, client, a.max_calls, checkpoint=lambda c: _save(P('webacy_cache.json'), c), seed=a.seed)
        finally: _save(P('webacy_cache.json'), cache)
    if a.step in ('report', 'all'):
        r = bench_report(tokens, _load(P('cg_cache.json'), {}), _load(P('webacy_cache.json'), {}))
        _save(P('webacy_bench.json'), r)
        ag, c = r['agreement'], r['counts']
        print(f"report: {c['analyzed']} tokens analyzed by Webacy ({c['not_analyzed']} not analyzed), {c['with_survival_day7']} with day-7 survival")
        print(f"  same bucket as our block 0: {ag['same_bucket_pct']}%   heavy 15%+: {ag['heavy_15']}")
        for k, v in r['heavy_vs_rest_day7'].items():
            print(f"  day 7, {k}: flagged {v['flagged']} vs others {v['others']}  z={v['z']}  {v['verdict']}")


if __name__ == '__main__':
    main()
