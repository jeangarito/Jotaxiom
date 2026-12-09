"""Public page for /survival (Launch Survival, built from 2026-12-01): how many pump.fun tokens still trade 1-30 days after they
migrate to PumpSwap, split by how much of the supply other wallets bought in the creation block. No external scripts or fonts.
Design (2026-12-09): dark neon theme, animated chart and headline numbers; with no JavaScript or with "reduce motion" the page
shows the same numbers, static. Animations never change a value.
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


def compare(r, group='sol_curve_only', t=None):
    """Numbers behind the headline: heavily sniped (15%+) vs all others with a known block 0, on the latest day (7, 3, then 1) where both
    sides have MIN_N+ tokens. None when there is not enough data."""
    t = t or r['main_threshold_usd']; s = r['survival'][group]; k = f'alive_{t}'
    rest = ('none', '0-5%', '5-15%')
    for d in ('7', '3', '1'):
        h = s['15%+'][d]; rn = sum(s[b][d]['n'] for b in rest); ra = sum(s[b][d][k] for b in rest)
        if h['n'] < MIN_N or rn < MIN_N: continue
        hp, rp = h[f'{k}_pct'], round(100 * ra / rn, 1)
        real = abs(_z(h[k], h['n'], ra, rn)) >= 1.96
        return {'day': d, 't': t, 'hp': hp, 'rp': rp, 'hn': h['n'], 'rn': rn, 'real': real,
                'ratio': (rp / hp if hp else None) if real and hp < rp else None,
                'tot': sum(s[b][d]['n'] for b in s), 'alive': sum(s[b][d][k] for b in s)}
    return None


def insight(r, group='sol_curve_only', t=None):
    """Plain-language finding: heavily sniped launches (15%+ bought by other wallets in block 0) against all the others with a known
    block 0. Only stated when both sides have MIN_N+ tokens, and only called a difference when it is unlikely to be chance
    (two-proportion z test, 95%). Returns (headline, detail)."""
    t = t or r['main_threshold_usd']; c = compare(r, group, t)
    if c is None:
        return 'Not enough data yet for a fair comparison.', f'The page states a finding once both sides have at least {MIN_N} tokens.'
    d, hp, rp = c['day'], c['hp'], c['rp']
    overall = (f'Most migrated tokens stop trading fast: of {c["tot"]:,} old enough, only {round(100 * c["alive"] / c["tot"], 1)}% '
               f'still traded {_usd(t)}+ on day {d} after migrating.')
    mm = (r.get('median_minutes_to_migrate') or {}).get(group) or {}
    order = [b for b in ('none', '0-5%', '5-15%', '15%+') if b in mm]
    how = (' Median minutes from creation to migration: ' + ', '.join(f'{b} {mm[b]:g}' for b in order) + '.') if order else ''
    if not c['real']:
        return (f'Heavy block-0 sniping makes no clear difference on day {d}: {hp}% vs {rp}% still traded {_usd(t)}+.', overall)
    if hp < rp:
        q = c['ratio'] or 0
        x = (f'{q:.1f}x less often' if q < 10 else f'{q:.0f}x less often') if hp else 'far less often'
        head = (f'Launches sniped 15%+ in block 0 survive {x}: {hp}% still traded {_usd(t)}+ on day {d} after migrating, '
                f'vs {rp}% of launches with less or no block-0 buying.')
    else:
        head = (f'Launches sniped 15%+ in block 0 survive more often: {hp}% still traded {_usd(t)}+ on day {d}, vs {rp}% of the others.')
    return head, f'{overall} Compared: {c["hn"]:,} heavily sniped tokens and {c["rn"]:,} others.{how}'


def _num(v, dec, suffix=''):
    """A number that counts up on load (JavaScript); the final value is already in the HTML, so nothing changes without JS."""
    return f'<span class="count" data-v="{v}" data-d="{dec}" data-s="{_e(suffix)}">{v:.{dec}f}{_e(suffix)}</span>'


def _kpis(r, t):
    c = compare(r, 'sol_curve_only', t)
    if c is None: return ''
    gap = (f'<div class="kpi k3"><div class="big">{_num(round(c["ratio"], 1), 1, "x")}</div><div class="cap">less often alive on day {c["day"]}</div></div>'
           if c['ratio'] else f'<div class="kpi k3"><div class="big">no clear gap</div><div class="cap">on day {c["day"]} (could be chance)</div></div>')
    return (f'<div class="kpis"><div class="kpi k4"><div class="big">{_num(c["hp"], 1, "%")}</div><div class="cap">of launches sniped 15%+ in block 0 '
            f'still trade {_usd(t)}+ on day {c["day"]} <span class="muted">({c["hn"]:,})</span></div></div>'
            f'<div class="kpi k1"><div class="big">{_num(c["rp"], 1, "%")}</div><div class="cap">of all other launches '
            f'<span class="muted">({c["rn"]:,})</span></div></div>{gap}</div>')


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
        out.append(f'<g class="series" style="color:{COLOR[b]}">')
        for (x0, y0, _), (x1, y1, n1) in zip(pts, pts[1:]):   # a segment is dashed when the day it reaches has few tokens
            dash = ' stroke-dasharray="5 4"' if n1 < FEW else ''
            out.append(f'<line x1="{x0:.1f}" y1="{y0:.1f}" x2="{x1:.1f}" y2="{y1:.1f}" stroke="{COLOR[b]}" stroke-width="2.5" stroke-linecap="round"{dash}/>')
        out.extend(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="{COLOR[b] if n >= FEW else "var(--bg)"}" stroke="{COLOR[b]}" stroke-width="1.5"/>' for x, y, n in pts)
        out.append('</g>')
        ends.append([pts[-1][1], b, pts[-1][2], pts[-1][0]])
    ends.sort()
    for i in range(1, len(ends)):                               # keep end labels from overlapping
        ends[i][0] = max(ends[i][0], ends[i - 1][0] + 14)
    if ends and ends[-1][0] > h - B - 2:                        # pushed below the axis: shift the stack up instead
        ends[-1][0] = h - B - 2
        for i in range(len(ends) - 2, -1, -1): ends[i][0] = min(ends[i][0], ends[i + 1][0] - 14)
    out.append('<g class="ends">')
    for y, b, n, x in ends:
        out.append(f'<text x="{x + 8:.1f}" y="{y + 4:.1f}" class="lbl" style="fill:{COLOR[b]}">{_e(b)}{(" (few tokens)" if w > 500 else " (few)") if n < FEW else ""}</text>')
    out.append('</g></svg>')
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


CSS = ':root{--bg:#07070f;--panel:#0f0f1d;--panel2:#16162b;--fg:#eef0ff;--muted:#9b9dc4;--line:#25254a;--accent:#8b7bff;--c1:#22d3ee;--c2:#a3e635;--c3:#fbbf24;--c4:#ff4d6d;color-scheme:dark}\n*{box-sizing:border-box}\nbody{margin:0;color:var(--fg);font:16px/1.55 system-ui,-apple-system,Segoe UI,sans-serif;background:var(--bg);\n background-image:radial-gradient(900px 520px at 0% -5%,rgba(139,123,255,.28),transparent 62%),radial-gradient(800px 480px at 100% 8%,rgba(34,211,238,.18),transparent 60%),radial-gradient(700px 500px at 50% 110%,rgba(255,77,109,.12),transparent 60%);background-repeat:no-repeat}\nmain{max-width:860px;margin:0 auto;padding:18px 16px 56px}\na{color:#a99dff} a:hover{color:#c9c2ff}\n.muted{color:var(--muted)} b{color:#fff}\n.ticker{overflow:hidden;white-space:nowrap;border-bottom:1px solid var(--line);background:linear-gradient(90deg,rgba(139,123,255,.18),rgba(34,211,238,.12),rgba(163,230,53,.12));font-size:.78rem;letter-spacing:.04em;color:#cfd2ff}\n.ticker .track{display:inline-flex;animation:tick 60s linear infinite} .ticker span{padding:6px 0}\n@keyframes tick{from{transform:translateX(0)}to{transform:translateX(-50%)}}\n.hero{padding:22px 0 8px}\n.live{display:inline-flex;align-items:center;gap:8px;font-size:.8rem;color:var(--c2);border:1px solid rgba(163,230,53,.35);border-radius:999px;padding:3px 12px;background:rgba(163,230,53,.08)}\n.pulse{width:8px;height:8px;border-radius:50%;background:var(--c2);box-shadow:0 0 0 0 rgba(163,230,53,.7);animation:pulse 1.8s infinite}\n@keyframes pulse{70%{box-shadow:0 0 0 10px rgba(163,230,53,0)}100%{box-shadow:0 0 0 0 rgba(163,230,53,0)}}\nh1{font-size:clamp(2.1rem,6vw,3.3rem);line-height:1.05;margin:14px 0 8px;font-weight:800;letter-spacing:-.02em;\n background:linear-gradient(90deg,#b4a7ff,#22d3ee,#a3e635,#ff4d6d,#b4a7ff);background-size:300% 100%;-webkit-background-clip:text;background-clip:text;color:transparent;animation:shine 10s linear infinite}\n@keyframes shine{to{background-position:300% 0}}\nh2{font-size:1.15rem;margin:4px 0 10px;display:flex;align-items:center;gap:10px}\nh2:before{content:"";width:4px;height:1.1em;border-radius:4px;background:linear-gradient(var(--accent),var(--c1))}\n.lead{font-size:1.3rem;font-weight:700;margin:18px 0 12px;padding:16px 18px;border-radius:16px;background:linear-gradient(135deg,rgba(255,77,109,.16),rgba(139,123,255,.14));border:1px solid rgba(255,77,109,.35);box-shadow:0 0 32px rgba(255,77,109,.12)}\n.kpis{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin:6px 0 14px}\n.kpi{padding:14px 16px;border-radius:16px;background:var(--panel);border:1px solid var(--line);transition:transform .25s}\n.kpi:hover{transform:translateY(-3px)}\n.kpi .big{font-size:2.3rem;font-weight:800;line-height:1.1;font-variant-numeric:tabular-nums}\n.kpi .cap{font-size:.85rem;color:var(--muted);margin-top:4px}\n.k4 .big{color:var(--c4);text-shadow:0 0 22px rgba(255,77,109,.55)} .k4{border-color:rgba(255,77,109,.4)}\n.k1 .big{color:var(--c1);text-shadow:0 0 22px rgba(34,211,238,.5)} .k1{border-color:rgba(34,211,238,.4)}\n.k3 .big{background:linear-gradient(90deg,#b4a7ff,#a3e635);-webkit-background-clip:text;background-clip:text;color:transparent} .k3{border-color:rgba(139,123,255,.45)}\n@media (max-width:560px){.kpis{grid-template-columns:1fr}.kpi .big{font-size:2rem}}\n.nav{font-size:.9rem;margin:8px 0;display:flex;flex-wrap:wrap;align-items:center;gap:6px;color:var(--muted)}\n.nav a,.nav b{padding:4px 12px;border-radius:999px;border:1px solid var(--line);text-decoration:none;background:var(--panel)}\n.nav a{color:var(--fg)} .nav a:hover{border-color:var(--accent);box-shadow:0 0 14px rgba(139,123,255,.35)}\n.nav b{background:linear-gradient(90deg,var(--accent),#22b8d6);border-color:transparent;color:#fff}\n.card{margin:18px 0;padding:18px 18px 10px;border-radius:20px;background:linear-gradient(180deg,var(--panel2),var(--panel));border:1px solid var(--line);box-shadow:0 10px 40px rgba(0,0,0,.35)}\ntable{border-collapse:collapse;width:100%;margin:8px 0;font-variant-numeric:tabular-nums;font-size:.95rem}\nth{font-size:.72rem;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);font-weight:600}\ntd,th{border-bottom:1px solid var(--line);padding:8px 6px;text-align:left;white-space:nowrap}\ntr:hover td{background:rgba(139,123,255,.07)}\ntr.hot td{background:rgba(255,77,109,.08)} tr.hot td:first-child{color:#ffd0d8;font-weight:600}\nsvg{width:100%;height:auto;overflow:visible}\n.grid{stroke:var(--line)} .lbl{fill:var(--muted);font-size:11px}\n.series line{filter:drop-shadow(0 0 4px currentColor)}\n.wrap{overflow-x:auto} svg.narrow{display:none} @media (max-width:560px){svg.wide{display:none}svg.narrow{display:block}}\n.dot{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:8px;box-shadow:0 0 10px currentColor}\n.credit{font-size:.85rem} code{font-size:.9em;color:#d7d2ff;background:rgba(139,123,255,.14);padding:1px 6px;border-radius:6px}\ntable.shift{font-size:.85rem} table.shift td,table.shift th{padding:7px 3px} table.shift td:first-child,table.shift th:first-child{white-space:normal}\nul{padding-left:20px} li{margin:4px 0}\nhtml.js .reveal{opacity:0;transform:translateY(18px);transition:opacity .7s ease,transform .7s ease} html.js .reveal.in{opacity:1;transform:none}\nhtml.js .reveal .series{clip-path:inset(0 100% 0 0)} html.js .reveal.in .series{animation:draw 1.8s cubic-bezier(.2,.7,.2,1) .15s both}\nhtml.js .reveal .ends{opacity:0} html.js .reveal.in .ends{animation:fade .6s 1.7s both}\n@keyframes draw{from{clip-path:inset(0 100% 0 0)}to{clip-path:inset(0 0 0 0)}} @keyframes fade{from{opacity:0}to{opacity:1}}\n@media (prefers-reduced-motion:reduce){*,*:before{animation:none!important;transition:none!important}\n html.js .reveal,html.js .reveal .ends{opacity:1;transform:none} html.js .reveal .series{clip-path:none}}'

JS = "(function(){var d=document.documentElement;d.className+=' js';\nvar calm=window.matchMedia&&matchMedia('(prefers-reduced-motion: reduce)').matches;\nfunction show(e){e.classList.add('in')}\nfunction ready(){var els=[].slice.call(document.querySelectorAll('.reveal'));\n if(calm||!('IntersectionObserver' in window)){els.forEach(show)}else{\n  var io=new IntersectionObserver(function(es){es.forEach(function(x){if(x.isIntersecting){show(x.target);io.unobserve(x.target)}})},{threshold:.12});\n  els.forEach(function(e){io.observe(e)})}\n setTimeout(function(){els.forEach(show)},3000);\n if(calm)return;\n [].slice.call(document.querySelectorAll('.count')).forEach(function(e){\n  var v=parseFloat(e.getAttribute('data-v')),k=+e.getAttribute('data-d')||0,s=e.getAttribute('data-s')||'',t0=null;\n  if(!isFinite(v))return;\n  function f(t){if(!t0)t0=t;var p=Math.min(1,(t-t0)/1400),q=1-Math.pow(1-p,3);e.textContent=(v*q).toFixed(k)+s;if(p<1)requestAnimationFrame(f);else e.textContent=v.toFixed(k)+s}\n  requestAnimationFrame(f)})}\nif(document.readyState==='loading')document.addEventListener('DOMContentLoaded',ready);else ready()})();"


def survival_html(r, group='sol_curve_only', t=None, meta=None):
    group = group if group in GROUPS else 'sol_curve_only'
    t = t if t in r['thresholds_usd'] else r['main_threshold_usd']
    s = r['survival'][group]; c = r['counts']; days = [str(d) for d in r['days']]
    head, detail = insight(r, 'sol_curve_only', t)   # the finding is always about SOL curves: mixing curve types misleads
    if group != 'sol_curve_only': detail += f' (The finding above uses SOL curves; the table below shows: {GROUPS[group]}.)'
    nav = lambda q, cur, opts: ' '.join(f'<b>{_e(lbl)}</b>' if k == cur else f'<a href="?{q(k)}">{_e(lbl)}</a>' for k, lbl in opts)
    tnav = nav(lambda k: f'g={group}&t={k}', t, [(x, _usd(x) + '/day') for x in r['thresholds_usd']])
    gnav = nav(lambda k: f'g={k}&t={t}', group, list(GROUPS.items()))
    rows = ''.join(f'<tr{" class=hot" if b == "15%+" else ""}><td><span class="dot" style="background:{COLOR[b]};color:{COLOR[b]}"></span>{_e(LABEL[b])}</td>' + ''.join(_cell(s[b][d], t) for d in days) + '</tr>'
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
    upd = _e(r['generated_utc'])
    ticker = ('LIVE · pump.fun launches on Solana · block-0 sniping vs survival after migration · daily pool volume: Data provided by CoinGecko'
              f' · updated {r["generated_utc"]} · open source · free JSON at /v1/survival · ')
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#07070f"><title>Launch Survival</title><style>{CSS}</style></head><body>
<div class="ticker" aria-hidden="true"><div class="track"><span>{_e(ticker * 3)}</span><span>{_e(ticker * 3)}</span></div></div>
<main>
<header class="hero reveal"><div class="live"><span class="pulse"></span>Live · updated {upd}</div>
<h1>Launch Survival</h1>
<p class="muted">pump.fun tokens on Solana, after they migrate to PumpSwap: which ones still trade a week or a month later? Split by how much
of the supply other wallets bought <b>in the same block the token was created</b> (block 0).</p>
<p class="lead">{_e(head)}</p>{_kpis(r, t)}<p class="muted">{_e(detail)}</p>
<div class="nav">Alive means: {tnav}</div><div class="nav">Tokens: {gnav}</div></header>
<section class="card reveal"><h2>Share still trading, by day after migration</h2>{_chart(r, group, t)}{_chart(r, group, t, w=380, h=260, cls='narrow')}
<p class="credit muted">Daily volume: {CG_CREDIT} (pool OHLCV). Block-0 buying: our own pump.fun recorder.</p></section>
<section class="card reveal"><h2>The numbers</h2><div class="wrap"><table><tr><th>Group</th>{''.join(f'<th>Day {d}</th>' for d in days)}</tr>{rows}</table></div>
<p class="muted">Each cell: share of tokens whose PumpSwap pool traded at least {_usd(t)} during that UTC day after migration (tokens counted).
A day only counts once it is complete. Dashed segments and hollow dots mean fewer than {FEW} tokens that day: read them as anecdotes, not findings.
The headline only calls a difference real when it is unlikely to be chance (two-proportion test, 95%). These are correlations, not causes.</p></section>
{('<section class="card reveal">' + sh + '</section>') if (sh := _shift_section(r)) else ''}
<section class="card reveal"><h2>Why SOL curves are the main view</h2><p>Most pump.fun curves are priced in SOL. Curves priced in another token behave differently
(they almost never get block-0 buying, and most of them die), so mixing them in would blur the comparison. "All curves" shows everything.</p>
<h2>Why volume and not liquidity</h2><p>When a token migrates, its pool liquidity stays locked. Dead tokens keep showing about $1-2k of liquidity with zero trades,
so liquidity would make almost every token look alive. Here a token is alive only if people actually trade it.</p></section>
<section class="card reveal"><h2>Examples</h2><div class="wrap"><table><tr><th>Token (pool)</th><th>Block 0</th><th>Migrated</th>{''.join(f'<th>Day {d}</th>' for d in days)}</tr>{exrows}</table></div>
<p class="credit muted">Volumes: {CG_CREDIT}. Pool links open GeckoTerminal.</p></section>
<section class="card reveal"><h2>What is counted, and what is not</h2><ul>
<li>{c['migrated']:,} migrations seen by the recorder; {c['checked']:,} checked with CoinGecko so far; {c['waiting']:,} waiting; {c['no_pumpswap_pool']:,} with no PumpSwap pool (left out, counted here).</li>
<li>Block 0 not known: {unk}. "created_before_backup" = the token was created before our recorder data starts (2026-10-30).</li>
<li>{len(bad)} hourly recorder files were damaged and skipped{(': ' + ', '.join(_e(b.replace('.jsonl.gz', '')) for b in bad)) if bad else ''}.</li>
<li>pump.fun's block-0 fee went live on {_e(_fee_text(r.get('fee_steps'), r['fee_day']))}. Tokens created after it: {after} so far (see "Created after the block-0 fee").</li>
<li>Updated {_e(r['generated_utc'])}. Facts only, not trading advice.</li></ul></section>
<p class="muted">JSON: <code>/v1/survival</code> (free). Live block-0 sniping: <a href="/stats">/stats</a>. Code: github.com/jeangarito/Jotaxiom</p>
<p class="credit">{CG_CREDIT}</p></main><script>{JS}</script></body></html>"""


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
