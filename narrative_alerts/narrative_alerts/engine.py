"""The loop: every few seconds pick tokens that are getting real activity, run the safety gate, read their X post, ask Claude
about the story, combine story + engagement into a score and a tier, alert, then measure what the price did in the next hour."""
import asyncio, collections, logging, time
from launch_risk.features import SUPPLY
from . import onchain, shadow, safety as safety_mod
from .engagement import engagement
from .hot import HotBoard
from .gmgn import GMGN
from .runners import RunnerBoard
from .scanner import ScannerPaper
from .paper import PaperWallet
from .mc_alerts import McAlerts
from .lab import LabPaper
from .metadata import fetch_metadata
from .narrative import build_context, fetch_image
from .tiers import ORDER, tier_for, at_least

log = logging.getLogger('engine')
OUTCOME_WINDOW_S = 3600


def combine(story: float, eng: float | None, narrative: dict, cfg) -> float:
    """Final narrative score 0-100. The story (Claude) is the base; X engagement moves it up or down by up to
    ENGAGEMENT_SWING/2 (default +-20%): engagement 50 leaves it as is, 100 adds 20%, 0 takes 20% off.
    Red flags are not subtracted again: Claude's story score already accounts for them."""
    if eng is None:
        score = story * 0.85            # no measurable X post: the story alone, discounted
    else:
        swing = cfg.engagement_swing
        score = story * (1 - swing / 2 + swing * eng / 100)
    if narrative.get('is_copycat'):
        score = min(score, 44)          # never above "low"
    return round(max(0.0, min(100.0, score)), 1)


class Engine:
    def __init__(self, cfg, store, db, client, xsource, judge, notifier, market=None, gmgn_client=None):
        self.quote_dec_tried = {}
        self.quote_jumps = {}       # quote mint -> (new SOL price, times seen in a row): a big jump waits to be confirmed
        self.cfg, self.store, self.db, self.c, self.x, self.judge, self.notify = cfg, store, db, client, xsource, judge, notifier
        self.market = market        # SOL/USD, kept with each check so market caps can be shown in dollars
        self.meta_cache: dict[str, dict | None] = {}
        self.gmgn = GMGN(gmgn_client or client, cfg.gmgn_api_key, cfg.gmgn_url) if getattr(cfg, 'gmgn_api_key', '') else None
        self.adopt_unknown = {}         # orphan -> tries with no exact launch time
        self.names = collections.deque(); self._seen_names = set()   # (t, name, symbol) of launches, last 24 h
        self.claude_calls = collections.deque()
        self.x_posts: dict[str, dict[str, float]] = {}    # X post id -> {mint: first seen}, last 24 h
        self._load_x_posts()
        self.busy: set[str] = set()
        self.adopt_tried: dict[str, float] = {}    # orphan mint -> last on-chain lookup
        self.backfilled = 0                         # launches recovered from the chain since start
        self.hot = HotBoard(cfg, store, db)
        self.scanner = ScannerPaper(cfg, store, db) if getattr(cfg, 'scan_paper', False) else None
        self.lab = LabPaper(cfg, store, db) if getattr(cfg, 'lab', False) else None
        self.paper = PaperWallet(cfg, store, db, market) if getattr(cfg, 'paper_live', False) else None
        if self.paper is not None:
            self.paper.notifier = notifier
        self.mc_alerts = McAlerts(cfg, store, db, notifier, client, market) if getattr(cfg, 'mc_alerts', False) and market else None
        self.runners = RunnerBoard(cfg, db, market, notifier, recheck=self.recheck) if market else None
        self.sem = asyncio.Semaphore(4)

    # ---------- helpers ----------
    def _load_x_posts(self):
        """Rebuild 'tokens using the same X post' from the last 24 h of evaluations, so a restart does not forget copies."""
        try:
            for ev in self.db.recent_with_x(time.time() - 86400):
                d = ev['data']; link = (d.get('meta') or {}).get('x') or {}
                key = link.get('tweet_id') or link.get('user') or link.get('community_id')
                if key:
                    self.x_posts.setdefault(key, {}).setdefault(ev['mint'], ev['evaluated_t'])
                src = str(((d.get('x') or {}).get('source_post') or {}).get('id') or '')
                if src:
                    self.x_posts.setdefault('src:' + src, {}).setdefault(ev['mint'], ev['evaluated_t'])
        except Exception:
            log.exception('could not rebuild the X post index')

    def _ingest_names(self, now):
        with self.store.lock:
            items = [(t, m, (self.store.meta.get(m) or {})) for m, t in self.store.created.items() if m not in self._seen_names]
        for t, m, meta in items:
            self._seen_names.add(m); self.names.append((t, (meta.get('name') or '').strip().lower(), (meta.get('symbol') or '').strip().lower()))
        while self.names and self.names[0][0] < now - 86400:
            self.names.popleft()
        if len(self._seen_names) > 200_000:
            self._seen_names = set(list(self._seen_names)[-100_000:])

    def copies(self, name, symbol):
        n, s = (name or '').strip().lower(), (symbol or '').strip().lower()
        return {'same_name': max(0, sum(1 for _, a, _b in self.names if a and a == n) - 1),
                'same_symbol': max(0, sum(1 for _, _a, b in self.names if b and b == s) - 1)}

    def is_late_copy(self, mint, name, created_t, key, x):
        """True if an earlier token already used the same X post (or the post it links to), or 2+ earlier launches had
        the same name. The first one is never skipped, so the original still gets read, re-reads included."""
        keys = [key] + (['src:' + str(x['source_post'].get('id'))] if x and x.get('source_post') and x['source_post'].get('id') else [])
        for k in keys:
            seen = self.x_posts.get(k) or {}
            mine = seen.get(mint)
            if mine is not None and any(t < mine for m, t in seen.items() if m != mint):
                return True
        n = (name or '').strip().lower()
        return bool(n) and sum(1 for t, a, _b in self.names if a == n and t < created_t) >= 2

    def _claude_budget_ok(self, now):
        while self.claude_calls and self.claude_calls[0] < now - 3600:
            self.claude_calls.popleft()
        if len(self.claude_calls) >= self.cfg.max_claude_calls_per_hour:
            return False
        if self.cfg.max_claude_usd_per_day > 0 and self.db.claude_usd(now - 86400)['usd'] >= self.cfg.max_claude_usd_per_day:
            return False
        return True

    def candidates(self, now):
        cfg, out = self.cfg, []
        with self.store.lock:
            for m, tc in self.store.created.items():
                age = now - tc
                if age > cfg.max_age_s or m in self.busy:
                    continue
                if age < cfg.min_age_s:
                    # young coins wait MIN_AGE_SEC, unless already past the 'Buying now' line ($5k): those are read at once
                    L0 = self.store.trades.get(m) or []; sol = getattr(self.hot, 'sol_usd', None)
                    if not (L0 and sol and L0[-1]['price'] * SUPPLY * sol >= getattr(cfg, 'mc_alert_usd', float('inf'))):
                        continue
                if (not cfg.rate_mayhem or cfg.block_mayhem) and (self.store.meta.get(m) or {}).get('mayhem'):
                    continue            # mayhem coins: on the Hot board and in lookups, but no Claude read (RATE_MAYHEM)
                L = self.store.trades.get(m) or []
                if len(L) < cfg.min_trades or not all(x.get('sol_curve', True) for x in L[:5]):
                    continue
                mc = L[-1]['price'] * SUPPLY
                if mc < cfg.min_mc_sol or len({x['wallet'] for x in L if x['side'] == 'buy'}) < cfg.min_unique_buyers:
                    continue
                out.append((mc, m))
        out.sort(reverse=True)    # most active first
        ready = []
        for _mc, m in out:
            n, last_t, _alerted = self.db.history(m)
            if n >= cfg.max_evals_per_token or (last_t and now - last_t < cfg.reeval_after_s):
                continue
            last = self.db.last_rated_score(m) if n else None
            if last is not None and last < cfg.reeval_min_score:      # too far from any alert: don't pay to read it again
                continue
            ready.append(m)
        return ready[:8]

    # ---------- tokens whose launch the feed missed ----------
    def orphans(self, now):
        """Mints trading on the curve with real activity whose CreateEvent we never saw (websocket gap or restart)."""
        cfg, out = self.cfg, []
        with self.store.lock:
            for m, L in self.store.trades.items():
                if m in self.store.created or len(L) < cfg.min_trades or now - L[-1]['t'] > 120:
                    continue
                if not cfg.rate_mayhem and m in (getattr(self.store, 'orphan_mayhem', None) or ()):
                    continue
                if now - self.adopt_tried.get(m, 0) < 600 or not all(x.get('sol_curve', True) for x in L[-5:]):
                    continue
                if len({x['wallet'] for x in L if x['side'] == 'buy'}) < cfg.min_unique_buyers or L[-1]['price'] * SUPPLY < cfg.min_mc_sol:
                    continue
                out.append((L[0]['t'], m, (getattr(self.store, 'orphan_creator', {}) or {}).get(m),
                        (getattr(self.store, 'orphan_launchpad', {}) or {}).get(m)))
        return out[:3]

    async def adopt_orphans(self, now):
        cfg = self.cfg
        for first_t, m, creator, launchpad in self.orphans(now):
            self.adopt_tried[m] = now
            t0 = exact = None
            if cfg.backfill and not launchpad:        # pump.fun coin: try to read the missed launch from the chain first
                txs, t0, exact = await onchain.launch_backfill(self.c, cfg.rpc_url, cfg.backfill_rpc_url, m, first_t,
                                                               max_txs=cfg.backfill_max_txs)
                if txs and self._replay(m, txs):
                    self.backfilled += 1
                    log.info('launch of %s recovered from the chain (%d transactions before the feed saw it)', m, len(txs)); continue
            meta = await onchain.token_metadata(self.c, cfg.rpc_url, m)
            if not meta:
                log.info('orphan %s: no on-chain metadata (older token standard); skipped', m)
                self._expire(m); continue
            if t0 is None:
                t0, exact = await onchain.first_seen_time(self.c, cfg.rpc_url, m)
            if not exact:
                # the chain lookup failed or stopped before the first transaction (a busy coin: 5,000+ of them). Its oldest one
                # is then recent, and taking it (or the first trade we saw) as the launch made 30-minute-old coins read '4 min
                # old' after restarts (Dec 31). DexScreener's pair creation time is the launch of a pump.fun curve.
                pc = await self._pair_created(m)
                if pc and (t0 is None or pc <= t0 + 5):
                    t0, exact = pc, True
                elif t0 is not None and now - t0 > cfg.max_age_s:
                    pass                                   # at least that old: past the window either way
                else:
                    n = self.adopt_unknown[m] = self.adopt_unknown.get(m, 0) + 1
                    if n >= 3:
                        log.info('orphan %s: launch time still unknown after %d tries; skipped', m, n)
                        self.adopt_unknown.pop(m, None); self._expire(m); continue
                    self.adopt_tried[m] = now - 540
                    log.info('orphan %s: launch time unknown (chain lookup incomplete); retry in 1 min', m)
                    continue
            self.adopt_unknown.pop(m, None)
            created = min(t0, first_t)
            if now - created > cfg.max_age_s:
                log.info('orphan %s $%s: launched %.0f min ago, past the window', m, meta['symbol'], (now - created) / 60)
                self._expire(m); continue          # its trades are dropped and later ones ignored: no endless list, no repeated log
            with self.store.lock:
                if m in self.store.created:
                    continue
                self.store.created[m] = created
                self.store.meta[m] = {**meta, 'creator': creator, 'adopted': True, 'launch_time_exact': exact,
                                      **({'mayhem': True} if m in (getattr(self.store, 'orphan_mayhem', None) or ()) else {}),
                                      **({'launchpad': launchpad} if launchpad else {})}
            log.info('adopted %s $%s (launch missed by the feed, %.0f min old)', m, meta['symbol'], (now - created) / 60)
        if len(self.adopt_unknown) > 2000:
            self.adopt_unknown.clear()
        if len(self.adopt_tried) > 5000:
            for k in [k for k, t in self.adopt_tried.items() if t < now - 3600]:
                self.adopt_tried.pop(k, None)

    async def _pair_created(self, m):
        if not self.market or not hasattr(self.market, 'tokens_many'):
            return None
        try:
            return ((await self.market.tokens_many([m])).get(m) or {}).get('pair_created_t')
        except Exception:
            return None

    def _expire(self, m):
        if hasattr(self.store, 'expire_locked'):
            self.store.expire_locked(m)

    def _replay(self, mint, txs) -> bool:
        """Feed the recovered transactions to the live store as if the feed had seen them. True when the launch (CreateEvent)
        was among them: the token then counts as seen live, with its real creator, first buyers and launch trades."""
        for tx in txs:
            self.store.on_notification(onchain.as_notification(tx), t_recv=tx['t'])
        with self.store.lock:
            L = self.store.trades.get(mint)
            if L:
                L.sort(key=lambda y: (y.get('slot') or 0, y['t']))      # the recovered trades go before the ones seen live
            ok = mint in self.store.created
            if ok:
                for name in ('orphan_creator', 'orphan_launchpad'):
                    (getattr(self.store, name, None) or {}).pop(mint, None)
                getattr(self.store, 'orphan_mayhem', set()).discard(mint)
        return ok

    def _hot_flag(self, mint, safe):
        """Verdicts a later check cannot see again are kept as warnings: the Hot board's 'unsafe', and a creator dump seen
        earlier (after a restart the launch trades are gone from memory)."""
        try:
            hc = self.db.hot_call(mint)
        except Exception:
            hc = None
        if hc and not hc['safe'] and not any(w['code'] == 'hot_board_unsafe' for w in safe['warnings']):
            codes = ', '.join(c.replace('_', ' ') for c in hc['fails'][:3]) or 'failed checks'
            safe['warnings'].append({'code': 'hot_board_unsafe', 'detail': f'the Hot board marked it unsafe earlier ({codes})'})
        if not any(c['code'] == 'dev_dumped' for c in safe['fails'] + safe['warnings']):
            try:        # seen at an earlier check: a re-check after a restart (launch no longer in memory) must not lose it
                past = self.db.past_flag(mint, 'dev_dumped')
            except Exception:
                past = None
            if past:
                safe['warnings'].append({'code': 'dev_dumped', 'detail': past + ' (seen at an earlier check)'})
        return safe

    def recheck(self, mint, now=None):
        """Safety again on the trades the live feed holds now (no network). None when the feed no longer has the token.
        'fresh' is False when its last recorded trade is older than RUNNERS_SAFETY_FRESH_MIN (after migration the feed stops
        seeing trades, so the fake-volume checks only cover the curve)."""
        cfg, now = self.cfg, now or time.time()
        with self.store.lock:
            trades = list(self.store.trades.get(mint) or []); meta0 = dict(self.store.meta.get(mint) or {}); created_t = self.store.created.get(mint)
        if not trades or meta0.get('adopted'):
            return None
        creator = meta0.get('creator')
        creators = self.store.creators()
        try:
            hist = self.store.creator_db.history(creator, created_t or now, exclude=mint) if creator else None
        except Exception:
            hist = None
        safe = self._hot_flag(mint, safety_mod.evaluate(trades, now, creator, cfg, max(0, len(creators.get(creator, [])) - 1) if creator else 0,
                                                        hist, mayhem=bool(meta0.get('mayhem'))))
        safe['checked_t'] = now; safe['last_trade_t'] = trades[-1]['t']
        safe['fresh'] = now - trades[-1]['t'] <= cfg.runners_safety_fresh_s
        return safe

    # ---------- one token ----------
    async def evaluate(self, mint):
        cfg, now = self.cfg, time.time()
        with self.store.lock:
            trades = list(self.store.trades.get(mint) or []); meta0 = dict(self.store.meta.get(mint) or {}); created_t = self.store.created.get(mint)
        creator = meta0.get('creator')
        creators = self.store.creators()
        creator_24h = max(0, len(creators.get(creator, [])) - 1) if creator else 0
        try:
            hist = self.store.creator_db.history(creator, created_t or now, exclude=mint) if creator else None
        except Exception:
            hist = None
        base = {'mint': mint, 'symbol': meta0.get('symbol'), 'name': meta0.get('name'), 'created_t': created_t, 'evaluated_t': now}
        q, qinfo = self.store.quote_of(mint) if hasattr(self.store, 'quote_of') else (None, None)
        if meta0.get('launchpad'):
            base['launchpad'] = meta0['launchpad']
        if q:
            base['quote'] = {'mint': q, 'symbol': qinfo.get('symbol'), 'name': qinfo.get('name')}
        if self.market:
            try:
                base['sol_usd'] = await self.market.sol_usd()
            except Exception:
                pass

        oc = None
        if meta0.get('adopted'):    # first trades missing: real holders from the chain
            price = trades[-1]['price'] if trades else None
            curve_tokens = trades[-1].get('rtok') if trades else None       # quote-paired trades carry the curve's tokens
            if curve_tokens is None:
                curve_tokens = ((3.219e10 / price) ** 0.5 - 279_900_000) if price else None    # x*y=k of the pump.fun SOL curve
            oc = await onchain.holders(self.c, cfg.rpc_url, mint, creator, curve_tokens)
        safe = self._hot_flag(mint, safety_mod.evaluate(trades, now, creator, cfg, creator_24h, hist, onchain=oc, mayhem=bool(meta0.get('mayhem'))))
        if not safe['passed']:      # cheap, no network: don't spend X / Claude calls on it
            self.db.add_eval({**base, 'status': 'blocked', 'safety_passed': False, 'data': {'safety': safe}})
            return None

        if mint not in self.meta_cache:
            self.meta_cache[mint] = await fetch_metadata(self.c, meta0.get('uri', ''), cfg.ipfs_gateway)
            if len(self.meta_cache) > 5000:
                for k in list(self.meta_cache)[:1000]:
                    self.meta_cache.pop(k, None)
        meta = self.meta_cache[mint]
        link = (meta or {}).get('x')
        if not link and self.gmgn is not None:      # the dev may have added the X after launch: GMGN knows it
            g = await self.gmgn.token(mint, now)
            if g and g.get('x'):
                link = g['x']
                meta = {**(meta or {}), 'x': link, 'x_source': 'gmgn', 'gmgn': g.get('stats') or {}}
                log.info('X of %s $%s found on GMGN: %s', mint, base['symbol'], link.get('url'))
            elif g:
                meta = {**(meta or {}), 'gmgn': g.get('stats') or {}}
        if cfg.require_x_link and not link:
            self.db.add_eval({**base, 'status': 'no_x_link', 'safety_passed': True, 'data': {'safety': safe, 'meta': meta}})
            return None

        if cfg.check_mint_authorities:
            safe = self._hot_flag(mint, safety_mod.evaluate(trades, now, creator, cfg, creator_24h, hist,
                                                            mint=await safety_mod.mint_check(self.c, cfg.rpc_url, mint), onchain=oc,
                                                            mayhem=bool(meta0.get('mayhem'))))
            if not safe['passed']:
                self.db.add_eval({**base, 'status': 'blocked', 'safety_passed': False, 'data': {'safety': safe, 'meta': meta}})
                return None

        if not self._claude_budget_ok(now):
            log.warning('Claude budget reached (MAX_CLAUDE_CALLS_PER_HOUR or MAX_CLAUDE_USD_PER_DAY); %s waits', mint); return None
        key = link.get('tweet_id') or link.get('user') or link.get('community_id') or ''
        seen = self.x_posts.setdefault(key, {}); seen.setdefault(mint, now)
        for k in [k for k, v in self.x_posts.items() if all(t < now - 86400 for t in v.values())]:
            self.x_posts.pop(k, None)
        same_x = sum(1 for m, t in seen.items() if m != mint and t > now - 86400)
        x, mentions = await asyncio.gather(self.x.read(link), self.x.mentions(mint, base['symbol'] or ''))
        eng = engagement(x, mentions, now)
        xw = safety_mod.x_account_warnings(x, base['symbol'], base['name'], now, cfg)
        if xw:      # shown with the call, kept for Still climbing; Claude sees them too
            safe = {**safe, 'warnings': safe['warnings'] + xw}
        imgs = []
        for url in ([(meta or {}).get('image')] + ((x or {}).get('images') or []))[:3]:
            img = await fetch_image(self.c, url, cfg.ipfs_gateway) if url else None
            if img:
                imgs.append(img)
        if x and x.get('source_post'):
            src_id = str(x['source_post'].get('id') or '')
            if src_id:
                s2 = self.x_posts.setdefault('src:' + src_id, {}); s2.setdefault(mint, now)
                same_x = max(same_x, sum(1 for m in s2 if m != mint))
        copies = self.copies(base['name'], base['symbol'])
        if cfg.skip_copies and self.is_late_copy(mint, base['name'], created_t or now, key, x):
            # another token already used this X post, or 3+ tokens share the name: a copy, capped below any alert anyway
            self.db.add_eval({**base, 'status': 'copy_skipped', 'safety_passed': True,
                              'data': {'safety': safe, 'meta': meta, 'x': x, 'same_x_post': same_x, 'copies': copies}})
            return None
        ctx = build_context(base, meta, x, {**copies, 'same_x': same_x})
        if xw and ctx.get('x'):
            ctx['x']['account_warnings'] = [w['detail'] for w in xw]
        self.claude_calls.append(now)
        read = await self.judge.judge(ctx, imgs[:2])
        cost = getattr(self.judge, 'last_cost', None)
        if read is None:
            self.db.add_eval({**base, 'status': 'judge_failed', 'safety_passed': True,
                              'data': {'safety': safe, 'meta': meta, 'x': x, **({'claude': cost} if cost else {})}})
            return None
        nar = read.model_dump()
        score = combine(nar['story_score'], eng['score'], nar, cfg)
        tier = tier_for(score)
        row = {**base, 'status': 'rated', 'tier': tier, 'score': score, 'story_score': nar['story_score'], 'engagement_score': eng['score'],
               'safety_passed': True, 'data': {'narrative': nar, 'engagement': eng, 'x': x, 'mentions': mentions, 'meta': meta,
                                               'safety': safe, 'copies': ctx['same_name_tokens_last_24h'],
                                               'same_x_post': same_x, **({'claude': cost} if cost else {})}}
        row['id'] = self.db.add_eval(row)
        _n, _t, alerted_tiers = self.db.history(mint)
        upgrade = all(ORDER.index(tier) < ORDER.index(a) for a in alerted_tiers)   # first alert, or a better tier than before
        if at_least(tier, cfg.alert_min_tier) and upgrade:
            res = await self.notify.alert(row); self.db.set_alerted(row['id']); row['alerted'] = True
            log.info('ALERT %s $%s %s %.0f -> %s', tier, base['symbol'], mint, score, res)
        else:
            log.info('rated %s $%s %.0f', tier, base['symbol'], score)
        dc = getattr(self.notify, 'discord', None)
        if dc is not None and dc.enabled and at_least(tier, cfg.discord_calls_min_tier):
            try:
                await dc.call(row)
            except Exception:
                log.exception('discord post failed for %s', mint)
        return row

    # ---------- coins paired with USDC, a tokenized stock or another coin instead of SOL ----------
    async def refresh_quotes(self, now):
        """Keeps the SOL price of every quote token in use, so those coins' trades count in SOL like the rest."""
        if not self.market or not hasattr(self.store, 'set_quote'):
            return
        with self.store.lock:
            seen = list(self.store.quote_seen)
        if not seen:
            return
        sol = await self.market.sol_usd()
        prices = await self.market.quotes_usd(seen[-300:])
        for q in seen[-300:]:
            info = self.store.quotes.get(q) or {}
            dec = info.get('decimals')
            if dec is None:
                if len(self.quote_dec_tried) > 5000:
                    self.quote_dec_tried = {k: v for k, v in self.quote_dec_tried.items() if v > now - 300}
                if self.quote_dec_tried.get(q, 0) > now - 300:
                    continue
                self.quote_dec_tried[q] = now
                dec = await onchain.mint_decimals(self.c, self.cfg.rpc_url, q)     # once per quote token
                if dec is None:
                    continue
            usd, symbol, name = prices.get(q) or (None, None, None)
            if not usd and info.get('sol'):
                continue             # DexScreener gave nothing this round: keep the last good price, never fall back to a curve
            if not usd and sol:      # a fresh pump.fun coin used as quote, unknown to DexScreener: its price on its own curve
                with self.store.lock:
                    Lq = self.store.trades.get(q) or []; mq = self.store.meta.get(q) or {}
                    tq = self.store.created.get(q); migrated = q in self.store.migrated
                    # only a young coin we saw launched on pump.fun, still on its curve: trades filed under an established
                    # token's mint are not its price
                    if (mq and tq and now - tq < 3 * 3600 and not migrated and Lq and Lq[-1]['price'] > 0
                            and Lq[-1].get('sol_curve', True) and not Lq[-1].get('q')):
                        usd, symbol, name = Lq[-1]['price'] * sol, mq.get('symbol'), mq.get('name')
            if usd and sol:
                if not self._quote_price_ok(q, usd / sol, info.get('sol'), symbol or info.get('symbol')):
                    continue
                self.store.set_quote(q, symbol or info.get('symbol'), dec, usd / sol, name or info.get('name'))
            elif not info:
                self.store.set_quote(q, symbol, dec, None, name)        # price not found yet: its coins' trades wait unpriced
                log.info('no price yet for quote token %s', q)

    QUOTE_JUMP_X = 3.0          # a quote token's SOL price moving more than this between two checks (30 s) is suspect
    QUOTE_JUMP_CONFIRM = 3      # ...and is used only once the same new level is seen this many times in a row
    QUOTE_HUGE_X = 100.0        # beyond 100x (a decimals slip, a fake pool): the new level must hold ~10 minutes
    QUOTE_HUGE_CONFIRM = 20

    def _quote_price_ok(self, q, new, old, symbol):
        """Guards the SOL price of a quote token (HYPE, WBTC, a stock...). Every trade of the coins paired with it is converted at
        this price, so one bad reading (a thin or fake pool, a stale feed) turns a dead coin into a 7,000x on the Hot board and
        in the results. A jump beyond QUOTE_JUMP_X waits until the same level comes back QUOTE_JUMP_CONFIRM times in a row."""
        if not old or 1 / self.QUOTE_JUMP_X <= new / old <= self.QUOTE_JUMP_X:
            self.quote_jumps.pop(q, None)
            return True
        prev = self.quote_jumps.get(q)
        n = prev[1] + 1 if prev and 0.8 <= new / prev[0] <= 1.25 else 1
        need = self.QUOTE_HUGE_CONFIRM if max(new / old, old / new) > self.QUOTE_HUGE_X else self.QUOTE_JUMP_CONFIRM
        if n >= need:
            self.quote_jumps.pop(q, None)
            log.warning('quote %s (%s) price moved %.4g -> %.4g SOL, confirmed %d times: using it', q, symbol, old, new, n)
            return True
        self.quote_jumps[q] = (new, n)
        log.warning('quote %s (%s) price jump %.4g -> %.4g SOL (%.0fx) ignored for now (%d/%d)', q, symbol, old, new,
                    max(new / old, old / new), n, need)
        return False

    def memory_stats(self):
        """Sizes of what the process keeps in memory (admin /api/debug/memory), to find what grows."""
        st = self.store
        with st.lock:
            out = {'store_created': len(st.created), 'store_trades_coins': len(st.trades),
                   'store_trades_rows': sum(len(v) for v in st.trades.values()), 'store_meta': len(st.meta),
                   'store_migrated': len(st.migrated), 'store_expired': len(getattr(st, 'expired', ()))}
        out.update(meta_cache=len(self.meta_cache), names=len(self.names), seen_names=len(self._seen_names), x_posts=len(self.x_posts),
                   adopt_tried=len(self.adopt_tried), quote_dec_tried=len(self.quote_dec_tried), busy=len(self.busy),
                   hot_members=len(self.hot.members))
        if self.market:
            out.update(market_tok=len(self.market._tok), market_ref=len(self.market._ref))
        if self.mc_alerts:
            out.update(mc_tried=len(self.mc_alerts.tried), mc_done=len(self.mc_alerts.done))
        if self.runners:
            out.update(runner_members=len(self.runners.members), runner_held=len(self.runners.held))
        if self.scanner:
            out.update(scanner_done=len(self.scanner.done))
        if self.lab:
            out.update(lab_done=len(self.lab.done))
        return out

    async def _discord_guarded(self, now):
        dc = getattr(self.notify, 'discord', None)
        if dc is None or not dc.enabled:
            return
        try:
            await dc.results(now, self.market)
        except Exception:
            log.exception('discord results failed')

    async def _runners_guarded(self, now):
        try:
            await self.runners.update(now)
        except Exception:
            log.exception('runners board update failed')

    async def _quotes_guarded(self, now):
        try:
            await self.refresh_quotes(now)
        except Exception:
            log.exception('quote prices failed')

    async def _adopt_guarded(self, now):
        if getattr(self, '_adopting', False):       # a backfill can take a minute: never two at once (public RPC rate limits)
            return
        self._adopting = True
        try:
            await self.adopt_orphans(now)
        except Exception:
            log.exception('adopting missed launches failed')
        finally:
            self._adopting = False

    async def _guarded(self, mint):
        async with self.sem:
            try:
                await self.evaluate(mint)
            except Exception:
                log.exception('evaluation of %s failed', mint)
            finally:
                self.busy.discard(mint)

    # ---------- outcomes ----------
    def update_outcomes(self, now):
        """For each rated token: market cap when rated, peak and current market cap during the next hour (from the recorder)."""
        for ev in self.db.open_outcomes(now - OUTCOME_WINDOW_S - 3600):
            with self.store.lock:
                L = list(self.store.trades.get(ev['mint']) or [])
            if not L:
                continue
            t0 = ev['evaluated_t']; before = [x for x in L if x['t'] <= t0]; after = [x for x in L if t0 < x['t'] <= t0 + OUTCOME_WINDOW_S]
            if not before:
                continue
            mc0 = before[-1]['price'] * SUPPLY
            peak = max([mc0] + [x['price'] * SUPPLY for x in after]); last = after[-1]['price'] * SUPPLY if after else mc0
            trough = min([mc0] + [x['price'] * SUPPLY for x in after])
            self.db.set_outcome(ev['id'], {'mc_at_rating_sol': round(mc0, 1), 'peak_mc_1h_sol': round(peak, 1), 'mc_now_sol': round(last, 1),
                                           'peak_x': round(peak / mc0, 2), 'now_x': round(last / mc0, 2), 'trough_x': round(trough / mc0, 2),
                                           'minutes': round(min(now - t0, OUTCOME_WINDOW_S) / 60, 1), 'final': now - t0 >= OUTCOME_WINDOW_S})

    async def update_hot_outcomes(self, now):
        """For each token that joined the Hot board: peak, lowest and last market cap in the hour after it joined (live feed;
        after a migration to PumpSwap the last value comes from DexScreener)."""
        calls = self.db.open_hot_calls(now - OUTCOME_WINDOW_S - 3600)
        if not calls:
            return
        done, need_mk = [], []
        for c in calls:
            with self.store.lock:
                L = [x for x in (self.store.trades.get(c['mint']) or []) if x['price'] > 0]; mig = self.store.migrated.get(c['mint'])
            t0, mc0 = c['entered_t'], c['mc_sol']
            if self.cfg.shadow and now - t0 >= OUTCOME_WINDOW_S:
                self._shadow(c, L, mig)
            after = [x for x in L if t0 < x['t'] <= t0 + OUTCOME_WINDOW_S]
            if not mc0:
                continue
            peak = max([mc0] + [x['price'] * SUPPLY for x in after]); trough = min([mc0] + [x['price'] * SUPPLY for x in after])
            last = after[-1]['price'] * SUPPLY if after else mc0
            final = now - t0 >= OUTCOME_WINDOW_S
            o = {'peak_x': round(peak / mc0, 2), 'now_x': round(last / mc0, 2), 'trough_x': round(trough / mc0, 2),
                 'minutes': round(min(now - t0, OUTCOME_WINDOW_S) / 60, 1), 'final': final, 'migrated': bool(mig and mig <= t0 + OUTCOME_WINDOW_S)}
            done.append((c, o))
            if final and o['migrated']:
                need_mk.append(c['mint'])
        mks = await self.market.tokens_many(need_mk) if (need_mk and self.market) else {}
        sol = await self.market.sol_usd() if mks else None
        for c, o in done:
            mk = mks.get(c['mint'])
            if mk and mk.get('mc_usd') and sol:
                x = mk['mc_usd'] / sol / c['mc_sol']
                o['now_x'] = round(x, 2); o['peak_x'] = round(max(o['peak_x'], x), 2); o['now_source'] = 'dexscreener'
            self.db.set_hot_outcome(c['id'], o)

    def _shadow(self, c, L, mig):
        """Shadow paper trade for a Hot board entry whose hour is over (simulated on the recorded trades, no real order)."""
        cfg = self.cfg
        try:
            res = shadow.simulate(L, c['entered_t'], cfg.shadow_size_sol, cfg.shadow_fee_pct, cfg.shadow_tx_cost_sol,
                                  cfg.shadow_latency_s, OUTCOME_WINDOW_S, mig)
            if res:
                self.db.add_shadow(c['mint'], c['entered_t'], c.get('safe'), shadow.groups_of(c.get('safe'), c.get('data') or {}), res)
        except Exception:
            log.exception('shadow paper trade failed for %s', c['mint'])

    async def _mc_guarded(self, now):
        self.mc_alerts.running = True
        try:
            await self.mc_alerts.step(now)
        except Exception:
            log.exception('buying now alerts failed')
        finally:
            self.mc_alerts.running = False

    async def _lab_guarded(self, now):
        self.lab.running = True
        try:
            n = await self.lab.step(now, await self.market.sol_usd())
            if n:
                log.info('strategy lab: %d coins traded by at least one strategy (%d replayed so far)', n, self.lab.coins)
        except Exception:
            log.exception('strategy lab failed')
        finally:
            self.lab.running = False

    async def _scan_guarded(self, now):
        self.scanner.running = True
        try:
            n = await self.scanner.step(now, await self.market.sol_usd())
            if n:
                log.info('scanner paper: %d new simulated trades (%d coins replayed so far)', n, self.scanner.coins_checked)
        except Exception:
            log.exception('scanner paper failed')
        finally:
            self.scanner.running = False

    async def _paper_guarded(self, now):
        self.paper.running = True
        try:
            await self.paper.step(now)
        except Exception:
            log.exception('paper wallet failed')
        finally:
            self.paper.running = False

    async def _hot_outcomes_guarded(self, now):
        try:
            await self.update_hot_outcomes(now)
        except Exception:
            log.exception('hot outcomes failed')

    # ---------- loop ----------
    async def run(self):
        last_outcomes = last_adopt = last_hot = last_quotes = last_runners = last_scan = last_lab = 0.0
        while True:
            try:
                now = time.time()
                self._ingest_names(now)
                for m in self.candidates(now):
                    self.busy.add(m); asyncio.create_task(self._guarded(m))
                if now - last_hot >= 10:
                    last_hot = now
                    try:
                        self.hot.update(now)
                    except Exception:
                        log.exception('hot board update failed')
                if self.runners and now - last_runners >= 60:
                    last_runners = now; asyncio.create_task(self._runners_guarded(now))
                if now - last_quotes >= 30:
                    last_quotes = now; asyncio.create_task(self._quotes_guarded(now))
                if self.paper and not self.paper.running:
                    asyncio.create_task(self._paper_guarded(now))
                if self.mc_alerts and not self.mc_alerts.running:
                    asyncio.create_task(self._mc_guarded(now))
                if self.lab and self.market and now - last_lab >= 60 and not self.lab.running:
                    last_lab = now; asyncio.create_task(self._lab_guarded(now))
                if self.scanner and self.market and now - last_scan >= 60 and not self.scanner.running:
                    last_scan = now; asyncio.create_task(self._scan_guarded(now))
                if now - last_adopt > 30:
                    last_adopt = now; asyncio.create_task(self._adopt_guarded(now))
                if now - last_outcomes > 60:
                    self.update_outcomes(now); last_outcomes = now
                    asyncio.create_task(self._hot_outcomes_guarded(now))
                    asyncio.create_task(self._discord_guarded(now))
                    if self.market:
                        self.hot.sol_usd = await self.market.sol_usd()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception('scan failed')
            await asyncio.sleep(self.cfg.scan_every_s)
