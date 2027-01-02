"""Paper wallet that trades like the owner: it buys every coin the bot alerts as Buying now (safety passed), the moment of the
alert, and never sells on its own except at the stop loss (PAPER_STOP_PCT, 30% under the entry). Everything else is sold by
the owner from the Paper page. No wallet, no real orders.

- Entry: PAPER_SIZE_SOL (2 SOL) at the curve price PAPER_LATENCY_SEC after the alert, moving the curve by its own size, paying
  the owner's costs (SCAN_FEE_PCT per side: pump.fun + app, and SCAN_TX_SOL per transaction).
- Cash is real: an alert is skipped when the wallet cannot pay for it (the page counts them).
- Prices: the live curve while the feed holds the coin; DexScreener after migration or once the feed forgets it.
- PAPER_SINCE resets the wallet: only positions opened from that moment count.
"""
import html, logging, time
from launch_risk.features import SUPPLY
from .shadow import _buy, _sell, _price_at

log = logging.getLogger('paper')

SCHEMA = '''CREATE TABLE IF NOT EXISTS paper_positions (id INTEGER PRIMARY KEY AUTOINCREMENT, mint TEXT, symbol TEXT, status TEXT,
    alert_t REAL, opened_t REAL, entry_price REAL, tokens REAL, cost_sol REAL, entry_mc_usd REAL, quoted INTEGER,
    peak_price REAL, last_price REAL, last_price_t REAL, closed_t REAL, exit_price REAL, got_sol REAL, reason TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS paper_positions_mint ON paper_positions(mint);
CREATE INDEX IF NOT EXISTS paper_positions_t ON paper_positions(opened_t);
CREATE TABLE IF NOT EXISTS paper_refills (t REAL, sol REAL);'''
COLS = ('id', 'mint', 'symbol', 'status', 'alert_t', 'opened_t', 'entry_price', 'tokens', 'cost_sol', 'entry_mc_usd', 'quoted',
        'peak_price', 'last_price', 'last_price_t', 'closed_t', 'exit_price', 'got_sol', 'reason')


def since_t(v) -> float:
    from .scanner import since_t as f
    return f(v)


def _usd(v):
    v = v or 0
    return f'${v / 1e6:.2f}M' if v >= 1e6 else f'${v / 1e3:.1f}k' if v >= 1e3 else f'${v:.0f}'


def _dur(s):
    return f'{s:.0f} s' if s < 60 else f'{s / 60:.0f} min' if s < 3600 else f'{s / 3600:.1f} h'


class PaperWallet:
    def __init__(self, cfg, store, db, market):
        self.cfg, self.store, self.db, self.market = cfg, store, db, market
        with db.lock:
            db.db.executescript(SCHEMA)
        self.size = cfg.paper_size_sol; self.start = cfg.paper_start_sol; self.stop = cfg.paper_stop_pct / 100
        self.fee = cfg.scan_fee_pct / 100; self.tx = cfg.scan_tx_cost_sol; self.latency = cfg.paper_latency_s
        self.since = since_t(cfg.paper_since)
        self.max_late = getattr(cfg, 'paper_max_late_s', 60.0)
        self.running = False
        self._last_market = 0.0
        self.notifier = None            # set by the engine: each buy and sale goes to the owner's Telegram (PAPER_NOTIFY)
        self._outbox = []

    # ---------- storage ----------
    def rows(self, where='1=1', args=()):
        q = f'SELECT {", ".join(COLS)} FROM paper_positions WHERE opened_t >= ? AND {where} ORDER BY opened_t'
        return [dict(zip(COLS, r)) for r in self.db._q(q, (self.since, *args))]

    def _update(self, pid, **kw):
        self.db._q(f'UPDATE paper_positions SET {", ".join(k + " = ?" for k in kw)} WHERE id = ?', (*kw.values(), pid))

    def cash(self):
        r = self.db._q("SELECT COALESCE(SUM(cost_sol), 0), COALESCE(SUM(got_sol), 0) FROM paper_positions WHERE opened_t >= ? "
                       "AND status != 'skipped'", (self.since,))[0]
        return self.start - r[0] + r[1] + self.refilled()

    def paused(self) -> bool:
        """The owner paused the buys from the Paper page (while away). Stop losses keep working."""
        return self.db.get('paper_paused') == '1'

    def set_paused(self, on: bool, now=None):
        self.db.put('paper_paused', '1' if on else '0'); self.db.put('paper_paused_t', now or time.time())

    def refilled(self):
        return self.db._q('SELECT COALESCE(SUM(sol), 0) FROM paper_refills WHERE t >= ?', (self.since,))[0][0]

    def _refill(self, now):
        """PAPER_REFILL: cash never stays under the starting amount; the top-ups are counted, and the P&L takes them out."""
        if not getattr(self.cfg, 'paper_refill', True):
            return
        c = self.cash()
        if c < self.start - 1e-9:
            self.db._q('INSERT INTO paper_refills VALUES (?, ?)', (now, round(self.start - c, 6)))

    # ---------- prices ----------
    def _curve(self, m, now=None):
        """(price in SOL, quoted) from the live feed, or (None, None) when it does not hold the coin, it left the curve, or its last
        trade is over a minute old (the feed misses some trades and migrations: Dec 30, $LUNA was stopped at a curve price ~25% above
        its PumpSwap price; DexScreener is used then)."""
        with self.store.lock:
            L = self.store.trades.get(m); mig = m in self.store.migrated
            last = L[-1] if L else None
        if not last or mig or not last.get('sol_curve', True) or not last.get('price'):
            return None, None
        if now is not None and now - last['t'] > 60:
            return None, None
        return last['price'], bool(last.get('q'))

    async def _sol_usd(self):
        try:
            return await self.market.sol_usd()
        except Exception:
            return None

    @staticmethod
    def _dex_price_sol(t, sol_usd):
        """DexScreener price in SOL: its SOL price when the pair is quoted in SOL, else the USD price over SOL/USD, else none."""
        if not t:
            return None
        if t.get('price_sol'):
            return t['price_sol']
        return t['price_usd'] / sol_usd if t.get('price_usd') and sol_usd else None

    def _proceeds(self, tokens, price, on_curve):
        gross = _sell(tokens, price) if on_curve else tokens * price
        return gross * (1 - self.fee) - self.tx

    # ---------- one step (every few seconds from the engine) ----------
    async def step(self, now=None):
        now = now or time.time()
        self._refill(now)
        if not self.paused():
            await self._open_new(now)
        await self._watch(now)
        self._refill(now)
        await self._flush()

    # ---------- the owner's notifications (Telegram, main bot, the owner's chat only: never clients or Discord) ----------
    def _chat(self):
        c = getattr(self.cfg, 'paper_notify_chat', '') or (getattr(self.cfg, 'telegram_chat_id', '') or '').split(',')[0]
        return c.strip()

    def _link(self, m, launchpad=None):
        f = getattr(self.cfg, 'pump_url', None)
        try:
            return f(m, launchpad) if callable(f) else f'https://pump.fun/coin/{m}'
        except Exception:
            return f'https://pump.fun/coin/{m}'

    def _note_buy(self, row, a):
        if not getattr(self.cfg, 'paper_notify', True):
            return
        r = self.db._q("SELECT tier FROM evals WHERE mint = ? AND status = 'rated' ORDER BY id DESC LIMIT 1", (row['mint'],))
        tier = (r[0][0] if r else None) or '?'
        stop_mc = (row.get('entry_mc_usd') or 0) * (1 - self.stop)
        self._outbox.append(
            f"🧪 <b>Paper BUY</b> ${html.escape(row.get('symbol') or '?')} · {self.size:g} SOL at {_usd(row.get('entry_mc_usd'))} MC\n"
            f"Narrative: {tier.replace('_', ' ')} · stop at {_usd(stop_mc)} MC\n"
            f"<code>{row['mint'][:4]}…{row['mint'][-4:]}</code> · <a href=\"{html.escape(self._link(row['mint'], a.get('launchpad')))}\">chart</a>")

    def _note_sell(self, r, p, got, now, reason):
        if not getattr(self.cfg, 'paper_notify', True):
            return
        why = {'stop_loss': f'stop loss −{self.stop * 100:g}%', 'locked_profit': '🔒 locked profit', 'lock_gapped': 'fell through the lock',
               'manual': 'you sold', 'manual_last_price': 'you sold (last price seen)'}.get(reason, reason)
        pnl = got - (r['cost_sol'] or 0); x = p / r['entry_price'] if r.get('entry_price') else 0
        out_mc = (r.get('entry_mc_usd') or 0) * x
        held = max(0, now - (r.get('opened_t') or now))
        self._outbox.append(
            f"🧪 {'🟢' if pnl > 0 else '🔴'} <b>Paper SELL</b> ${html.escape(r.get('symbol') or '?')} · {why}\n"
            f"{_usd(r.get('entry_mc_usd'))} → {_usd(out_mc)} MC ({x:.2f}x) · P&L <b>{pnl:+.3f} SOL</b> · held {_dur(held)}\n"
            f"<code>{r['mint'][:4]}…{r['mint'][-4:]}</code> · <a href=\"{html.escape(self._link(r['mint']))}\">chart</a>")

    async def _flush(self):
        msgs, self._outbox = self._outbox, []
        chat = self._chat()
        if not msgs or not chat or not self.notifier:
            return
        for t in msgs[:20]:                      # a burst (after a restart) is capped; the page has them all
            try:
                await self.notifier.telegram(chat, t)
            except Exception:
                log.warning('paper notification failed')

    WAIT_RATING_S = 1800        # an alerted coin not yet rated by the app is watched this long for its rating

    async def _open_new(self, now):
        have = {r[0] for r in self.db._q('SELECT mint FROM paper_positions WHERE opened_t >= ?', (self.since,))}
        look = self.WAIT_RATING_S + 300 if getattr(self.cfg, 'paper_only_rated', True) else self.max_late
        alerts = [a for a in self.db.mc_alerts_since(max(self.since, now - look)) if a['mint'] not in have and a['t'] >= self.since]
        if not alerts:
            return
        cash = self.cash()
        for a in alerts:
            m = a['mint']
            row = {'mint': m, 'symbol': a.get('symbol'), 'alert_t': a['t'], 'quoted': 0}
            why, entry_t = self._gate(a, now)
            if why == 'wait':
                continue
            row['opened_t'] = (entry_t or a['t']) + self.latency
            if why:
                row.update(status='skipped', reason=why, tokens=0, cost_sol=0)
            else:
                # bought at the moment both are true: the Buying now alert is out and the app rated the coin (whichever came last),
                # and only while that moment is fresh: after a restart, or a rating that came too late, nothing is bought at an old price
                if now < entry_t + self.latency:
                    continue
                if now - entry_t > self.max_late:
                    row.update(status='skipped', reason='too late', tokens=0, cost_sol=0)
                else:
                    with self.store.lock:
                        L = list(self.store.trades.get(m) or [])
                    p = _price_at([x for x in L if x.get('price')], entry_t + self.latency) or (a.get('mc_sol') or 0) / SUPPLY
                    quoted = any(x.get('q') for x in L[-5:]); row['quoted'] = int(quoted)
                    if not p or cash < self.size + self.tx:
                        row.update(status='skipped', reason='no price' if not p else 'not enough cash', tokens=0, cost_sol=0)
                    else:
                        tokens = (self.size * (1 - self.fee)) / p if quoted else _buy(self.size * (1 - self.fee), p)
                        cost = self.size + self.tx; cash -= cost
                        if getattr(self.cfg, 'paper_refill', True) and cash < self.start:
                            self.db._q('INSERT INTO paper_refills VALUES (?, ?)', (now, round(self.start - cash, 6))); cash = self.start
                        row.update(status='open', entry_price=p, tokens=tokens, cost_sol=cost, peak_price=p, last_price=p, last_price_t=now,
                                   entry_mc_usd=round(p * SUPPLY * (a.get('sol_usd') or 0)) or a.get('mc_usd'))
                        log.info('paper buy %s $%s %.2f SOL at $%s MC', m, a.get('symbol'), self.size, row['entry_mc_usd'])
                        self._note_buy(row, a)
            cols = list(row)
            self.db._q(f'INSERT OR IGNORE INTO paper_positions ({", ".join(cols)}) VALUES ({", ".join("?" * len(cols))})',
                       tuple(row.values()))

    def _gate(self, a, now):
        """(reason to skip, None) | ('wait', None) | (None, moment to buy). The owner buys only what passed every filter of the app:
        a healthy Buying now alert (not 'risky': high top 10 or bundle) on a coin the app rated (safety passed, an X link, not a
        copy), whatever its narrative tier. 'Blocked', 'no X link', 'copy' or 'not checked' coins are never bought."""
        if getattr(self.cfg, 'paper_only_healthy', True) and a.get('risk') == 'risky':
            return 'risky alert', None
        r = self.db._q("SELECT status, evaluated_t, tier FROM evals WHERE mint = ? ORDER BY id DESC LIMIT 1", (a['mint'],))
        status, t_eval, tier = r[0] if r else (None, None, None)
        if status == 'blocked':
            return 'blocked by the app', None
        if not getattr(self.cfg, 'paper_only_rated', True):
            return None, a['t']
        if status == 'rated':
            if tier == 'very_bad' and getattr(self.cfg, 'paper_skip_very_bad', False):
                return 'very bad narrative', None
            return None, max(a['t'], t_eval or a['t'])
        if status:                                       # checked, but not rated: no X link, a copy, Claude could not read it...
            return {'no_x_link': 'no X link', 'copy_skipped': 'copy of another token', 'judge_failed': 'not rated'}.get(status, status), None
        if now - a['t'] > self.WAIT_RATING_S:
            return 'not checked by the app', None
        return 'wait', None

    async def _watch(self, now):
        opens = self.rows("status = 'open'")
        if not opens:
            return
        off = []
        for r in opens:
            p, _q = self._curve(r['mint'], now)
            if p is None:
                off.append(r); continue
            self._check_trades(r, p, now)
        if off and self.market and now - self._last_market >= 60:
            self._last_market = now
            try:
                mk = await self.market.tokens_many([r['mint'] for r in off])
            except Exception:
                mk = {}
            sol = await self._sol_usd()
            for r in off:
                p = self._dex_price_sol(mk.get(r['mint']), sol)
                if p:
                    self._check(r, p, False, now)

    def lock_x(self, peak_x):
        """Profit locked by the best level reached (PAPER_LOCK_PROFIT): 2x locks 1.5x, 4x locks 2x, 8x locks 4x, 16x locks 8x...
        half of every doubling, so a 17x that falls back is sold at 8x, not wherever the owner happens to look."""
        if not getattr(self.cfg, 'paper_lock_profit', True) or peak_x < 2:
            return None
        if peak_x < 4:
            return 1.5
        lvl = 4.0
        while lvl * 2 <= peak_x:
            lvl *= 2
        return lvl / 2

    def _check_trades(self, r, p, now):
        """Every curve trade since the last check, in order, like a trading app's automatic stop: the sale happens at the FIRST
        trade at or under the stop (or the locked level), not at whatever price there is when the loop comes back 10 s later
        (Jan 2 audit: in 427 of 515 stop sales the price had crossed the stop several trades before the check)."""
        since = max(r.get('last_price_t') or 0, r.get('opened_t') or 0)
        with self.store.lock:
            L = [x for x in (self.store.trades.get(r['mint']) or []) if x['t'] > since and x.get('price')]
        peak = r['peak_price'] or r['entry_price']
        for x in L:
            q = x['price']; peak = max(peak, q)
            lock = self.lock_x(peak / r['entry_price'])
            if q <= r['entry_price'] * (1 - self.stop):
                self._close({**r, 'peak_price': peak}, q, True, x['t'], 'lock_gapped' if lock else 'stop_loss'); return
            if lock and q <= r['entry_price'] * lock:
                self._close({**r, 'peak_price': peak}, q, True, x['t'], 'locked_profit'); return
        self._check({**r, 'peak_price': peak}, p, True, now)

    def _check(self, r, p, on_curve, now):
        peak = max(r['peak_price'] or p, p)
        lock = self.lock_x(peak / r['entry_price'])
        if p <= r['entry_price'] * (1 - self.stop):
            # with a lock set, the price fell through it in one move (a dump between two readings): sold at the price there is
            self._close(r, p, on_curve, now, 'lock_gapped' if lock else 'stop_loss')
        elif lock and p <= r['entry_price'] * lock:
            self._close(r, p, on_curve, now, 'locked_profit')
        else:
            self._update(r['id'], last_price=p, last_price_t=now, peak_price=peak)

    def _close(self, r, p, on_curve, now, reason):
        got = self._proceeds(r['tokens'], p, on_curve and not r['quoted'])
        self._update(r['id'], status='closed', closed_t=now, exit_price=p, got_sol=round(got, 6), reason=reason,
                     last_price=p, last_price_t=now, peak_price=max(r['peak_price'] or p, p))
        log.info('paper sell %s $%s (%s): %+.3f SOL', r['mint'], r['symbol'], reason, got - r['cost_sol'])
        self._note_sell(r, p, got, now, reason)
        return got

    async def sell(self, pid, now=None):
        """The owner's sale from the Paper page, at the price right now."""
        now = now or time.time()
        found = self.rows("id = ? AND status = 'open'", (pid,))
        if not found:
            return None
        r = found[0]; stale = False
        p, _q = self._curve(r['mint'], now); on_curve = p is not None
        if p is None and self.market:
            try:
                p = self._dex_price_sol((await self.market.tokens_many([r['mint']])).get(r['mint']), await self._sol_usd())
            except Exception:
                p = None
        if not p:
            # a quiet coin (no trade for minutes) or one DexScreener does not list: the owner must still be able to sell. A curve
            # with no new trades still has its last price; else the last price the wallet saw, however old (a dead coin is
            # closed at it, and the page says so)
            p, _q = self._curve(r['mint'])
            on_curve = p is not None
            if not p and r.get('last_price'):
                p = r['last_price']; stale = True
        if not p:
            return {'error': 'no price ever seen for this coin'}
        got = self._close(r, p, on_curve, now, 'manual_last_price' if stale else 'manual')
        await self._flush()
        return {'got_sol': round(got, 4), 'pnl_sol': round(got - r['cost_sol'], 4)}

    # ---------- the page ----------
    def page(self, sol_usd=None, limit=200):
        rows = self.rows()
        opens = [r for r in rows if r['status'] == 'open']; closed = [r for r in rows if r['status'] == 'closed']
        skipped = [r for r in rows if r['status'] == 'skipped']
        skip_why = {}
        for r in skipped:
            skip_why[r['reason']] = skip_why.get(r['reason'], 0) + 1
        cash = self.cash()
        value = 0.0
        out_open = []
        for r in opens:
            p = r['last_price'] or r['entry_price']
            v = max(0.0, r['tokens'] * p * (1 - self.fee) - self.tx); value += v
            out_open.append({**{k: r[k] for k in ('id', 'mint', 'symbol', 'opened_t', 'entry_mc_usd', 'cost_sol')},
                             'x': round(p / r['entry_price'], 3), 'peak_x': round((r['peak_price'] or p) / r['entry_price'], 3),
                             'value_sol': round(v, 4), 'pnl_sol': round(v - r['cost_sol'], 4),
                             'mc_usd': round(p * SUPPLY * sol_usd) if sol_usd else None,
                             'lock_x': self.lock_x((r['peak_price'] or p) / r['entry_price']),
                             'stop_mc_usd': round(r['entry_price'] * (self.lock_x((r['peak_price'] or p) / r['entry_price']) or (1 - self.stop))
                                                  * SUPPLY * sol_usd) if sol_usd else None,
                             'price_age_s': round(time.time() - r['last_price_t']) if r['last_price_t'] else None})
        out_open.sort(key=lambda x: x['opened_t'], reverse=True)
        bal, curve = self.start, []
        for r in sorted(closed, key=lambda r: r['closed_t']):
            bal += r['got_sol'] - r['cost_sol']; curve.append([round(r['closed_t']), round(bal, 4)])
        pnl_closed = [r['got_sol'] - r['cost_sol'] for r in closed]
        equity = cash + value
        refills = self.refilled(); n_refills = self.db._q('SELECT COUNT(*) FROM paper_refills WHERE t >= ?', (self.since,))[0][0]
        pnl = equity - self.start - refills
        return {'paused': self.paused(), 'paused_t': float(self.db.get('paper_paused_t') or 0) or None, 'start_sol': self.start, 'size_sol': self.size, 'stop_pct': self.stop * 100, 'fee_pct': self.fee * 100, 'tx_sol': self.tx,
                'since': self.since or None, 'sol_usd': sol_usd, 'cash_sol': round(cash, 4), 'open_value_sol': round(value, 4),
                'equity_sol': round(equity, 4), 'pnl_sol': round(pnl, 4), 'refills_n': n_refills, 'refilled_sol': round(refills, 4),
                'pnl_usd': round(pnl * sol_usd, 2) if sol_usd else None,
                'open_n': len(opens), 'closed_n': len(closed), 'skipped_n': len(skipped), 'skipped_by': skip_why,
                'wins': sum(1 for v in pnl_closed if v > 0), 'stops': sum(1 for r in closed if r['reason'] == 'stop_loss'),
                'locked': sum(1 for r in closed if r['reason'] == 'locked_profit'),
                'realized_sol': round(sum(pnl_closed), 4), 'curve': curve, 'open': out_open,
                'closed': [{**{k: r[k] for k in ('id', 'mint', 'symbol', 'opened_t', 'closed_t', 'entry_mc_usd', 'reason', 'cost_sol')},
                            'pnl_sol': round(r['got_sol'] - r['cost_sol'], 4), 'ret_pct': round(100 * (r['got_sol'] / r['cost_sol'] - 1), 1),
                            'x': round(r['exit_price'] / r['entry_price'], 3), 'peak_x': round((r['peak_price'] or 0) / r['entry_price'], 3)}
                           for r in sorted(closed, key=lambda r: r['closed_t'], reverse=True)[:limit]]}
