"""Strategy lab: the bot looks for its own trading rules instead of being handed them, with fake money and real costs.

Every coin seen from its launch is replayed once, about 2 hours after launch, through a grid of strategies (entry: market cap
line, buying in the last minute, distinct buyers, holder limits, how young; exit: follow the buyers, take profit / stop, trailing
stop). Every fill is honest: 2 s late, at the curve price then, our own size moving the curve, the pump.fun fee plus the trading
app's fee on each side and a priority fee per transaction. Only what was known at the entry moment is used (no peeking ahead).

The owner's own Terminal rules run in the same grid as the 'user' strategy, on the same coins, with the same costs.

Choosing the best of hundreds of strategies on the same days would mostly pick luck, so the report is walk-forward: strategies
are ranked on the first part of the window and judged on the later part they never saw. Two fake $100 wallets (LAB_START_USD)
then trade side by side over the test days: the owner's rules and the strategy the bot picked.

Run `python -m narrative_alerts.lab [days] [db]` next to the database for the report (read-only)."""
import bisect, heapq, itertools, json, os, statistics, sys, time
from collections import defaultdict, deque
from launch_risk.features import SUPPLY
from .shadow import CURVE_K, MAX_CURVE_PRICE

# ---------- the grid ----------
ENTRY = {                     # name -> values
    'mc': (5000, 8000),               # market cap line in dollars
    'buy': (500, 1000, 2000),         # dollars of buys in the last minute (more than sells)
    'buyers': (0, 15),                # distinct buyers in the last minute
    'holders': (35, 45),              # top 10 and launch bundle at most this %
    'age': (60,),                     # minutes since launch, at most
    'wait': (0, 60, 180),             # seconds since launch, at least (the scanner lost most on entries ~16 s old)
}
EXITS = {
    'flow30': ('flow', 30),           # sell half when sellers beat buyers over 30 s, the rest the next time
    'flow60': ('flow', 60),
    'tp50_sl20': ('tp', 1.5, 0.8),
    'tp100_sl30': ('tp', 2.0, 0.7),
    'tp100_sl20': ('tp', 2.0, 0.8),   # the owner's Terminal exit strategy: stop -20%, take profit +100%
    'trail30': ('trail', 0.3, 0.7),   # 30% below the best price, or 30% under the entry
}
USER = {'mc': 5000, 'buy': 1000, 'buyers': 0, 'holders': 40, 'age': 60, 'wait': 0, 'exit': 'flow30', 'whale': True}   # scanner.py rules
STOP = 0.7                    # every strategy also leaves at -30%
MAX_HOLD_S = 3600


def variants():
    """vid -> params. The user's rules are 'user'."""
    out = {'user': dict(USER)}
    out['user_tpsl'] = {**USER, 'exit': 'tp100_sl20', 'whale': False}   # same entry, the Terminal SL/TP exit
    keys = list(ENTRY)
    for combo in itertools.product(*(ENTRY[k] for k in keys)):
        e = dict(zip(keys, combo))
        for x in EXITS:
            vid = f"mc{e['mc'] // 1000}k_b{e['buy']}_n{e['buyers']}_h{e['holders']}_a{e['age']}_w{e['wait']}_{x}"
            out[vid] = {**e, 'exit': x, 'whale': False}
    return out


VARIANTS = variants()


class Costs:
    def __init__(self, cfg=None, **kw):
        g = lambda k, d: kw.get(k, getattr(cfg, 'lab_' + k, d) if cfg is not None else d)
        self.size_usd = g('size_usd', 10.0)              # 10% of the fake $100 wallet per trade
        self.pump_fee = g('pump_fee_pct', 1.25) / 100     # pump.fun, each side
        self.app_fee = g('app_fee_pct', 1.0) / 100        # the trading app (Terminal-style apps charge ~1%), each side
        self.tx_sol = g('tx_sol', 0.0042)                 # priority + tip per transaction (Terminal auto fee: ~0.00011 + ~0.0041)
        self.latency = g('latency_s', 2.0)

    @property
    def fee(self):
        return self.pump_fee + self.app_fee


def _buy(sol_in, price):
    vsol = (CURVE_K * price) ** 0.5; vtok = CURVE_K / vsol
    return vtok - CURVE_K / (vsol + sol_in)


def _sell(tokens, price):
    vsol = (CURVE_K * price) ** 0.5; vtok = CURVE_K / vsol
    return vsol - CURVE_K / (vtok + tokens)


class Coin:
    """One coin's trades with what every strategy needs precomputed: buys / sells / distinct buyers over the last minute,
    top 10 holders (measured every 10 s once it is near a line), launch bundle."""

    def __init__(self, trades, created_t, min_price):
        L = [x for x in trades if x.get('price', 0) > 0 and x.get('sol_curve', True)]
        self.L, self.created_t = L, created_t
        self.t = [x['t'] for x in L]; self.p = [x['price'] for x in L]
        n = len(L)
        self.b60, self.s60, self.n60 = [0.0] * n, [0.0] * n, [0] * n
        self.b30, self.s30 = [0.0] * n, [0.0] * n
        self.top10 = [None] * n
        if not n:
            self.bundle = 0.0; return
        first = L[0]; slot0 = first.get('slot'); dev = first['wallet'] if first['side'] == 'buy' else None
        self.bundle = round(100 * sum(x['tokens'] for x in L if x['side'] == 'buy' and x['wallet'] != dev and slot0 is not None
                                      and x.get('slot') is not None and x['slot'] <= slot0 + 1) / SUPPLY, 2)
        for span, bs, ss in ((60, self.b60, self.s60), (30, self.b30, self.s30)):
            j = 0; b = s = 0.0; cnt = defaultdict(int)
            for i, x in enumerate(L):
                if x['side'] == 'buy':
                    b += x['sol']
                    if span == 60: cnt[x['wallet']] += 1
                else:
                    s += x['sol']
                while L[j]['t'] <= x['t'] - span:
                    y = L[j]
                    if y['side'] == 'buy':
                        b -= y['sol']
                        if span == 60:
                            cnt[y['wallet']] -= 1
                            if not cnt[y['wallet']]: del cnt[y['wallet']]
                    else:
                        s -= y['sol']
                    j += 1
                bs[i], ss[i] = b, s
                if span == 60: self.n60[i] = len(cnt)
        pos = defaultdict(float); last_t = -1e18; cur = None
        for i, x in enumerate(L):
            pos[x['wallet']] += x['tokens'] if x['side'] == 'buy' else -x['tokens']
            if x['price'] >= min_price and (cur is None or x['t'] - last_t >= 10):
                cur = round(100 * sum(heapq.nlargest(10, (v for v in pos.values() if v > 0))) / SUPPLY, 2); last_t = x['t']
            self.top10[i] = cur

    def price_at(self, t):
        i = bisect.bisect_right(self.t, t) - 1
        return self.p[i] if i >= 0 else None

    def entry(self, e, sol_usd):
        """Index of the first trade where every entry rule holds, or None."""
        line = e['mc'] / sol_usd / SUPPLY; max_t = self.created_t + e['age'] * 60; min_t = self.created_t + e.get('wait', 0)
        if self.bundle > e['holders']:
            return None
        need = e['buy'] / sol_usd
        for i in range(len(self.L)):
            if self.t[i] > max_t:
                return None
            if self.t[i] < min_t or self.p[i] < line or self.b60[i] < need or self.b60[i] <= self.s60[i] or self.n60[i] < e['buyers']:
                continue
            if self.top10[i] is None or self.top10[i] > e['holders']:
                continue
            return i
        return None

    def trade(self, i0, exit_name, whale, size_sol, c: Costs, migrated_t=None):
        """Simulated trade from the entry signal at index i0. Returns (entry_t, exit_t, cost_sol, got_sol, exits) or None."""
        mode = EXITS[exit_name]
        t_in = self.t[i0] + c.latency
        p_in = self.price_at(t_in)
        if not p_in:
            return None
        tokens = _buy(size_sol * (1 - c.fee), p_in); cost = size_sol + c.tx_sol; got = 0.0
        end = t_in + MAX_HOLD_S
        if migrated_t and migrated_t < end:
            end = migrated_t
        peak = p_in; half = False; last_sig = None; recovered = False; added = False; exits = []
        pending = None; t_last = t_in

        def fill(t_fill, frac):
            nonlocal tokens, got, t_last
            t_last = min(t_fill, end); p = self.price_at(t_last) or p_in
            q = tokens if frac >= 1 else tokens * frac
            got += _sell(q, p) * (1 - c.fee) - c.tx_sol; tokens -= q

        j = bisect.bisect_right(self.t, t_in)
        while j < len(self.L):
            tj = self.t[j]
            if pending and pending[0] <= tj:
                if pending[1] == 'add':
                    p = self.price_at(pending[0]) or p_in
                    tokens += _buy(pending[2] * (1 - c.fee), p); cost += pending[2] + c.tx_sol
                else:
                    fill(pending[0], pending[2])
                pending = None
            if tokens <= 1e-9 or tj > end:
                break
            if pending:
                j += 1; continue
            p = self.p[j]; peak = max(peak, p)
            sig = None
            if p <= p_in * STOP:
                sig = ('sell', 1, 'stop_loss')
            elif mode[0] == 'tp' and p >= p_in * mode[1]:
                sig = ('sell', 1, 'take_profit')
            elif mode[0] == 'tp' and p <= p_in * mode[2]:
                sig = ('sell', 1, 'stop_loss')
            elif mode[0] == 'trail' and peak > p_in and p <= peak * (1 - mode[1]):
                sig = ('sell', 1, 'trailing')
            elif mode[0] == 'flow':
                b, s = (self.b30[j], self.s30[j]) if mode[1] == 30 else (self.b60[j], self.s60[j])
                if s > b:
                    if not half:
                        sig = ('sell', 0.5, 'sellers_half'); half = True; last_sig = tj; recovered = False
                    elif recovered or tj - last_sig >= mode[1]:
                        sig = ('sell', 1, 'sellers_rest')
                elif half and b > s:
                    recovered = True
            if sig:
                pending = (tj + c.latency, sig[0], sig[1]); exits.append(sig[2])
            elif whale and not added and not half and self.L[j]['side'] == 'buy' and self.L[j]['sol'] >= 3.0 and p > p_in:
                pending = (tj + c.latency, 'add', size_sol / 2); added = True
            j += 1
        if pending and pending[1] != 'add':
            fill(pending[0], pending[2])
        if tokens > 1e-9:
            fill(end, 1)
            exits.append('migrated' if migrated_t and migrated_t <= end and migrated_t < t_in + MAX_HOLD_S else 'end_of_hold')
        return self.t[i0], t_last, cost, got, exits


def replay(trades, created_t, sol_usd, costs: Costs, migrated_t=None, variants=None):
    """All strategies on one coin -> {vid: [entry_t, exit_t, ret_pct, pnl_sol, cost_sol]} for those that traded it."""
    variants = variants or VARIANTS
    if not sol_usd or not trades:
        return {}
    if not any(x.get('q') for x in trades) and any(x.get('price', 0) > MAX_CURVE_PRICE for x in trades):
        return {}                                     # mispriced data
    low = min(v['mc'] for v in variants.values()) / sol_usd / SUPPLY
    if max((x.get('price', 0) for x in trades), default=0) < low:
        return {}                                     # never reached any line: most coins stop here
    coin = Coin(trades, created_t, low)
    size = costs.size_usd / sol_usd
    entries, out = {}, {}
    for vid, v in variants.items():
        ek = (v['mc'], v['buy'], v['buyers'], v['holders'], v['age'], v.get('wait', 0))
        if ek not in entries:
            entries[ek] = coin.entry(dict(zip(('mc', 'buy', 'buyers', 'holders', 'age', 'wait'), ek)), sol_usd)
        i0 = entries[ek]
        if i0 is None:
            continue
        r = coin.trade(i0, v['exit'], v.get('whale'), size, costs, migrated_t)
        if r:
            t0, t1, cost, got, _ex = r
            out[vid] = [round(t0, 1), round(t1, 1), round(100 * (got / cost - 1), 2), round(got - cost, 5), round(cost, 5)]
    return out


class LabPaper:
    """Replays each coin whose launch the feed saw, once, ~2 hours after launch, through every strategy. Engine loop."""

    def __init__(self, cfg, store, db):
        self.cfg, self.store, self.db, self.costs = cfg, store, db, Costs(cfg)
        self.done: set[str] = set(); self.started_t = time.time(); self.running = False; self.coins = 0

    async def step(self, now, sol_usd):
        import asyncio
        if not sol_usd:
            return 0
        cut = now - (max(v['age'] for v in VARIANTS.values()) * 60 + MAX_HOLD_S + 300)
        with self.store.lock:
            due = [(m, t) for m, t in self.store.created.items() if t <= cut and m not in self.done]
        n = 0
        for m, t in due:
            self.done.add(m)
            if t < self.started_t:
                continue
            with self.store.lock:
                L = list(self.store.trades.get(m) or []); mig = self.store.migrated.get(m)
            self.coins += 1
            res = await asyncio.to_thread(replay, L, t, sol_usd, self.costs, mig)
            if res:
                self.db.add_lab(m, t, {'sol_usd': sol_usd, 'v': res}); n += 1
        if len(self.done) > 50_000:
            with self.store.lock:
                live = set(self.store.created)
            self.done &= live
        return n


# ---------- report ----------
def stats(trades):
    """trades: [[entry_t, exit_t, ret_pct, pnl_sol, cost_sol]] -> n, win%, avg%, median%, P&L SOL."""
    if not trades:
        return {'n': 0}
    r = [x[2] for x in trades]
    return {'n': len(r), 'win_pct': round(100 * sum(1 for v in r if v > 0) / len(r), 1), 'avg_pct': round(statistics.mean(r), 2),
            'med_pct': round(statistics.median(r), 2), 'pnl_sol': round(sum(x[3] for x in trades), 3)}


def wallet(trades, start_usd, size_usd, sol_usd):
    """A fake wallet trading these (in time order) with a fixed size: a trade is skipped when the free balance cannot pay it.
    Returns final dollars, trades taken / skipped, worst drawdown and the balance after each day."""
    bal = start_usd; open_ = []; taken = skipped = 0; peak = bal; dd = 0.0; daily = {}
    for t0, t1, ret, _pnl, _cost in sorted(trades):
        while open_ and open_[0][0] <= t0:
            _, back = heapq.heappop(open_); bal += back
        if bal < size_usd:
            skipped += 1; continue
        bal -= size_usd; taken += 1
        heapq.heappush(open_, (t1, size_usd * (1 + ret / 100)))
        eq = bal + sum(v for _, v in open_)
        peak = max(peak, eq); dd = max(dd, 1 - eq / peak if peak else 0)
        daily[time.strftime('%m-%d', time.gmtime(t0))] = round(eq, 2)
    bal += sum(v for _, v in open_)
    return {'final_usd': round(bal, 2), 'taken': taken, 'skipped': skipped, 'max_drawdown_pct': round(100 * dd, 1), 'daily': daily}


class _Acc:
    """Running stats of one strategy on one side of the split; returns kept as 4-byte floats for the median (low memory)."""
    __slots__ = ('n', 'wins', 'pnl', 'rets')

    def __init__(self):
        from array import array
        self.n = self.wins = 0; self.pnl = 0.0; self.rets = array('f')

    def add(self, tr):
        self.n += 1; self.wins += tr[2] > 0; self.pnl += tr[3]; self.rets.append(tr[2])

    def stats(self):
        if not self.n:
            return {'n': 0}
        return {'n': self.n, 'win_pct': round(100 * self.wins / self.n, 1), 'avg_pct': round(sum(self.rets) / self.n, 2),
                'med_pct': round(statistics.median(self.rets), 2), 'pnl_sol': round(self.pnl, 3)}


def report(rows, start_usd=100.0, size_usd=10.0, min_n=30, test_frac=0.5, again=None):
    """rows: [{'t': launch time, 'v': {vid: trade}}] in any order, or an iterable in time order with again() giving it a second
    time (streamed from SQLite: nothing but running stats and two strategies' trades in memory).
    Walk-forward: rank on the first part, judge on the rest."""
    if again is None:
        rows = sorted(rows, key=lambda r: r['t']); again = lambda: rows
        if not rows:
            return {'coins': 0}
        t_min, t_max = rows[0]['t'], rows[-1]['t']
    else:
        t_min, t_max = rows
    if t_min is None:
        return {'coins': 0}
    split = t_min + (t_max - t_min) * (1 - test_frac)
    train, test = defaultdict(_Acc), defaultdict(_Acc); n_train = n_test = 0
    for r in again():
        side = train if r['t'] < split else test
        if r['t'] < split: n_train += 1
        else: n_test += 1
        for vid, tr in r['v'].items():
            side[vid].add(tr)
    tr_stats = {v: a.stats() for v, a in train.items()}
    te_stats = lambda v: test[v].stats() if v in test else {'n': 0}
    ranked = sorted((v for v, s in tr_stats.items() if s['n'] >= min_n and not v.startswith('user')), key=lambda v: tr_stats[v]['avg_pct'], reverse=True)
    top = ranked[:5]
    pick = top[0] if top else None
    out = {'coins': n_train + n_test, 'split_t': split, 'train_coins': n_train, 'test_coins': n_test, 'strategies_tried': len(VARIANTS),
           'user': {'train': tr_stats.get('user', {'n': 0}), 'test': te_stats('user')},
           'user_tpsl': {'train': tr_stats.get('user_tpsl', {'n': 0}), 'test': te_stats('user_tpsl')},
           'top_train': [{'vid': v, 'train': tr_stats[v], 'test': te_stats(v)} for v in top],
           'pick': pick,
           'positive_on_train': sum(1 for v in ranked if tr_stats[v]['avg_pct'] > 0),
           'positive_on_test': sum(1 for v in ranked if te_stats(v).get('avg_pct', -1) > 0)}
    keep = {'user'} | ({pick} if pick else set()); trades = defaultdict(list)
    for r in again():
        if r['t'] >= split:
            for v in keep & r['v'].keys():
                trades[v].append(r['v'][v])
    out['wallets'] = {'user': wallet(trades['user'], start_usd, size_usd, None)}
    if pick:
        out['wallets']['bot'] = wallet(trades[pick], start_usd, size_usd, None)
    return out


def report_db(con, since, **kw):
    """The report streamed from a lab_trades table."""
    t_min, t_max = con.execute('SELECT MIN(created_t), MAX(created_t) FROM lab_trades WHERE created_t > ?', (since,)).fetchone()
    rows = lambda: ({'t': t, 'v': json.loads(d)['v']} for t, d in
                    con.execute('SELECT created_t, data FROM lab_trades WHERE created_t > ? ORDER BY created_t', (since,)))
    return report((t_min, t_max), again=rows, **kw)


def format_report(rep):
    if not rep.get('coins'):
        return 'lab: no coins replayed yet'
    f = lambda s: (f"n={s['n']:>4} win {s.get('win_pct', 0):>5}% avg {s.get('avg_pct', 0):>7}% med {s.get('med_pct', 0):>7}% "
                   f"P&L {s.get('pnl_sol', 0):>8} SOL") if s.get('n') else 'n=   0'
    lines = [f"lab: {rep['coins']} coins traded by at least one strategy · {rep['strategies_tried']} strategies · "
             f"learn on {rep['train_coins']} coins, judge on the next {rep['test_coins']}",
             f"strategies positive when learning: {rep['positive_on_train']} · still positive on unseen coins: {rep['positive_on_test']}",
             '', f"{'user (your rules)':<44} learn {f(rep['user']['train'])}", f"{'':<44} judge {f(rep['user']['test'])}"]
    if rep.get('user_tpsl'):
        lines += [f"{'user_tpsl (your entry, SL -20% / TP +100%)':<44} learn {f(rep['user_tpsl']['train'])}",
                  f"{'':<44} judge {f(rep['user_tpsl']['test'])}"]
    lines.append('')
    for x in rep['top_train']:
        lines += [f"{x['vid']:<44} learn {f(x['train'])}", f"{'':<44} judge {f(x['test'])}"]
    lines.append('')
    for k, w in rep['wallets'].items():
        name = 'your rules' if k == 'user' else f"bot's pick ({rep['pick']})"
        lines.append(f"fake $100 wallet, {name}: ${w['final_usd']} · {w['taken']} trades ({w['skipped']} skipped, no free cash) · "
                     f"worst drop {w['max_drawdown_pct']}% · by day {w['daily']}")
    return '\n'.join(lines)


if __name__ == '__main__':          # read-only: python -m narrative_alerts.lab [days] [db path] [dollars per trade]
    import sqlite3
    days = float(sys.argv[1]) if len(sys.argv) > 1 else 7
    path = sys.argv[2] if len(sys.argv) > 2 else os.environ.get('DB_PATH', 'narrative_alerts.sqlite')
    con = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    size = float(sys.argv[3]) if len(sys.argv) > 3 else 10.0      # fake wallet's dollars per trade
    print(format_report(report_db(con, time.time() - days * 86400, size_usd=size)))
