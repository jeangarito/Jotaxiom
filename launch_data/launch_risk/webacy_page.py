"""Public page for /webacy (Webacy Benchmark): Webacy's Solana sniper/bundler flags against our block-0 ground truth and
CoinGecko-based survival. No external scripts or fonts. Webacy and CoinGecko are credited next to the data they provide."""
import html
from .webacy_bench import BUCKETS, MIN_N

LABEL = {'none': 'None', '0-5%': '0-5%', '5-15%': '5-15%', '15%+': '15%+', 'missing': 'No value'}
GROUP = {'ours_15': 'Our block 0: 15%+ bought by others', 'webacy_snipers_15': 'Webacy: snipers 15%+ at launch',
         'webacy_bundlers_15': 'Webacy: bundlers 15%+ at launch', 'either_webacy_15': 'Webacy: snipers or bundlers 15%+'}
WB_CREDIT = '<a href="https://webacy.com" rel="noopener">Risk data by Webacy</a>'
CG_CREDIT = '<a href="https://www.coingecko.com/en/api" rel="noopener">Data provided by CoinGecko</a>'


def _e(x): return html.escape(str(x))


def _pct(x): return '-' if x is None else f'{x}%'


def headline(r):
    """(lead, detail) in plain language. Never overstates: needs MIN_N tokens per side and a significant difference."""
    ag, h = r['agreement'], r['heavy_vs_rest_day7']
    if not ag['with_webacy_sniper_value']:
        return 'Not enough data yet: no token has a Webacy sniper value so far.', 'The page fills in as tokens are checked.'
    lead = f"Webacy's sniper share at launch falls in the same bucket as our block-0 measurement for {ag['same_bucket_pct']}% of {ag['with_webacy_sniper_value']} tokens."
    parts = []
    for k in ('webacy_snipers_15', 'either_webacy_15', 'ours_15'):
        v = h[k]
        if v['verdict'] == 'flagged_survive_less':
            parts.append(f"{GROUP[k]}: {v['flagged']['alive_pct']}% still traded $1,000+ on day 7, vs {v['others']['alive_pct']}% of the rest "
                         f"({v.get('ratio') or '-'}x, z = {v['z']}).")
        elif v['verdict'] == 'no_clear_difference':
            parts.append(f"{GROUP[k]}: no clear difference in day-7 survival (z = {v['z']}).")
    if not parts: parts.append(f'Survival comparisons need {MIN_N}+ tokens with a complete day 7 on each side; not there yet.')
    return lead, ' '.join(parts)


def webacy_html(r):
    lead, detail = headline(r)
    ag, c = r['agreement'], r['counts']
    cols = BUCKETS + ('missing',)
    conf = ''.join(f'<tr><th>{_e(LABEL[o])}</th>' + ''.join(f'<td>{ag["confusion_ours_vs_webacy"][o][w]}</td>' for w in cols) + '</tr>' for o in BUCKETS)
    hv = ag['heavy_15']
    heavy = ''.join(f"<tr><td>{_e(GROUP[k])}</td><td>{_pct(v['flagged']['alive_pct'])} <span class='muted'>({v['flagged']['n']})</span></td>"
                    f"<td>{_pct(v['others']['alive_pct'])} <span class='muted'>({v['others']['n']})</span></td><td>{v['z']}</td></tr>"
                    for k, v in r['heavy_vs_rest_day7'].items())
    s7 = r['survival_by_bucket']['7']
    surv = ''.join(f"<tr><th>{_e(LABEL[b])}</th><td>{_pct(s7['ours'][b]['alive_pct'])} <span class='muted'>({s7['ours'][b]['n']})</span></td>"
                   f"<td>{_pct(s7['webacy'][b]['alive_pct'])} <span class='muted'>({s7['webacy'][b]['n']})</span></td></tr>" for b in BUCKETS)
    ex = ''.join(f"<tr><td><a href='https://www.geckoterminal.com/solana/tokens/{_e(x['mint'])}' rel='noopener'>{_e(x['symbol'] or x['mint'][:6])}</a></td>"
                 f"<td>{_e(x['our_block0_bucket'])}</td><td>{_pct(x['webacy_sniper_launch_pct'])}</td><td>{_pct(x['webacy_bundler_launch_pct'])}</td>"
                 f"<td>{'-' if x['alive_day7'] is None else ('yes' if x['alive_day7'] else 'no')}</td></tr>" for x in r['examples'][:25])
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Webacy Benchmark</title><style>
:root{{--bg:#fbfaf7;--fg:#1d1d1b;--muted:#6b6a66;--line:#d9d6cf;--accent:#3b5bdb}}
@media (prefers-color-scheme:dark){{:root{{--bg:#151514;--fg:#ecebe7;--muted:#a3a19b;--line:#33322f;--accent:#8ea2ff}}}}
body{{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 system-ui,-apple-system,Segoe UI,sans-serif}}
main{{max-width:780px;margin:0 auto;padding:24px 16px 48px}} h1{{font-size:1.6rem;margin:0 0 4px}} h2{{font-size:1.15rem;margin:28px 0 6px}}
.muted{{color:var(--muted)}} .lead{{font-size:1.25rem;font-weight:650;margin:16px 0 4px}} a{{color:var(--accent)}}
table{{border-collapse:collapse;width:100%;margin:8px 0;font-variant-numeric:tabular-nums;font-size:.95rem}}
td,th{{border-bottom:1px solid var(--line);padding:6px 4px;text-align:left;white-space:nowrap}} .wrap{{overflow-x:auto}} .credit{{font-size:.85rem}}
</style></head><body><main>
<h1>Webacy Benchmark</h1>
<p class="muted">Does an off-the-shelf risk API see pump.fun sniping the way the chain recorded it, and does its flag tell you which tokens die?
Webacy's Solana sniper and bundler numbers, checked against our own record of every block-0 buy and against trading volume after migration.</p>
<p class="lead">{_e(lead)}</p><p class="muted">{_e(detail)}</p>
<h2>Agreement: our block 0 vs Webacy's sniper share at launch</h2>
<div class="wrap"><table><tr><th>Ours ↓ / Webacy →</th>{''.join(f'<th>{_e(LABEL[w])}</th>' for w in cols)}</tr>{conf}</table></div>
<p class="muted">Heavy (15%+): both say heavy {hv['both']}, only Webacy {hv['only_webacy']}, only ours {hv['only_ours']}.
Webacy flags {_pct(hv['webacy_catches_pct_of_ours'])} of the tokens we measured as heavily sniped; {_pct(hv['ours_among_webacy_pct'])} of its heavy flags are heavy in our data too.</p>
<p class="credit muted">{WB_CREDIT} (GET /trading-lite). Block 0: our own pump.fun recorder.</p>
<h2>Day-7 survival: flagged vs the rest</h2>
<div class="wrap"><table><tr><th>Flag</th><th>Flagged</th><th>Others</th><th>z</th></tr>{heavy}</table></div>
<p class="muted">Share still trading $1,000+ on day 7 after migration (tokens with a complete day 7). |z| below 1.96 could be chance;
a comparison is only stated with {MIN_N}+ tokens per side.</p>
<h2>Day-7 survival by bucket, same tokens</h2>
<div class="wrap"><table><tr><th>Bucket</th><th>Our block 0</th><th>Webacy snipers</th></tr>{surv}</table></div>
<p class="credit muted">Daily volume: {CG_CREDIT} (pool OHLCV). {WB_CREDIT}.</p>
<h2>Examples</h2><div class="wrap"><table><tr><th>Token</th><th>Our block 0</th><th>Webacy snipers</th><th>Webacy bundlers</th><th>Alive day 7</th></tr>{ex}</table></div>
<h2>How to read this</h2>
<p>Webacy's snipers are its own definition and are not limited to the creation block, so a disagreement is information, not an error on either side.
The sample takes the same number of tokens from each of our block-0 buckets, so the counts here are not launch base rates.
These are correlations, not causes.</p>
<p class="muted">{_e(r['definition'])}<br>Tokens asked: {c['asked']} · analyzed by Webacy: {c['analyzed']} · not analyzed: {c['not_analyzed']} ·
with day-7 survival: {c['with_survival_day7']} · updated {_e(r['generated_utc'])} · <a href="/v1/webacy">JSON</a> · <a href="/survival">Launch Survival</a></p>
<p class="credit muted">{WB_CREDIT} · {CG_CREDIT} · Built by Jotaxiom.</p>
</main></body></html>"""
