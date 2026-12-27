"""'Buying now' alerts: every coin that crosses MC_ALERT_USD ($5,000) within its first MC_ALERT_MAX_AGE_MIN (1 hour) and passes
the safety checks gets one alert, the moment it crosses (checked every few seconds, no minimum age), whatever its narrative.
The alert says what is known: market cap, age, buyers, net buying, top 10 holders and launch bundle, marked healthy (both under
RISKY_TOP10_PCT / RISKY_BUNDLE_PCT, 35%) or risky (up to MAX_TOP10_PCT / MAX_BUNDLE_PCT, 45%). People decide whether to trade.
A coin that fails safety when it crosses is checked again every MC_ALERT_RECHECK_SEC while it stays above the line and young.
'Still climbing' then follows these alerts: coins that kept going up after it (runners.py)."""
import logging, time
from launch_risk.features import SUPPLY
from . import safety as safety_mod, onchain
from .hot import buy_activity

log = logging.getLogger('mc_alerts')


def risk_of(metrics: dict, cfg) -> str:
    top10, bundle = metrics.get('top10_pct') or 0, metrics.get('bundle_pct') or 0
    return 'risky' if top10 > cfg.risky_top10_pct or bundle > cfg.risky_bundle_pct else 'healthy'


class McAlerts:
    def __init__(self, cfg, store, db, notifier, client, market):
        self.cfg, self.store, self.db, self.notify, self.c, self.market = cfg, store, db, notifier, client, market
        self.tried: dict[str, float] = {}      # mint -> last safety check
        self.done: set[str] = set()            # alerted, or never will be (mint authority...)
        self.running = False
        self.sent = 0

    def due(self, now, sol_usd):
        """Coins above the line, young enough, not alerted, not checked in the last MC_ALERT_RECHECK_SEC."""
        cfg = self.cfg
        line = cfg.mc_alert_usd / sol_usd / SUPPLY
        out = []
        with self.store.lock:
            for m, tc in self.store.created.items():
                if m in self.done or now - tc > cfg.mc_alert_max_age_s or now - self.tried.get(m, 0) < cfg.mc_alert_recheck_s:
                    continue
                L = self.store.trades.get(m)
                if not L or L[-1]['price'] < line or not L[-1].get('sol_curve', True) or m in self.store.migrated:
                    continue
                out.append((m, tc, list(L), dict(self.store.meta.get(m) or {})))
        return out

    async def step(self, now=None):
        cfg, now = self.cfg, now or time.time()
        sol = await self.market.sol_usd() if self.market else None
        if not sol:
            return 0
        cands = self.due(now, sol)
        creators = self.store.creators() if cands else {}
        n = 0
        for m, tc, L, meta in cands:
            self.tried[m] = now
            if self.db.mc_alert_exists(m):
                self.done.add(m); continue
            if cfg.block_mayhem and meta.get('mayhem'):
                self.done.add(m); continue
            creator = meta.get('creator')
            try:
                hist = self.store.creator_db.history(creator, tc, exclude=m) if creator else None
            except Exception:
                hist = None
            n24 = max(0, len(creators.get(creator, [])) - 1) if creator else 0
            safe = safety_mod.evaluate(L, now, creator, cfg, n24, hist, mayhem=bool(meta.get('mayhem')))
            if not safe['passed']:
                continue                                  # checked again in MC_ALERT_RECHECK_SEC while it stays up
            oc = None
            if meta.get('adopted'):                       # launch missed by the feed: our trades lack the first buys, read holders on-chain
                oc = await self.onchain_holders(m, creator, L)
                if oc is None or oc.get('ok') is None:
                    continue                              # unknown holders: try again later rather than call it healthy
                safe = safety_mod.evaluate(L, now, creator, cfg, n24, hist, onchain=oc, mayhem=bool(meta.get('mayhem')))
                if not safe['passed']:
                    continue
            if cfg.check_mint_authorities:
                mint = await safety_mod.mint_check(self.c, cfg.rpc_url, m)
                safe = safety_mod.evaluate(L, now, creator, cfg, n24, hist, mint=mint, onchain=oc, mayhem=bool(meta.get('mayhem')))
                if not safe['passed']:
                    if any(f['code'] in ('mint_authority_active', 'freeze_authority_active', 'dangerous_token_extensions') for f in safe['fails']):
                        self.done.add(m)                  # will not change
                    continue
            item = self.item(m, tc, L, meta, safe, now, sol)
            if not self.db.add_mc_alert(item):
                self.done.add(m); continue
            self.done.add(m); n += 1; self.sent += 1
            log.info('buying now alert: %s $%s $%.0f %s (top10 %s%%, bundle %s%%, age %ss)', m, item['symbol'], item['mc_usd'],
                     item['risk'], item['top10_pct'], item['bundle_pct'], item['age_s'])
            try:
                await self.notify.mc_alert(item)
            except Exception:
                log.exception('buying now alert failed for %s', m)
        if len(self.tried) > 20_000:
            cut = now - cfg.mc_alert_max_age_s - 600
            self.tried = {k: v for k, v in self.tried.items() if v > cut}
            with self.store.lock:
                live = set(self.store.created)
            self.done &= live
        return n

    async def onchain_holders(self, m, creator, L):
        price = L[-1]['price']; curve_tokens = L[-1].get('rtok')
        if curve_tokens is None:
            curve_tokens = (3.219e10 / price) ** 0.5 - 279_900_000      # x*y=k of the pump.fun SOL curve (as engine.py)
        try:
            return await onchain.holders(self.c, self.cfg.rpc_url, m, creator, curve_tokens)
        except Exception:
            log.warning('on-chain holders failed for %s', m); return None

    def item(self, m, tc, L, meta, safe, now, sol):
        cfg = self.cfg; mt = safe.get('metrics') or {}
        a = buy_activity(L, now, cfg.hot_window_s) or {}
        q = meta.get('quote') or L[-1].get('q')
        qi = (getattr(self.store, 'quotes', {}) or {}).get(q) or {} if q else {}
        rated = self.db.latest_rated([m]).get(m) or {} if hasattr(self.db, 'latest_rated') else {}
        mc_sol = L[-1]['price'] * SUPPLY
        return {'mint': m, 'symbol': meta.get('symbol'), 'name': meta.get('name'), 't': now, 'created_t': tc,
                'age_s': round(now - tc), 'mc_sol': round(mc_sol, 2), 'mc_usd': round(mc_sol * sol), 'sol_usd': sol,
                'buyers': mt.get('unique_buyers'), 'trades': mt.get('n_trades'), 'top10_pct': mt.get('top10_pct'),
                'bundle_pct': mt.get('bundle_pct'), 'risk': risk_of(mt, cfg),
                'net_buy_sol_5m': a.get('net_buy_sol'), 'buyers_5m': a.get('buyers'),
                'warnings': [w['code'] for w in safe.get('warnings') or []],
                'warning_lines': safety_mod.warning_lines(safe.get('warnings')), 'launchpad': meta.get('launchpad'),
                'quote': {'mint': q, 'symbol': qi.get('symbol'), 'name': qi.get('name')} if q else None,
                'tier': rated.get('tier'), 'score': rated.get('score')}
