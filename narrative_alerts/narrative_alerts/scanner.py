"""Scanner paper trading: the owner's own Terminal rules, tried on EVERY pump.fun coin, with no orders, no wallet and no credits.

Rules (all configurable, SCAN_* in .env):
- filter: at most 1 hour since launch, top 10 holders <= 40%, launch bundle <= 40%, market cap >= $5,000; paired with SOL or with
  any other token (USDC, a stock, BTC...), converted to SOL;
- entry: once past the market cap floor, at least $1,000 of buys in the last minute and more buys than sells: buy 1 SOL;
- hold while, over the last 30 seconds, more SOL comes in than goes out;
- sell half when sells beat buys over 30 seconds; sell the rest when that happens again (after 30 s, or after a recovery), or
  at a 30% loss from the entry, or after 1 hour, or when the coin leaves the curve (migration);
- add 0.5 SOL once when a single buy of 3 SOL or more (a whale) comes in while the position is in profit and still whole.

Each coin is replayed once, about 2 hours after its launch (long enough for its last possible entry plus a full hour held), on
the trades recorded live. Fills are honest rather than flattering, the same way as shadow.py: every order fills `latency_s`
after its signal at the curve price then, pays the pump.fun fee and a network cost, and moves the curve by its own size.
Only coins whose launch the live feed saw are replayed (the top 10 and bundle checks need the first trades).

Run `python -m narrative_alerts.scanner [hours] [db]` next to the database for the results table (read-only)."""
import heapq, json, os, statistics, sys, time
from collections import defaultdict
from launch_risk.features import SUPPLY
from .shadow import _buy, _sell, _price_at, MAX_CURVE_PRICE

GROUPS = ('all', 'sol', 'other_quote', 'x', 'no_x', 'not_checked')


class Rules:
    def __init__(self, cfg=None, **kw):
        g = lambda name, default: kw.get(name, getattr(cfg, 'scan_' + name, default) if cfg is not None else default)
        self.size_sol = g('size_sol', 1.0)
        self.min_mc_usd = g('min_mc_usd', 5000.0)
        self.max_age_s = g('max_age_min', 60.0) * 60
        self.max_top10 = g('max_top10_pct', 40.0)
        self.max_bundle = g('max_bundle_pct', 40.0)
        self.min_buy_usd = g('min_buy_usd', 1000.0)
        self.entry_window_s = g('entry_window_s', 60.0)
        self.flow_window_s = g('flow_window_s', 30.0)
        self.stop = g('stop_pct', 30.0) / 100
        self.whale_sol = g('whale_sol', 3.0)
        self.add_sol = g('add_sol', 0.5)
        self.hold_s = g('max_hold_min', 60.0) * 60
        self.fee = (kw.get('fee_pct') if 'fee_pct' in kw else getattr(cfg, 'scan_fee_pct', getattr(cfg, 'shadow_fee_pct', 1.25))) / 100
        self.tx_cost = kw.get('tx_cost_sol', getattr(cfg, 'scan_tx_cost_sol', getattr(cfg, 'shadow_tx_cost_sol', 0.0005)))
        self.latency = kw.get('latency_s', getattr(cfg, 'shadow_latency_s', 2.0))

    @property
    def replay_after_s(self):
        """Seconds after launch when a coin's whole story is in: last entry + a full hold + slack."""
        return self.max_age_s + self.hold_s + 300


def _window(L, i, span):
    """(buy SOL, sell SOL) of the trades in (t_i - span, t_i]. L sorted by time."""
    t = L[i]['t']; b = s = 0.0
    for j in range(i, -1, -1):
        x = L[j]
        if x['t'] <= t - span:
            break
        if x['side'] == 'buy':
            b += x['sol']
        else:
            s += x['sol']
    return b, s


def simulate(trades, created_t, sol_usd, rules: Rules, migrated_t=None, not_before=None) -> dict | None:
    """Replays one coin. Returns None when it never met the entry rules (or the data cannot be used), else the trade:
    {'pnl_sol', 'ret_pct', 'cost_sol', 'entry_t', 'entry_mc_usd', 'exits': [...], 'hold_s', 'peak_x', 'added', 'top10_pct',
    'bundle_pct', 'buy_usd_1m'}. not_before: no entry before this time (the coin's Buying now alert, when safety passed)."""
    if not sol_usd or not trades:
        return None
    quoted = any(x.get('q') for x in trades)
    L = [x for x in trades if x.get('price', 0) > 0 and x.get('sol_curve', True)]
    if not L:
        return None
    if not quoted and any(x['price'] > MAX_CURVE_PRICE for x in L):
        return None                                   # mispriced data: a price the SOL curve cannot reach
    r = rules
    min_price = r.min_mc_usd / sol_usd / SUPPLY
    # holders kept up to date trade by trade (recomputing them from scratch on every check is too slow on busy coins)
    first = L[0]; slot0 = first.get('slot'); dev = first['wallet'] if first['side'] == 'buy' else None
    bundle = round(100 * sum(x['tokens'] for x in L if x['side'] == 'buy' and x['wallet'] != dev and slot0 is not None
                             and x.get('slot') is not None and x['slot'] <= slot0 + 1) / SUPPLY, 2)
    pos = defaultdict(float)
    f = {'bundle_pct': bundle, 'top10_pct': None}
    last_f_t = -1e18
    entry_i = None
    for i, x in enumerate(L):
        pos[x['wallet']] += x['tokens'] if x['side'] == 'buy' else -x['tokens']
        if x['t'] - created_t > r.max_age_s:
            break
        if x['price'] < min_price or (not_before is not None and x['t'] < not_before):
            continue
        b, s = _window(L, i, r.entry_window_s)
        if b * sol_usd < r.min_buy_usd or b <= s:
            continue
        if bundle > r.max_bundle:
            break                                     # the launch bundle never changes
        if x['t'] - last_f_t >= 10 or f['top10_pct'] is None:     # holders change slowly: measure at most every 10 s
            f['top10_pct'] = round(100 * sum(heapq.nlargest(10, (v for v in pos.values() if v > 0))) / SUPPLY, 2); last_f_t = x['t']
        if f['top10_pct'] > r.max_top10:
            continue
        entry_i = i; entry_b = b
        break
    if entry_i is None:
        return None
    t_sig = L[entry_i]['t']
    t_in = t_sig + r.latency
    p_in = _price_at(L, t_in)
    if not p_in:
        return None
    tokens = _buy(r.size_sol * (1 - r.fee), p_in)
    cost = r.size_sol + r.tx_cost
    got = 0.0; exits = []; added = False; half_sold = False; last_sell_sig = None; recovered = False
    end = t_in + r.hold_s
    if migrated_t and migrated_t < end:
        end = migrated_t
    peak = p_in
    pending = []                                      # (fill time, action, amount)
    t_last = t_in

    def fill(t_fill, action, amount):
        nonlocal tokens, got, cost, t_last
        t_last = min(t_fill, end)
        p = _price_at(L, t_last) or p_in
        if action == 'add':
            tokens += _buy(amount * (1 - r.fee), p); cost += amount + r.tx_cost
        else:
            q = tokens if amount >= 1 else tokens * amount
            got += _sell(q, p) * (1 - r.fee) - r.tx_cost; tokens -= q

    for j in range(entry_i + 1, len(L)):
        x = L[j]
        while pending and pending[0][0] <= x['t']:
            fill(*pending.pop(0))
        if tokens <= 1e-9 and not pending:
            break
        if x['t'] > end:
            break
        if x['t'] <= t_in:
            continue
        peak = max(peak, x['price'])
        if any(a != 'add' for _, a, _ in pending):
            continue                                  # an exit is already on its way
        b, s = _window(L, j, r.flow_window_s)
        if x['price'] <= p_in * (1 - r.stop):
            pending.append((x['t'] + r.latency, 'sell', 1)); exits.append('stop_loss'); continue
        if s > b:
            if not half_sold:
                pending.append((x['t'] + r.latency, 'sell', 0.5)); exits.append('sellers_half')
                half_sold = True; last_sell_sig = x['t']; recovered = False
            elif recovered or x['t'] - last_sell_sig >= r.flow_window_s:
                pending.append((x['t'] + r.latency, 'sell', 1)); exits.append('sellers_rest')
            continue
        if half_sold and b > s:
            recovered = True
        if (not added and not half_sold and x['side'] == 'buy' and x['sol'] >= r.whale_sol and x['price'] > p_in):
            pending.append((x['t'] + r.latency, 'add', r.add_sol)); added = True
    for p in pending:
        fill(*p)
    if tokens > 1e-9:
        fill(end, 'sell', 1)
        exits.append('migrated' if migrated_t and migrated_t <= end and migrated_t < t_in + r.hold_s else 'end_of_hold')
    return {'pnl_sol': round(got - cost, 4), 'ret_pct': round(100 * (got / cost - 1), 1), 'cost_sol': round(cost, 4),
            'entry_t': t_sig, 'entry_mc_usd': round(p_in * SUPPLY * sol_usd), 'age_at_entry_s': round(t_sig - created_t),
            'exits': exits, 'hold_s': round(t_last - t_in), 'peak_x': round(peak / p_in, 3), 'added': added,
            'top10_pct': f.get('top10_pct'), 'bundle_pct': f.get('bundle_pct'), 'buy_usd_1m': round(entry_b * sol_usd),
            'quoted': quoted}


class ScannerPaper:
    """Replays each coin whose launch the feed saw, once, about 2 hours after it launched. Called from the engine loop."""

    def __init__(self, cfg, store, db):
        self.cfg, self.store, self.db, self.rules = cfg, store, db, Rules(cfg)
        self.done: set[str] = set()
        self.started_t = time.time()
        self.coins_checked = 0
        self.running = False

    async def step(self, now, sol_usd):
        """Replays the coins that are due. The replay itself runs in a worker thread (pure CPU on a copy of the trades), so
        the event loop keeps serving; database writes stay on the loop."""
        import asyncio
        if not sol_usd:
            return 0
        cut = now - self.rules.replay_after_s
        with self.store.lock:
            due = [(m, t) for m, t in self.store.created.items() if t <= cut and m not in self.done]
        n = 0
        for m, t in due:
            self.done.add(m)
            if t < self.started_t:                     # launched before this process: its first trades may be missing
                continue
            with self.store.lock:
                L = list(self.store.trades.get(m) or []); mig = self.store.migrated.get(m); meta = dict(self.store.meta.get(m) or {})
            alert_t = None
            if getattr(self.cfg, 'scan_only_alerted', True):
                # only coins the bot itself alerted (Buying now: safety passed), and only from that moment: the app's own
                # blocks (creator dumps, wash trading, mint authority...) apply to the paper wallet too
                alert_t = self.db.mc_alert_t(m) if hasattr(self.db, 'mc_alert_t') else None
                if alert_t is None:
                    continue
            self.coins_checked += 1
            res = await asyncio.to_thread(simulate, L, t, sol_usd, self.rules, mig, alert_t)
            if res:
                res['symbol'] = meta.get('symbol')
                self.db.add_scan(m, res['entry_t'], self.groups(m, res), res); n += 1
        if len(self.done) > 50_000:
            with self.store.lock:
                live = set(self.store.created)
            self.done &= live
        return n

    def groups(self, mint, res):
        g = ['all', 'other_quote' if res.get('quoted') else 'sol']
        rows = self.db.token(mint)
        if not rows:
            g.append('not_checked')
        elif any(((r.get('data') or {}).get('meta') or {}).get('x') for r in rows):
            g.append('x')
        else:
            g.append('no_x')
        return g


def report(rows: list[dict]) -> dict:
    """rows: [{'groups': [...], 'result': {...}}] -> per group: trades, win rate, average/median/best return, P&L, exits."""
    table = []
    for g in GROUPS:
        res = [r['result'] for r in rows if g in r['groups']]
        if not res:
            continue
        rets = [x['ret_pct'] for x in res]
        exits = {}
        for x in res:
            for e in x.get('exits') or []:
                exits[e] = exits.get(e, 0) + 1
        table.append({'group': g, 'trades': len(res), 'win_pct': round(100 * sum(1 for v in rets if v > 0) / len(res), 1),
                      'avg_ret_pct': round(statistics.mean(rets), 1), 'median_ret_pct': round(statistics.median(rets), 1),
                      'best_ret_pct': max(rets), 'worst_ret_pct': min(rets),
                      'total_pnl_sol': round(sum(x['pnl_sol'] for x in res), 3),
                      'added_whale': sum(1 for x in res if x.get('added')), 'exits': exits})
    return {'trades_simulated': len(rows), 'table': table,
            'note': 'Owner Terminal rules on every pump.fun coin seen from launch: fills 2 s late, pump.fun fee both ways, own '
                    'price impact. No real orders. A positive average over a full week would be the first sign of an edge.'}


def since_t(v) -> float:
    """SCAN_WALLET_SINCE -> unix time (0 = no reset). Unix seconds, or YYYY-MM-DDTHH:MM[:SS] in UTC."""
    v = str(v or '').strip()
    if not v:
        return 0.0
    try:
        return float(v)
    except ValueError:
        pass
    from datetime import datetime, timezone
    for fmt in ('%Y-%m-%dT%H:%M:%S', '%Y-%m-%dT%H:%M', '%Y-%m-%d'):
        try:
            return datetime.strptime(v.rstrip('Z'), fmt).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            pass
    return 0.0


def page(rows: list[dict], size_sol: float, start_sol: float, sol_usd: float | None, limit: int = 300) -> dict:
    """The Paper page: a fake wallet that starts with start_sol and books each trade when it ends (entry + hold), its balance
    over time, the summary and the latest trades. Trades made with another size (an older SCAN_SIZE_SOL) are left out, so the
    wallet only counts trades of the current size."""
    res = [{'mint': r['mint'], **r['result']} for r in rows if (r['result'].get('cost_sol') or 0) >= 0.95 * size_sol
           and (r['result'].get('cost_sol') or 0) <= 2.5 * size_sol]
    for x in res:
        x['exit_t'] = (x.get('entry_t') or 0) + (x.get('hold_s') or 0)
    res.sort(key=lambda x: x['exit_t'])
    bal, low, high, curve, broke_t = start_sol, start_sol, start_sol, [], None
    for x in res:
        bal += x['pnl_sol']; low = min(low, bal); high = max(high, bal)
        if broke_t is None and bal < size_sol:
            broke_t = x['exit_t']           # from here a real wallet could not open another trade
        curve.append([round(x['exit_t']), round(bal, 4)])
    rets = [x['ret_pct'] for x in res]
    pnl = round(bal - start_sol, 4)
    best = max(res, key=lambda x: x['ret_pct'], default=None)
    keep = ('mint', 'symbol', 'entry_t', 'exit_t', 'ret_pct', 'pnl_sol', 'cost_sol', 'entry_mc_usd', 'age_at_entry_s', 'exits',
            'hold_s', 'peak_x', 'added', 'quoted')
    return {'size_sol': size_sol, 'start_sol': start_sol, 'balance_sol': round(bal, 4), 'pnl_sol': pnl,
            'pnl_usd': round(pnl * sol_usd, 2) if sol_usd else None, 'sol_usd': sol_usd, 'trades': len(res),
            'wins': sum(1 for v in rets if v > 0), 'avg_ret_pct': round(statistics.mean(rets), 1) if rets else None,
            'median_ret_pct': round(statistics.median(rets), 1) if rets else None,
            'best': {k: best.get(k) for k in ('symbol', 'ret_pct', 'mint')} if best else None,
            'lowest_sol': round(low, 4), 'highest_sol': round(high, 4), 'curve': curve, 'broke_t': broke_t,
            'items': [{k: x.get(k) for k in keep} for x in reversed(res[-limit:])]}


def format_table(rep: dict) -> str:
    lines = [f"scanner trades simulated: {rep['trades_simulated']}",
             f"{'group':<12} {'n':>5} {'win%':>6} {'avg%':>7} {'med%':>7} {'best%':>7} {'worst%':>7} {'P&L SOL':>9} {'whale+':>6}  exits"]
    for r in rep['table']:
        ex = ' '.join(f'{k}:{v}' for k, v in sorted(r['exits'].items()))
        lines.append(f"{r['group']:<12} {r['trades']:>5} {r['win_pct']:>6} {r['avg_ret_pct']:>7} {r['median_ret_pct']:>7} "
                     f"{r['best_ret_pct']:>7} {r['worst_ret_pct']:>7} {r['total_pnl_sol']:>9} {r['added_whale']:>6}  {ex}")
    return '\n'.join(lines)


if __name__ == '__main__':          # read-only: python -m narrative_alerts.scanner [hours] [db path]
    import sqlite3
    hours = float(sys.argv[1]) if len(sys.argv) > 1 else 24
    path = sys.argv[2] if len(sys.argv) > 2 else os.environ.get('DB_PATH', 'narrative_alerts.sqlite')
    con = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    rows = [{'groups': json.loads(g), 'result': json.loads(r)}
            for g, r in con.execute('SELECT groups, result FROM scan_trades WHERE entry_t > ?', (time.time() - hours * 3600,))]
    print(format_table(report(rows)))
