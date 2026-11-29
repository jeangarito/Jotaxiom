"""Small public page for /stats: block-0 sniping on pump.fun, hour by hour, measured live. No external scripts or fonts."""
import html

FEE_DAY = '2026-12-04'


def _chart(rows, key, w=720, h=180):
    pts = [(r['hour_utc'], r.get(key)) for r in reversed(rows) if r.get(key) is not None]
    if len(pts) < 2: return '<p class="muted">Not enough hours yet: the chart appears after a few hours of data.</p>'
    n = len(pts); ymax = max(10.0, max(v for _, v in pts) * 1.15)
    X = lambda i: 40 + i * (w - 50) / (n - 1); Y = lambda v: h - 25 - v * (h - 40) / ymax
    line = ' '.join(f'{X(i):.1f},{Y(v):.1f}' for i, (_, v) in enumerate(pts))
    fee = [i for i, (hr, _) in enumerate(pts) if hr.startswith(FEE_DAY)]
    mark = (f'<line x1="{X(fee[0]):.1f}" y1="10" x2="{X(fee[0]):.1f}" y2="{h - 25}" class="fee"/>'
            f'<text x="{X(fee[0]) + 4:.1f}" y="20" class="lbl">block0 fee</text>') if fee else ''
    ticks = ''.join(f'<text x="4" y="{Y(v) + 4:.1f}" class="lbl">{v:.0f}%</text><line x1="40" x2="{w - 10}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" class="grid"/>'
                    for v in (0, ymax / 2, ymax))
    first, last = pts[0][0][:13].replace('T', ' '), pts[-1][0][:13].replace('T', ' ')
    return (f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="{html.escape(key)} by hour">{ticks}{mark}'
            f'<polyline points="{line}" class="ln"/><text x="40" y="{h - 6}" class="lbl">{first} UTC</text>'
            f'<text x="{w - 10}" y="{h - 6}" class="lbl" text-anchor="end">{last} UTC</text></svg>')


def stats_html(r):
    t = r['totals']; B = t['buckets']
    rows = ''.join(f"<tr><td>{b}</td><td>{v['n']}</td><td>{'' if v['reached_200_pct'] is None else str(v['reached_200_pct']) + '%'}</td></tr>"
                   for b, v in B.items())
    hrs = ''.join(f"<tr><td>{x['hour_utc'][:13].replace('T', ' ')}</td><td>{x['sol_observed']}</td><td>{'' if x['with_block0_sniping_pct'] is None else str(x['with_block0_sniping_pct']) + '%'}</td>"
                  f"<td>{'' if x['buckets']['15%+']['reached_200_pct'] is None else str(x['buckets']['15%+']['reached_200_pct']) + '%'}</td>"
                  f"<td>{'' if x['buckets']['none']['reached_200_pct'] is None else str(x['buckets']['none']['reached_200_pct']) + '%'}</td></tr>"
                  for x in r['hours'][:72])
    sn = t['with_block0_sniping_pct']
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Block 0 Watch</title><style>
:root{{--bg:#fbfaf7;--fg:#1d1d1b;--muted:#6b6a66;--line:#d9d6cf;--accent:#3b5bdb;--warn:#c2410c}}
@media (prefers-color-scheme:dark){{:root{{--bg:#151514;--fg:#ecebe7;--muted:#a3a19b;--line:#33322f;--accent:#8ea2ff;--warn:#fb923c}}}}
body{{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 system-ui,-apple-system,Segoe UI,sans-serif}}
main{{max-width:760px;margin:0 auto;padding:24px 16px 48px}} h1{{font-size:1.6rem;margin:0 0 4px}} .muted{{color:var(--muted)}}
.big{{font-size:2.2rem;font-weight:700;color:var(--accent)}} table{{border-collapse:collapse;width:100%;margin:8px 0 24px;font-variant-numeric:tabular-nums}}
td,th{{border-bottom:1px solid var(--line);padding:6px 4px;text-align:left}} td:first-child{{white-space:nowrap}} svg{{width:100%;height:auto}}
.ln{{fill:none;stroke:var(--accent);stroke-width:2}} .grid{{stroke:var(--line)}} .lbl{{fill:var(--muted);font-size:11px}} .fee{{stroke:var(--warn);stroke-dasharray:4 3}}
.wrap{{overflow-x:auto}} code{{font-size:.9em}}</style></head><body><main>
<h1>Block 0 Watch</h1><p class="muted">Live from pump.fun on Solana: how many new tokens get bought by other wallets <b>in the same block they are created</b>, and how often those tokens take off. pump.fun adds a block-0 fee on {FEE_DAY}; this page shows the change as it happens.</p>
<p><span class="big">{'' if sn is None else str(sn) + '%'}</span><br><span class="muted">of SOL-curve launches had block-0 sniping in the last {r['window_hours']} h ({t['sol_observed']} tokens)</span></p>
<h2>Sniping share, hour by hour</h2>{_chart(r['hours'], 'with_block0_sniping_pct')}
<h2>Which tokens reached 200 SOL market cap (first 20 min)</h2><div class="wrap"><table><tr><th>Bought by others in block 0</th><th>Tokens</th><th>Reached 200 SOL</th></tr>{rows}</table></div>
<h2>Last hours</h2><div class="wrap"><table><tr><th>Hour (UTC)</th><th>Tokens</th><th>Sniped in block 0</th><th>15%+ reached 200 SOL</th><th>None reached 200 SOL</th></tr>{hrs}</table></div>
<p class="muted">Facts only, not trading advice. Data: <code>/v1/stats</code> (free JSON). Per-token facts: <code>/v1/token/&lt;mint&gt;</code>, $0.002 per call with x402.
Code: github.com/jeangarito/Jotaxiom</p></main></body></html>"""
