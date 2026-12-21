"""Shadow paper trading: no orders, no wallet, no credits. When a Hot board entry's hour is over, replay the real curve trades
we recorded after it joined and ask "what would a simple bot have made?" for a few fixed exit rules.

The fills try to be honest rather than flattering:
- the bot buys `latency_s` after the coin joined the board, at the curve price at that moment;
- an exit rule fires on a trade, and the sale fills `latency_s` later, at the curve price then (a dump keeps going while we react);
- the pump.fun fee is paid on the buy and on the sale, plus a fixed network/priority cost per transaction;
- our own size moves the price along the bonding curve (constant product, pump.fun virtual reserves).
A position still open at the end of the hour is sold at the last price. If the coin left the curve (migration) while we held
it, the sale is at the last curve price: the PumpSwap price is not replayed.

Run `python -m narrative_alerts.shadow [hours]` next to the database for the results table (read-only)."""
import json, os, statistics, sys, time
from launch_risk.features import SUPPLY

CURVE_K = 30.0 * 1_073_000_000          # pump.fun constant product, SOL x tokens (virtual reserves)
# the SOL curve completes (migration) near 115 virtual SOL, i.e. ~411 SOL market cap: a higher curve price is bad data
MAX_CURVE_MC_SOL = 420.0
MAX_CURVE_PRICE = MAX_CURVE_MC_SOL / SUPPLY
HOLD_S = 3600

# name -> (take profit x, stop loss x, trailing drop from the peak). None = not used. Fixed on purpose: tuning them on the same
# week we judge them on would only fit the noise.
STRATEGIES = {
    'tp50_sl20': (1.5, 0.8, None),
    'tp100_sl30': (2.0, 0.7, None),
    'trail30': (None, 0.7, 0.3),
    'hold_1h': (None, None, None),
}
GROUPS = ('all', 'safe', 'unsafe', 'bundled', 'buyers_40', 'net_15sol')


def _buy(sol_in: float, price: float) -> float:
    """Tokens received for sol_in (after the fee) on the curve at this price."""
    vsol = (CURVE_K * price) ** 0.5; vtok = CURVE_K / vsol
    return vtok - CURVE_K / (vsol + sol_in)


def _sell(tokens: float, price: float) -> float:
    """SOL received (before the fee) for tokens on the curve at this price."""
    vsol = (CURVE_K * price) ** 0.5; vtok = CURVE_K / vsol
    return vsol - CURVE_K / (vtok + tokens)


def _price_at(trades: list[dict], t: float) -> float | None:
    """Curve price right after the last trade at or before t."""
    p = None
    for x in trades:
        if x['t'] > t:
            break
        p = x['price']
    return p


def simulate(trades: list[dict], entered_t: float, size_sol=0.5, fee_pct=1.25, tx_cost_sol=0.0005, latency_s=2.0,
             hold_s=HOLD_S, migrated_t=None, strategies=STRATEGIES) -> dict | None:
    """trades: the coin's curve trades in time order, priced in SOL per token. Returns {strategy: result} or None when the
    recording does not cover the entry (restart, coin not in memory)."""
    if any(x.get('q') for x in trades):
        return None         # paired with USDC, a stock or another coin: not the SOL curve these fills model
    L = [x for x in trades if x.get('price', 0) > 0 and x.get('sol_curve', True)]
    if not L or L[0]['t'] > entered_t:
        return None
    if any(x['price'] > MAX_CURVE_PRICE for x in L if x['t'] <= entered_t + hold_s):
        return None         # a price the pump.fun SOL curve cannot reach (mispriced data, another curve): not simulated
    t_in = entered_t + latency_s
    p_in = _price_at(L, t_in)
    if not p_in:
        return None
    fee = fee_pct / 100
    tokens = _buy(size_sol * (1 - fee), p_in)
    if tokens <= 0:
        return None
    cost = size_sol + tx_cost_sol
    end = entered_t + hold_s
    if migrated_t and migrated_t < end:
        end = migrated_t
    path = [x for x in L if t_in < x['t'] <= end]
    out = {}
    for name, (tp, sl, trail) in strategies.items():
        peak, reason, t_sig = p_in, 'end_of_hour', None
        for x in path:
            p = x['price']; peak = max(peak, p); r = p / p_in
            if tp and r >= tp:
                reason = 'take_profit'
            elif sl and r <= sl:
                reason = 'stop_loss'
            elif trail and p <= peak * (1 - trail) and peak > p_in:
                reason = 'trailing'
            else:
                continue
            t_sig = x['t']
            break
        if t_sig is None:
            t_out = end
            p_out = _price_at(L, end) or p_in
            if migrated_t and migrated_t < entered_t + hold_s:
                reason = 'migrated'
        else:
            t_out = min(t_sig + latency_s, end)
            p_out = _price_at(L, t_out) or p_in
        got = _sell(tokens, p_out) * (1 - fee) - tx_cost_sol
        out[name] = {'pnl_sol': round(got - cost, 4), 'ret_pct': round(100 * (got / cost - 1), 1), 'exit': reason,
                     'hold_s': round(t_out - t_in), 'exit_x': round(p_out / p_in, 3)}
    out['_entry'] = {'mc_sol': round(p_in * SUPPLY, 2), 'size_sol': size_sol, 'latency_s': latency_s, 'fee_pct': fee_pct}
    return out


def groups_of(safe: bool, data: dict) -> list[str]:
    g = ['all', 'safe' if safe else 'unsafe']
    if 'bundled_launch' in (data.get('fails') or []):
        g.append('bundled')
    if (data.get('buyers') or 0) >= 40:
        g.append('buyers_40')
    if (data.get('net_buy_sol') or 0) >= 15:
        g.append('net_15sol')
    return g


def plausible(results: dict) -> bool:
    """False for a simulated trade whose prices the SOL curve cannot reach (stored before that check existed)."""
    mc = (results.get('_entry') or {}).get('mc_sol') or 0
    if not mc or mc > MAX_CURVE_MC_SOL:
        return False
    return all((r.get('exit_x') or 0) * mc <= MAX_CURVE_MC_SOL for k, r in results.items() if k != '_entry')


def report(rows: list[dict]) -> dict:
    """rows: [{'groups': [...], 'results': {strategy: {...}}}]. Per group and strategy: trades, win rate, average and median
    return, best single return, total P&L in SOL. Trades with impossible curve prices are left out and counted."""
    bad = [r for r in rows if not plausible(r['results'])]
    rows = [r for r in rows if plausible(r['results'])]
    table = []
    for g in GROUPS:
        rs = [r for r in rows if g in r['groups']]
        for s in STRATEGIES:
            res = [r['results'][s] for r in rs if s in r['results']]
            if not res:
                continue
            rets = [x['ret_pct'] for x in res]
            exits = {}
            for x in res:
                exits[x['exit']] = exits.get(x['exit'], 0) + 1
            table.append({'group': g, 'strategy': s, 'trades': len(res),
                          'win_pct': round(100 * sum(1 for v in rets if v > 0) / len(res), 1),
                          'avg_ret_pct': round(statistics.mean(rets), 1), 'median_ret_pct': round(statistics.median(rets), 1),
                          'best_ret_pct': max(rets),
                          'total_pnl_sol': round(sum(x['pnl_sol'] for x in res), 3), 'exits': exits})
    return {'trades_simulated': len(rows), 'left_out_bad_prices': len(bad), 'table': table,
            'note': 'Simulated on recorded pump.fun curve trades: entry and exits 2 s late, pump.fun fee both ways, own price '
                    'impact. No real orders. A positive average return over a full week would be the first sign of an edge.'}


def format_table(rep: dict) -> str:
    lines = [f"trades simulated: {rep['trades_simulated']} (left out, impossible curve prices: {rep.get('left_out_bad_prices', 0)})",
             f"{'group':<10} {'strategy':<11} {'n':>5} {'win%':>6} {'avg%':>7} {'med%':>7} {'best%':>7} {'P&L SOL':>9}  exits"]
    for r in rep['table']:
        ex = ' '.join(f'{k}:{v}' for k, v in sorted(r['exits'].items()))
        lines.append(f"{r['group']:<10} {r['strategy']:<11} {r['trades']:>5} {r['win_pct']:>6} {r['avg_ret_pct']:>7} "
                     f"{r['median_ret_pct']:>7} {r['best_ret_pct']:>7} {r['total_pnl_sol']:>9}  {ex}")
    return '\n'.join(lines)


if __name__ == '__main__':          # read-only: python -m narrative_alerts.shadow [hours] [db path]
    import sqlite3
    hours = float(sys.argv[1]) if len(sys.argv) > 1 else 168
    path = sys.argv[2] if len(sys.argv) > 2 else os.environ.get('DB_PATH', 'narrative_alerts.sqlite')
    con = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    rows = [{'groups': json.loads(g), 'results': json.loads(r)}
            for g, r in con.execute('SELECT groups, results FROM shadow_trades WHERE entered_t > ?', (time.time() - hours * 3600,))]
    print(format_table(report(rows)))
