"""Hot board: tokens people are buying right now, whatever their narrative. Every few seconds, from the live pump.fun feed,
the net SOL bought in the last 5 minutes and how many different wallets bought. A token joins when buying is strong and leaves
when it fades (lower bar to stay than to join, so the list does not flicker). Ranked by net buying. The safety checks still run:
fake volume, rugs and scam creators are marked and hidden by default."""
import time
from launch_risk.features import SUPPLY
from . import safety as safety_mod


def buy_activity(trades: list[dict], now: float, window: float) -> dict | None:
    cut = now - window
    i = len(trades)
    while i > 0 and trades[i - 1]['t'] > cut:     # trades are in time order: walk back to the window start
        i -= 1
    recent = trades[i:]
    if not recent:
        return None
    buys = [x for x in recent if x['side'] == 'buy']
    sells = [x for x in recent if x['side'] != 'buy']
    buy_sol, sell_sol = sum(x['sol'] for x in buys), sum(x['sol'] for x in sells)
    p0 = trades[i - 1]['price'] if i > 0 else recent[0]['price']
    p1 = recent[-1]['price']
    return {'buy_sol': round(buy_sol, 3), 'sell_sol': round(sell_sol, 3), 'net_buy_sol': round(buy_sol - sell_sol, 3),
            'buys': len(buys), 'sells': len(sells), 'buyers': len({x['wallet'] for x in buys}),
            'sellers': len({x['wallet'] for x in sells}), 'change_pct': round(100 * (p1 / p0 - 1), 1) if p0 else None,
            'mc_sol': round(p1 * SUPPLY, 2), 'last_t': recent[-1]['t']}


class HotBoard:
    def __init__(self, cfg, store, db):
        self.cfg, self.store, self.db = cfg, store, db
        self.members: dict[str, float] = {}       # mint -> when it joined
        self.sol_usd = None                       # set by the engine, stored with each entry
        self.items: list[dict] = []
        self.updated_t = 0.0

    def update(self, now: float | None = None) -> list[dict]:
        cfg, now = self.cfg, now or time.time()
        with self.store.lock:
            active = [(m, list(L), dict(self.store.meta.get(m) or {}), self.store.created.get(m))
                      for m, L in self.store.trades.items()
                      if L and L[-1]['t'] > now - cfg.hot_window_s and m in self.store.created and m not in self.store.migrated]
        cands = []
        for m, L, meta, created in active:
            if cfg.block_mayhem and meta.get('mayhem'):
                continue        # BLOCK_MAYHEM: mayhem coins never reach the board
            if not all(x.get('sol_curve', True) for x in L[-5:]):
                continue
            a = buy_activity(L, now, cfg.hot_window_s)
            if not a:
                continue
            stay = m in self.members
            need_buyers = cfg.hot_stay_buyers if stay else cfg.hot_enter_buyers
            need_net = cfg.hot_stay_net_sol if stay else cfg.hot_enter_net_sol
            if a['buyers'] >= need_buyers and a['net_buy_sol'] >= need_net:
                cands.append((a['net_buy_sol'], m, L, meta, created, a))
        cands.sort(key=lambda c: c[0], reverse=True)
        cands = cands[:cfg.hot_max]
        creators = self.store.creators() if cands else {}
        tiers = self.db.latest_rated(c[1] for c in cands) if cands else {}
        items, members = [], {}
        for _net, m, L, meta, created, a in cands:
            creator = meta.get('creator')
            try:
                hist = self.store.creator_db.history(creator, created or now, exclude=m) if creator else None
            except Exception:
                hist = None
            safe = safety_mod.evaluate(L, now, creator, cfg, max(0, len(creators.get(creator, [])) - 1) if creator else 0, hist,
                                       mayhem=bool(meta.get('mayhem')))
            new = m not in self.members
            members[m] = self.members.get(m, now)
            ev = tiers.get(m) or {}
            if new and L[-1]['price'] > 0:       # first time on the board: remember it, to measure what it did next
                try:
                    self.db.add_hot_call({'mint': m, 'symbol': meta.get('symbol'), 'name': meta.get('name'), 'entered_t': now,
                                          'mc_sol': L[-1]['price'] * 1e9, 'sol_usd': self.sol_usd, 'safe': safe['passed'],
                                          'tier': ev.get('tier'), 'data': {'buyers': a['buyers'], 'net_buy_sol': a['net_buy_sol'],
                                                                           'age_s': round(now - created) if created else None,
                                                                           'fails': [f['code'] for f in safe['fails']]}})
                except Exception:
                    pass
            q = meta.get('quote') or L[-1].get('q')
            qi = (getattr(self.store, 'quotes', {}) or {}).get(q) or {} if q else {}
            items.append({'mint': m, 'symbol': meta.get('symbol'), 'name': meta.get('name'), 'created_t': created,
                          'age_s': round(now - created) if created else None, 'on_board_s': round(now - members[m]), **a,
                          'safe': safe['passed'], 'fails': [f['detail'] for f in safe['fails']][:2],
                          'warnings': [w['code'] for w in safe['warnings']], 'adopted': bool(meta.get('adopted')),
                          'tier': ev.get('tier'), 'score': ev.get('score'), 'launchpad': meta.get('launchpad'),
                          'quote': {'mint': q, 'symbol': qi.get('symbol'), 'name': qi.get('name')} if q else None})
        self.members, self.items, self.updated_t = members, items, now
        return items

    def state(self) -> dict:
        c = self.cfg
        return {'items': self.items, 'updated_t': self.updated_t, 'window_s': c.hot_window_s,
                'rules': {'enter_buyers': c.hot_enter_buyers, 'enter_net_sol': c.hot_enter_net_sol,
                          'stay_buyers': c.hot_stay_buyers, 'stay_net_sol': c.hot_stay_net_sol}}
