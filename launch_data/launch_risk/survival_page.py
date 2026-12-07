"""Public page for /survival (Launch Survival, built from 2026-12-01): how many pump.fun tokens still trade 1-30 days after they
migrate to PumpSwap, split by how much of the supply other wallets bought in the creation block. No external scripts or fonts.
Market data (pools, daily volume) comes from the CoinGecko API and is credited on the page, next to every place it is shown."""
import html, json

GROUPS = {'sol_curve_only': 'SOL curves (main view)', 'all': 'All curves', 'before_fee': 'Created before the block-0 fee',
          'after_fee': 'Created after the block-0 fee'}
LABEL = {'none': 'No block-0 buying', '0-5%': '0-5% bought in block 0', '5-15%': '5-15% bought in block 0',
         '15%+': '15%+ bought in block 0', 'unknown': 'Block 0 not known'}
COLOR = {'none': 'var(--c1)', '0-5%': 'var(--c2)', '5-15%': 'var(--c3)', '15%+': 'var(--c4)', 'unknown': 'var(--muted)'}
MIN_N = 100          # a bucket needs this many tokens before the page states a comparison with it
FEW = 30             # below this, the line is drawn dashed and labelled "few tokens"
CG_CREDIT = '<a href="https://www.coingecko.com/en/api" rel="noopener">Data provided by CoinGecko</a>'


def _e(x): return html.escape(str(x))


def _usd(x): return f'${x:,.0f}'


def _cell(c, t):
    p = c.get(f'alive_{t}_pct')
    return '<td class="muted">-</td>' if p is None else f'<td>{p}% <span class="muted">({c["n"]})</span></td>'


def _z(a, n, b, m):
    """Two-proportion z score (a of n vs b of m). |z| < 1.96 = could be chance."""
    if not n or not m: return 0.0
    p = (a + b) / (n + m)
    se = (p * (1 - p) * (1 / n + 1 / m)) ** 0.5
    return 0.0 if se == 0 else (a / n - b / m) / se


def insight(r, group='sol_curve_only', t=None):
    """Plain-language finding: heavily sniped launches (15%+ bought by other wallets in block 0) against all the others with a known
    block 0. Only stated when both sides have MIN_N+ tokens, and only called a difference when it is unlikely to be chance
    (two-proportion z test, 95%). Returns (headline, detail)."""
    t = t or r['main_threshold_usd']; s = r['survival'][group]; k = f'alive_{t}'
    rest = ('none', '0-5%', '5-15%')
    for d in ('7', '3', '1'):
        h = s['15%+'][d]; rn = sum(s[b][d]['n'] for b in rest); ra = sum(s[b][d][k] for b in rest)
        if h['n'] < MIN_N or rn < MIN_N: continue
        hp, rp = h[f'{k}_pct'], round(100 * ra / rn, 1)
        tot = sum(s[b][d]['n'] for b in s); alive = sum(s[b][d][k] for b in s)
        overall = (f'Most migrated tokens stop trading fast: of {tot:,} old enough, only {round(100 * alive / tot, 1)}% '
                   f'still traded {_usd(t)}+ on day {d} after migrating.')
        mm = (r.get('median_minutes_to_migrate') or {}).get(group) or {}
        order = [b for b in ('none', '0-5%', '5-15%', '15%+') if b in mm]
        how = (' Median minutes from creation to migration: ' + ', '.join(f'{b} {mm[b]:g}' for b in order) + '.') if order else ''
        if abs(_z(h[k], h['n'], ra, rn)) < 1.96:
            return (f'Heavy block-0 sniping makes no clear difference on day {d}: {hp}% vs {rp}% still traded {_usd(t)}+.', overall)
        if hp < rp:
            q = rp / hp if hp else 0
            x = (f'{q:.1f}x less often' if q < 10 else f'{q:.0f}x less often') if hp else 'far less often'
            head = (f'Launches sniped 15%+ in block 0 survive {x}: {hp}% still traded {_usd(t)}+ on day {d} after migrating, '
                    f'vs {rp}% of launches with less or no block-0 buying.')
        else:
            head = (f'Launches sniped 15%+ in block 0 survive more often: {hp}% still traded {_usd(t)}+ on day {d}, vs {rp}% of the others.')
        return head, f'{overall} Compared: {h["n"]:,} heavily sniped tokens and {rn:,} others.{how}'
    return 'Not enough data yet for a fair comparison.', f'The page states a finding once both sides have at least {MIN_N} tokens.'


def _chart(r, group, t, w=720, h=260, cls='wide'):
    days = [str(d) for d in r['days']]; s = r['survival'][group]
    series = [(b, [s[b][d][f'alive_{t}_pct'] for d in days], [s[b][d]['n'] for d in days]) for b in s if s[b][days[0]]['n'] > 0]
    vals = [v for _, vs, _ in series for v in vs if v is not None]
    if not vals: return '<p class="muted">No data yet.</p>'
    ymax = max(10.0, max(vals) * 1.15); L, R, T, B = 34, (150 if w > 500 else 96), 12, 30
    X = lambda i: L + i * (w - L - R) / (len(days) - 1); Y = lambda v: h - B - v * (h - B - T) / ymax
    out = [f'<svg class="{cls}" viewBox="0 0 {w} {h}" role="img" aria-label="Share of migrated tokens still trading, by day after migration">']
    for v in (0, ymax / 2, ymax):
        out.append(f'<line x1="{L}" x2="{w - R}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" class="grid"/><text x="4" y="{Y(v) + 4:.1f}" class="lbl">{v:.0f}%</text>')
    for i, d in enumerate(days):
        out.append(f'<text x="{X(i):.1f}" y="{h - 10}" class="lbl" text-anchor="middle">{"day " if w > 500 else "d"}{d}</text>')
    ends = []
    for b, vs, ns in series:
        pts = [(X(i), Y(v), ns[i]) for i, v in enumerate(vs) if v is not None]
        if not pts: continue
        for (x0, y0, _), (x1, y1, n1) in zip(pts, pts[1:]):   # a segment is dashed when the day it reaches has few tokens
            dash = ' stroke-dasharray="5 4"' if n1 < FEW else ''
            out.append(f'<line x1="{x0:.1f}" y1="{y0:.1f}" x2="{x1:.1f}" y2="{y1:.1f}" stroke="{COLOR[b]}" stroke-width="2.5" stroke-linecap="round"{dash}/>')
        out.extend(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="{COLOR[b] if n >= FEW else "var(--bg)"}" stroke="{COLOR[b]}" stroke-width="1.5"/>' for x, y, n in pts)
        ends.append([pts[-1][1], b, pts[-1][2], pts[-1][0]])
    ends.sort()
    for i in range(1, len(ends)):                               # keep end labels from overlapping
        ends[i][0] = max(ends[i][0], ends[i - 1][0] + 14)
    if ends and ends[-1][0] > h - B - 2:                        # pushed below the axis: shift the stack up instead
        ends[-1][0] = h - B - 2
        for i in range(len(ends) - 2, -1, -1): ends[i][0] = min(ends[i][0], ends[i + 1][0] - 14)
    for y, b, n, x in ends:
        out.append(f'<text x="{x + 8:.1f}" y="{y + 4:.1f}" class="lbl" style="fill:{COLOR[b]}">{_e(b)}{(" (few tokens)" if w > 500 else " (few)") if n < FEW else ""}</text>')
    out.append('</svg>')
    return ''.join(out)


MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')


def _md(d):
    return MONTHS[int(d[5:7]) - 1] + ' ' + str(int(d[8:10]))


def _fee_text(steps, fee_day):
    """'Dec 4, 21:09 UTC at 1%' from the first fee step; falls back to the day when there are no steps."""
    if not steps: return _md(fee_day) if fee_day else 'Dec 4'
    a = steps[0]['from_utc']
    return f"{_md(a)}, {a[11:16]} UTC at {steps[0]['fee']}"


def _shift_section(r):
    """After the fee: did sniping move from block 0 to blocks 1-2? Daily table from launch_risk.shift (our recorder only)."""
    sh = r.get('shift') or {}; D = sh.get('days') or {}
    if not D: return ''
    fee = sh.get('fee_day') or r.get('fee_day'); days = sorted(D)
    steps = sh.get('fee_steps') or r.get('fee_steps') or []
    before = [d for d in days if d < fee][-7:]; after = [d for d in days if d >= fee]
    cols = (('block0', 'heavy_15_pct'), ('blocks1_2', 'heavy_15_pct'), ('blocks3_5', 'heavy_15_pct'), ('blocks0_5', 'heavy_15_pct'),
            ('block0_empty_but_bought_in_blocks1_2_pct', None), ('dev_block0', 'heavy_15_pct'))
    def val(d, w, k):
        v = D[d].get(w)
        return v if k is None else (v or {}).get(k)
    def avg(ds, w, k=None):
        xs = [(val(d, w, k), D[d]['sol_curves']) for d in ds]
        xs = [(v, n) for v, n in xs if v is not None and n]
        n = sum(n for _, n in xs)
        return round(sum(v * n for v, n in xs) / n, 1) if n else None
    def label(d):
        new = [s for s in steps if s['from_utc'][:10] == d]
        if new: return f"{_md(d)} ({new[-1]['fee']} from {new[-1]['from_utc'][11:16]})"
        now = [s for s in steps if s['from_utc'][:10] < d]
        if now: return f"{_md(d)} (fee {now[-1]['fee']})"
        return _md(d) + (' (fee)' if d == fee else '')
    def row(lbl, ds, bold=False):
        n = sum(D[d]['sol_curves'] for d in ds)
        tag = 'th' if bold else 'td'
        return (f'<tr><{tag}>{_e(lbl)}</{tag}><td>{n:,}</td>' + ''.join(f'<td>{"-" if v is None else f"{v:g}%"}</td>' for v in (avg(ds, w, k) for w, k in cols)) + '</tr>')
    rows = (row('Week before', before, True) if before else '')
    rows += ''.join(row(label(d), [d]) for d in (before[-2:] + after)[-14:])
    full = [d for d in after if not steps or d > steps[0]['from_utc'][:10]]
    note = ('No full day with the fee yet: the table fills in day by day.' if not full else
            'pump.fun raises the fee every couple of days, starting very low (pump.fun itself expects no impact at first), so early days may show little change.')
    nbad = sum((sh.get('unreadable_lines_skipped') or {}).values())
    if nbad: note += f' {nbad:,} unreadable recorder lines were skipped.'
    mixed = (f" {_md(steps[0]['from_utc'])} is a mixed day: most of its launches came before the fee went live." if steps and steps[0]['from_utc'][11:16] != '00:00' else '')
    hist = ', '.join(f"{_md(s['from_utc'])} {s['from_utc'][11:16]} UTC: {s['fee']}" for s in steps)
    return f"""<h2>After the fee: did sniping move to block 1?</h2>
<p>pump.fun's block-0 fee went live on {_e(_fee_text(steps, fee))} (the time of pump.fun's post) and rises every couple of days.
If snipers simply buy one block later, block 0 empties and blocks 1-2 fill up. Each column: share of SOL-curve launches where wallets
other than the creator bought 15%+ of the supply in that window, counted from the <b>exact creation slot</b>.</p>
<div class="wrap"><table class="shift"><tr><th>Created</th><th>Tokens</th><th>B0</th><th>B1-2</th><th>B3-5</th><th>B0-5</th><th>Moved</th><th>Dev B0</th></tr>{rows}</table></div>
<p class="muted">Created = UTC day of creation; "Week before" = the 7 days before the fee{(' (' + _md(before[0]) + ' to ' + _md(before[-1]) + ')') if before else ''}.{_e(mixed)} Tokens = SOL-curve launches. B0 = block 0, B1-2 = blocks 1-2, B3-5 = blocks 3-5, B0-5 = all six together. Moved = nothing bought by others in block 0,
but bought in blocks 1-2 (any amount). Dev B0 = the creator itself bought 15%+ in block 0: the creator's own buys are exempt from the fee,
so if snipers start buying through the dev wallet, B0 goes down and Dev B0 goes up.</p>
<p class="muted">{('Fee steps: ' + _e(hist) + '. ') if hist else ''}{_e(note)} Our own pump.fun recorder on Solana; no CoinGecko data in this table. JSON: <code>/v1/survival</code> (field <code>shift</code>).
Note: the survival buckets above take block 0 as the slot of the first trade (the Block 0 Watch rule), so after the fee a launch sniped
only in block 1 still lands in a sniped bucket; this table is the one that separates the blocks.</p>"""


def survival_html(r, group='sol_curve_only', t=None, meta=None):
    group = group if group in GROUPS else 'sol_curve_only'
    t = t if t in r['thresholds_usd'] else r['main_threshold_usd']
    s = r['survival'][group]; c = r['counts']; days = [str(d) for d in r['days']]
    head, detail = insight(r, 'sol_curve_only', t)   # the finding is always about SOL curves: mixing curve types misleads
    if group != 'sol_curve_only': detail += f' (The finding above uses SOL curves; the table below shows: {GROUPS[group]}.)'
    nav = lambda q, cur, opts: ' · '.join(f'<b>{_e(lbl)}</b>' if k == cur else f'<a href="?{q(k)}">{_e(lbl)}</a>' for k, lbl in opts)
    tnav = nav(lambda k: f'g={group}&t={k}', t, [(x, _usd(x) + '/day') for x in r['thresholds_usd']])
    gnav = nav(lambda k: f'g={k}&t={t}', group, list(GROUPS.items()))
    rows = ''.join(f'<tr><td><span class="dot" style="background:{COLOR[b]}"></span>{_e(LABEL[b])}</td>' + ''.join(_cell(s[b][d], t) for d in days) + '</tr>'
                   for b in s)
    ex = []
    for b in LABEL:                                             # a few per group, the most traded first, so every group is visible
        xs = sorted((x for x in r.get('examples', []) if x['bucket'] == b and x['volume_day']), key=lambda x: -max(x['volume_day'].values()))
        ex += xs[:3]
    exrows = ''.join(f'<tr><td><a href="https://www.geckoterminal.com/solana/pools/{_e(x["pool"])}" rel="noopener">{_e(x["symbol"] or x["mint"][:6])}</a></td>'
                     f'<td>{_e(x["bucket"])}</td><td>{_e(x["migrated_utc"])}</td>'
                     + ''.join(f'<td>{_usd(x["volume_day"][d]) if d in x["volume_day"] else "-"}</td>' for d in days) + '</tr>' for x in ex)
    unk = ', '.join(f'{_e(k)}: {v}' for k, v in sorted(c.get('bucket_unknown', {}).items())) or 'none'
    bad = (meta or {}).get('damaged_files_skipped') or []
    after = r['survival']['after_fee']['15%+'][days[0]]['n'] + r['survival']['after_fee']['none'][days[0]]['n']
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Launch Survival</title><style>
:root{{--bg:#fbfaf7;--fg:#1d1d1b;--muted:#6b6a66;--line:#d9d6cf;--accent:#3b5bdb;--c1:#2b6cb0;--c2:#0f8b8d;--c3:#b7791f;--c4:#c53030}}
@media (prefers-color-scheme:dark){{:root{{--bg:#151514;--fg:#ecebe7;--muted:#a3a19b;--line:#33322f;--accent:#8ea2ff;--c1:#63a4ff;--c2:#38c9c0;--c3:#f0b44c;--c4:#ff6b6b}}}}
body{{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 system-ui,-apple-system,Segoe UI,sans-serif}}
main{{max-width:780px;margin:0 auto;padding:24px 16px 48px}} h1{{font-size:1.6rem;margin:0 0 4px}} h2{{font-size:1.15rem;margin:28px 0 6px}}
.muted{{color:var(--muted)}} .lead{{font-size:1.25rem;font-weight:650;margin:16px 0 4px}} a{{color:var(--accent)}}
table{{border-collapse:collapse;width:100%;margin:8px 0 8px;font-variant-numeric:tabular-nums;font-size:.95rem}}
td,th{{border-bottom:1px solid var(--line);padding:6px 4px;text-align:left;white-space:nowrap}} svg{{width:100%;height:auto}}
.grid{{stroke:var(--line)}} .lbl{{fill:var(--muted);font-size:11px}} .wrap{{overflow-x:auto}} svg.narrow{{display:none}} @media (max-width:560px){{svg.wide{{display:none}} svg.narrow{{display:block}}}} .nav{{font-size:.9rem;margin:4px 0}}
.dot{{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:6px}} .credit{{font-size:.85rem}} code{{font-size:.9em}} table.shift{{font-size:.85rem}} table.shift td,table.shift th{{padding:6px 2px}} table.shift td:first-child,table.shift th:first-child{{white-space:normal}}</style></head><body><main>
<h1>Launch Survival</h1>
<p class="muted">pump.fun tokens on Solana, after they migrate to PumpSwap: which ones still trade a week or a month later? Split by how much
of the supply other wallets bought <b>in the same block the token was created</b> (block 0).</p>
<p class="lead">{_e(head)}</p><p class="muted">{_e(detail)}</p>
<div class="nav">Alive means: {tnav}</div><div class="nav">Tokens: {gnav}</div>
<h2>Share still trading, by day after migration</h2>{_chart(r, group, t)}{_chart(r, group, t, w=380, h=260, cls='narrow')}
<p class="credit muted">Daily volume: {CG_CREDIT} (pool OHLCV). Block-0 buying: our own pump.fun recorder.</p>
<h2>The numbers</h2><div class="wrap"><table><tr><th>Group</th>{''.join(f'<th>Day {d}</th>' for d in days)}</tr>{rows}</table></div>
<p class="muted">Each cell: share of tokens whose PumpSwap pool traded at least {_usd(t)} during that UTC day after migration (tokens counted).
A day only counts once it is complete. Dashed segments and hollow dots mean fewer than {FEW} tokens that day: read them as anecdotes, not findings.
The headline only calls a difference real when it is unlikely to be chance (two-proportion test, 95%). These are correlations, not causes.</p>
{_shift_section(r)}
<h2>Why SOL curves are the main view</h2><p>Most pump.fun curves are priced in SOL. Curves priced in another token behave differently
(they almost never get block-0 buying, and most of them die), so mixing them in would blur the comparison. "All curves" shows everything.</p>
<h2>Why volume and not liquidity</h2><p>When a token migrates, its pool liquidity stays locked. Dead tokens keep showing about $1-2k of liquidity with zero trades,
so liquidity would make almost every token look alive. Here a token is alive only if people actually trade it.</p>
<h2>Examples</h2><div class="wrap"><table><tr><th>Token (pool)</th><th>Block 0</th><th>Migrated</th>{''.join(f'<th>Day {d}</th>' for d in days)}</tr>{exrows}</table></div>
<p class="credit muted">Volumes: {CG_CREDIT}. Pool links open GeckoTerminal.</p>
<h2>What is counted, and what is not</h2><ul>
<li>{c['migrated']:,} migrations seen by the recorder; {c['checked']:,} checked with CoinGecko so far; {c['waiting']:,} waiting; {c['no_pumpswap_pool']:,} with no PumpSwap pool (left out, counted here).</li>
<li>Block 0 not known: {unk}. "created_before_backup" = the token was created before our recorder data starts (2026-10-30).</li>
<li>{len(bad)} hourly recorder files were damaged and skipped{(': ' + ', '.join(_e(b.replace('.jsonl.gz', '')) for b in bad)) if bad else ''}.</li>
<li>pump.fun's block-0 fee went live on {_e(_fee_text(r.get('fee_steps'), r['fee_day']))}. Tokens created after it: {after} so far (see "Created after the block-0 fee").</li>
<li>Updated {_e(r['generated_utc'])}. Facts only, not trading advice.</li></ul>
<p class="muted">JSON: <code>/v1/survival</code> (free). Live block-0 sniping: <a href="/stats">/stats</a>. Code: github.com/jeangarito/Jotaxiom</p>
<p class="credit">{CG_CREDIT}</p></main></body></html>"""


def main(argv=None):
    """Render the page to a static HTML file, no server needed:
    python -m launch_risk.survival_page --data survival_data --html survival.html [--group all] [--threshold 100]"""
    import argparse, os
    ap = argparse.ArgumentParser(description='Render the Launch Survival page from survival.json')
    ap.add_argument('--data', default='survival_data'); ap.add_argument('--html', default='survival.html')
    ap.add_argument('--group', default='sol_curve_only', choices=list(GROUPS)); ap.add_argument('--threshold', type=int)
    a = ap.parse_args(argv)
    r = json.load(open(os.path.join(a.data, 'survival.json')))
    mp = os.path.join(a.data, 'scan_meta.json'); meta = json.load(open(mp)) if os.path.exists(mp) else None
    with open(a.html, 'w') as f: f.write(survival_html(r, a.group, a.threshold, meta))
    print(insight(r, 'sol_curve_only', a.threshold)[0]); print(f'page written to {a.html}')


if __name__ == '__main__':
    main()
