"""Runners board ("Still climbing"): of the tokens the bot rated in the last hours, the ones whose market cap kept going up after
the rating, also after they moved to PumpSwap. Prices from DexScreener (one call per 30 tokens, every minute). A token joins at
RUNNERS_ENTER_X times its market cap at the rating while still rising over the last hour, and leaves when it falls under
RUNNERS_STAY_X or drops RUNNERS_MAX_DRAWDOWN from the best level seen on the board."""
import json, logging, time
from .safety import BOT_WARNINGS, X_WARNINGS

log = logging.getLogger('runners')


class RunnerBoard:
    def __init__(self, cfg, db, market, notifier=None, recheck=None):
        self.cfg, self.db, self.market, self.notifier = cfg, db, market, notifier
        self.recheck = recheck      # mint -> safety now (engine.recheck), or None
        self.held: dict[str, str] = {}   # mint -> reasons last logged
        self.members: dict[str, dict] = {}      # mint -> {'joined': t, 'peak_x': x}
        try:                                    # kept across restarts: a member dipping under its 1 h start stays on the board
            self.members = json.loads(db.get('runner_members') or '{}') if db is not None and hasattr(db, 'get') else {}
        except Exception:
            self.members = {}
        self.items: list[dict] = []
        self.updated_t = 0.0

    async def update(self, now: float | None = None) -> list[dict]:
        cfg, now = self.cfg, now or time.time()
        first, last = {}, {}
        statuses = ('rated', 'no_x_link') if cfg.runners_include_no_x else ('rated',)
        for r in self.db.rated_since(now - cfg.runners_hours * 3600, statuses):      # oldest first
            first.setdefault(r['mint'], r)      # measured from the first time the bot looked at it (rated or not)
            if r['status'] == 'rated' or last.get(r['mint'], {}).get('status') != 'rated':
                last[r['mint']] = r             # the latest rating; a coin never rated keeps its latest skipped check
        # 'Buying now' alerts ($5k) count as the first look too: Still climbing measures from whichever came first
        for a in (self.db.mc_alerts_since(now - cfg.runners_hours * 3600) if hasattr(self.db, 'mc_alerts_since') else []):
            r = {'mint': a['mint'], 'symbol': a.get('symbol'), 'name': a.get('name'), 'status': 'mc_alert', 'evaluated_t': a['t'],
                 'created_t': a.get('created_t'), 'tier': a.get('tier'), 'score': a.get('score'), 'safety_passed': 1,
                 'data': {'safety': {'metrics': {'mc_sol': a.get('mc_sol')}, 'warnings': [{'code': c} for c in a.get('warnings') or []]},
                          'sol_usd': a.get('sol_usd'), 'launchpad': a.get('launchpad')}}
            f0 = first.get(a['mint'])
            if f0 is None or a['t'] < f0['evaluated_t']:
                first[a['mint']] = r
            last.setdefault(a['mint'], r)
        by_name: dict[str, set] = {}      # same ticker, different coins (copies): flagged so nobody buys the wrong one
        for m, r in first.items():
            k = (r.get('symbol') or '').strip().lower()
            if k:
                by_name.setdefault(k, set()).add(m)
        sol_now = await self.market.sol_usd() if first else None
        base = {}
        for m, r in first.items():
            d = r['data'] or {}; mc_sol = ((d.get('safety') or {}).get('metrics') or {}).get('mc_sol'); sol = d.get('sol_usd') or sol_now
            if mc_sol and sol:
                base[m] = mc_sol * sol
        markets = await self.market.tokens_many(list(base)) if base else {}
        cands, members = [], {}
        for m, mc0 in base.items():
            mk = markets.get(m)
            if not mk or not mk.get('mc_usd'):
                if m in self.members:       # no data this minute: keep it rather than flicker
                    members[m] = self.members[m]
                continue
            x = mk['mc_usd'] / mc0; ch = mk.get('change_pct') or {}
            mem = self.members.get(m)
            if mem:
                peak = max(mem['peak_x'], x)
                keep = x >= cfg.runners_stay_x and x >= peak * (1 - cfg.runners_max_drawdown)
            else:
                peak = x
                keep = x >= cfg.runners_enter_x and (ch.get('h1') or 0) > 0
            if keep and x > 1000 and (mk.get('txns_h1') or 0) < 10:
                keep = False        # broken market data (a pool with almost no trades and an absurd price)
            if keep:
                members[m] = {'joined': mem['joined'] if mem else now, 'peak_x': peak}
                cands.append((x, m, mk, mc0))
        cands.sort(key=lambda c: c[0], reverse=True)
        items = []
        for x, m, mk, mc0 in cands[:cfg.runners_max]:
            r, r0 = last[m], first[m]
            twins = by_name.get((r.get('symbol') or '').strip().lower(), set()) - {m}
            items.append({'same_name': len(twins),'mint': m, 'symbol': r.get('symbol') or mk.get('symbol'), 'name': r.get('name') or mk.get('name'),
                          'tier': r.get('tier'), 'score': r.get('score'), 'no_x_link': r.get('status') == 'no_x_link', 'from_mc_alert': r0.get('status') == 'mc_alert', 'launchpad': (r.get('data') or {}).get('launchpad'), 'rated_t': r0['evaluated_t'], 'created_t': r0.get('created_t'),
                          'safe': bool(r.get('safety_passed')),
                          'safety_warnings': [w.get('code') for w in ((r.get('data') or {}).get('safety') or {}).get('warnings') or []],
                          'mc_at_rating_usd': round(mc0), 'mc_usd': mk['mc_usd'],
                          'x': round(x, 2), 'peak_x': round(members[m]['peak_x'], 2), 'change_pct': mk.get('change_pct') or {},
                          'on_curve': mk.get('on_curve'), 'dex': mk.get('dex'), 'volume_h24_usd': mk.get('volume_h24_usd'),
                          'liquidity_usd': mk.get('liquidity_usd'), 'txns_h1': mk.get('txns_h1'), 'pair_created_t': mk.get('pair_created_t'), 'on_board_s': round(now - members[m]['joined'])})
        new = items      # every member without an alert row yet is checked each minute (see _alerts)
        self.members, self.items, self.updated_t = members, items, now
        if hasattr(self.db, 'put') and members != getattr(self, '_saved', None):
            try:
                self.db.put('runner_members', json.dumps(members)); self._saved = dict(members)
            except Exception:
                pass
        await self._alerts(new, now)
        return items

    async def _alerts(self, new, now):
        """One alert per token, ever, while it is on the board: once it passed safety, has enough liquidity to exit and is really
        still rising (RUNNERS_ALERT_MIN_H1_PCT over the last hour). A member that does not qualify yet is checked again next minute.
        A restart does not skip anyone: only a sent alert is remembered, so members on the board at start still get theirs."""
        cfg = self.cfg
        for i in new:
            if self.db.runner_alert_exists(i['mint']):
                continue
            h1 = (i.get('change_pct') or {}).get('h1')
            since_mig = None if i.get('on_curve') or not i.get('pair_created_t') else now - i['pair_created_t']
            ok = (cfg.runners_alerts and self.notifier is not None and i['safe'] and (i.get('liquidity_usd') or 0) >= cfg.runners_alert_min_liq_usd
                  and h1 is not None and h1 >= cfg.runners_alert_min_h1_pct
                  and (i.get('txns_h1') or 0) >= cfg.runners_alert_min_txns_h1
                  and (i.get('on_curve') or (since_mig is not None and since_mig >= cfg.runners_alert_min_since_migration_s)))
            if not ok:
                continue
            i = self._checked(i, now)
            if not i['safe'] or not self.db.add_runner_alert(i, now, True):
                continue
            try:
                await self.notifier.runner_alert(i)
                log.info('still climbing alert: %s $%s %.1fx', i['mint'], i.get('symbol'), i['x'])
            except Exception:
                log.exception('still climbing alert failed for %s', i['mint'])

    def _checked(self, i, now):
        """Safety again at alert time. A fail, or bot activity (dust buys, wallets trading 5+ times; an earlier unsafe Hot
        board verdict is only shown), holds the alert back; it is checked again next minute. 'safety_fresh' says whether the fake-volume
        checks saw trades from the last minutes or only the curve before migration."""
        s = None
        if self.recheck is not None:
            try:
                s = self.recheck(i['mint'], now)
            except Exception:
                log.exception('safety re-check failed for %s', i['mint'])
        if s is None:
            # no trades to check again (coin no longer in memory): the bot signs seen at the rating still hold it back
            out = {**i, 'safety_rechecked': False, 'safety_fresh': False}
            why = [c + ' (seen when rated)' for c in (i.get('safety_warnings') or []) if c in BOT_WARNINGS]
            before = self._held_before(i['mint'], now)
            if before:      # held by a re-check before a restart wiped the trades: still held
                why.append(before + ' (held before a restart)')
            if why:
                self._hold(i, why, now, save=False); out['safe'] = False
            return out
        bots = [w['code'] for w in s['warnings'] if w['code'] in BOT_WARNINGS]
        out = {**i, 'safety_rechecked': True, 'safety_fresh': bool(s.get('fresh')), 'safety_checked_t': now,
               'safety_warnings': [w['code'] for w in s['warnings']]
                                  + [c for c in (i.get('safety_warnings') or []) if c in X_WARNINGS]}
        if not s['passed'] or bots:
            self._hold(i, [f['code'] for f in s['fails']] + bots, now)
            out['safe'] = False
        elif self._held_before(i['mint'], now):
            self._save_hold(i['mint'], '', now)       # the re-check passes now: forget the earlier hold
        return out

    def _hold(self, i, why, now, save=True):
        """Log once per token and reason that its alert is held back; re-check holds are kept in the database so a restart
        (which empties the trades in memory) does not let the alert out on the older rating."""
        if self.held.get(i['mint']) != ', '.join(why):
            self.held[i['mint']] = ', '.join(why)
            log.info('still climbing alert held for %s $%s: %s', i['mint'], i.get('symbol'), ', '.join(why))
            if save:
                self._save_hold(i['mint'], ', '.join(why), now)
        if len(self.held) > 2000:
            self.held.clear()

    def _save_hold(self, mint, why, now):
        try:
            self.db.put('runner_held:' + mint, json.dumps({'why': why, 't': now}))
        except Exception:
            pass

    def _held_before(self, mint, now):
        """Reasons a re-check held this token back in the last RUNNERS_HOURS, or ''."""
        try:
            v = json.loads(self.db.get('runner_held:' + mint) or '{}')
        except Exception:
            return ''
        return v.get('why') or '' if now - (v.get('t') or 0) < self.cfg.runners_hours * 3600 else ''

    def state(self) -> dict:
        c = self.cfg
        return {'items': self.items, 'updated_t': self.updated_t,
                'rules': {'hours': c.runners_hours, 'enter_x': c.runners_enter_x, 'stay_x': c.runners_stay_x,
                          'max_drawdown_pct': round(c.runners_max_drawdown * 100)}}
