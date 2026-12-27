"""Discord channel: every call the bot makes (narrative alerts and 'Still climbing' alerts) is posted through a channel webhook,
and one hour later the same post is updated with what happened and a short result message is added, winners and losers alike,
so the channel is an honest track record. Needs only DISCORD_WEBHOOK_URL (no bot account). Never logs the URL (it is a secret)."""
import json, logging, time
import httpx
from .safety import safety_line, dev_dumped, DEV_DUMP_LINE, same_name_line, warning_lines
from .tiers import INFO, at_least

log = logging.getLogger('discord')
RESULT_AFTER_S = 3600
GREEN, RED, GREY, AMBER = 0x22c55e, 0xef4444, 0x64748b, 0xf59e0b


def _hex(c):
    try: return int(str(c).lstrip('#'), 16)
    except ValueError: return GREY


def usd(n):
    if n is None: return '?'
    n = float(n)
    for div, suf in ((1e6, 'M'), (1e3, 'k')):
        if n >= div: return f'${n / div:.1f}{suf}'
    return f'${n:.0f}'


class Discord:
    def __init__(self, cfg, db, client: httpx.AsyncClient):
        self.cfg, self.db, self.c = cfg, db, client
        self.url = (cfg.discord_webhook_url or '').split('?')[0].rstrip('/')
        # optional free channel: only the 1-hour results (winners and losers), never the live call
        self.free_url = (cfg.discord_free_webhook_url or '').split('?')[0].rstrip('/')
        # optional leaderboard channel: weekly and monthly top 10 by the best price within DISCORD_TRACK_DAYS of each call
        self.board_url = (cfg.discord_leaderboard_webhook_url or '').split('?')[0].rstrip('/')
        self._track_t = 0.0

    @property
    def enabled(self):
        return bool(self.url)

    # ---------- webhook calls ----------
    async def _send(self, method, path, body, url=None):
        try:
            r = await self.c.request(method, (url or self.url) + path, json={**body, 'allowed_mentions': {'parse': []}}, timeout=10.0)
            if r.status_code == 429:
                log.warning('discord rate limited'); return None
            if r.status_code >= 300:
                log.warning('discord %s failed: HTTP %s', method, r.status_code); return None
            return r.json() if r.content else {}
        except (httpx.HTTPError, ValueError) as e:
            log.warning('discord error: %s', type(e).__name__); return None

    async def post(self, embed, content=None):
        res = await self._send('POST', '?wait=true', {'username': self.cfg.discord_username, 'embeds': [embed],
                                                     **({'content': content} if content else {})})
        return (res or {}).get('id')

    async def edit(self, msg_id, embed):
        return await self._send('PATCH', f'/messages/{msg_id}', {'embeds': [embed]}) is not None

    # ---------- what is posted ----------
    def _links(self, mint, launchpad):
        lp = 'Stonk' if launchpad == 'stonk' else 'pump'
        s = f"[See on {lp}]({self.cfg.pump_url(mint, launchpad)}) · [DexScreener](https://dexscreener.com/solana/{mint})"
        if self.cfg.pump_ref_code and launchpad != 'stonk':
            s += f"\n*New to pump? Code `{self.cfg.pump_ref_code}` before your first buy (my referral: I may get a reward).*"
        return s

    def call_embed(self, ev):
        d = ev['data']; n = d.get('narrative') or {}; x = d.get('x') or {}; m = (d.get('safety') or {}).get('metrics') or {}
        t = INFO[ev['tier']]; sol = ev.get('sol_usd') or d.get('sol_usd'); lp = ev.get('launchpad') or d.get('launchpad')
        mc = m.get('mc_sol') * sol if m.get('mc_sol') and sol else None
        fields = [{'name': 'MC at call', 'value': usd(mc), 'inline': True},
                  {'name': 'Buyers', 'value': str(m.get('unique_buyers', '?')), 'inline': True},
                  {'name': 'Top 10', 'value': f"{m.get('top10_pct', '?')}%", 'inline': True}]
        if x.get('kind') == 'tweet':
            fields.append({'name': 'X post', 'value': f"[@{(x.get('author') or {}).get('handle') or '?'}]({x.get('url')}) · "
                                                     f"{x.get('views') or 0:,} views · {x.get('likes') or 0:,} likes", 'inline': False})
        q = ev.get('quote') or d.get('quote')
        desc = (n.get('summary') or '') + (f"\n💱 Paired with {q.get('symbol') or 'a token'}, not SOL" if q else '') \
            + ('\n🏛 Launched on Stonk.fun' if lp == 'stonk' else '') \
            + ''.join(f'\n**{l}**' for l in warning_lines((d.get('safety') or {}).get('warnings')))
        fields.append({'name': 'Links', 'value': self._links(ev['mint'], lp), 'inline': False})
        fields.append({'name': 'Result after 1 hour', 'value': '⏳ pending', 'inline': False})
        return {'title': f"{t['emoji']} {t['label']} · ${ev.get('symbol') or ''} ({ev['score']:.0f}/100)",
                'description': desc[:1500], 'color': _hex(t['color']), 'fields': fields,
                'footer': {'text': f"{ev['mint']} · ✅ safety checks passed · facts, not advice"}, 'timestamp': _iso(ev['evaluated_t'])}

    def runner_embed(self, i):
        ch = i.get('change_pct') or {}; lp = i.get('launchpad')
        tier = INFO.get(i.get('tier') or '', {}).get('label')
        fields = [{'name': 'Since the $5k alert' if i.get('from_mc_alert') else 'Since scanned' if i.get('no_x_link') else 'Since rated', 'value': f"{i['x']}x ({usd(i.get('mc_at_rating_usd'))} → {usd(i.get('mc_usd'))})", 'inline': True},
                  {'name': '1h', 'value': f"{ch['h1']:+.0f}%" if ch.get('h1') is not None else '?', 'inline': True},
                  {'name': 'Liquidity', 'value': usd(i.get('liquidity_usd')), 'inline': True},
                  {'name': 'Links', 'value': self._links(i['mint'], lp), 'inline': False},
                  {'name': 'Result after 1 hour', 'value': '⏳ pending', 'inline': False}]
        return {'title': f"📈 Still climbing · ${i.get('symbol') or ''} — {i.get('name') or ''}"[:250],
                'description': (f'Rated {tier.lower()}, ' if tier else 'Alerted as buying now at $5k, ' if i.get('from_mc_alert') else 'Not rated (no X link in the token), ' if i.get('no_x_link') else '') + f"already up {i['x']}x: late entries can fall fast." + (f'\n**{DEV_DUMP_LINE}**' if dev_dumped(i) else '') + (f'\n**{same_name_line(i)}**' if i.get('same_name') else '') + ''.join(f'\n**{l}**' for l in warning_lines(i.get('safety_warnings'))),
                'color': GREEN, 'fields': fields, 'footer': {'text': f"{i['mint']} · {safety_line(i)} · facts, not advice"},
                'timestamp': _iso(time.time())}

    def mc_alert_embed(self, i):
        lp = i.get('launchpad'); q = i.get('quote') or {}
        risky = i.get('risk') == 'risky'
        holders = (f"⚠️ **Risky holders**: top 10 {i.get('top10_pct')}% · bundle {i.get('bundle_pct')}% (over 35%)" if risky else
                   f"✅ **Healthy holders**: top 10 {i.get('top10_pct')}% · bundle {i.get('bundle_pct')}%")
        tier = INFO.get(i.get('tier') or '', {})
        desc = holders + (f"\n💱 Paired with {q.get('symbol') or 'a token'}, not SOL" if q.get('mint') else '') \
            + (f"\n{tier['emoji']} Already rated: {tier['label'].lower()}" if tier else '') \
            + ''.join(f'\n**{l}**' for l in i.get('warning_lines') or []) \
            + '\nPeople are buying: it can keep going or dump. Your call.'
        fields = [{'name': 'MC at alert', 'value': usd(i.get('mc_usd')), 'inline': True},
                  {'name': 'Age', 'value': f"{int((i.get('age_s') or 0) // 60)} min", 'inline': True},
                  {'name': 'Buyers', 'value': str(i.get('buyers') or '?'), 'inline': True},
                  {'name': 'Net buying (5 min)', 'value': f"{i['net_buy_sol_5m']:+.1f} SOL" if i.get('net_buy_sol_5m') is not None else '?', 'inline': True},
                  {'name': 'Links', 'value': self._links(i['mint'], lp), 'inline': False},
                  {'name': 'Result after 1 hour', 'value': '⏳ pending', 'inline': False}]
        return {'title': f"🟢 Buying now · ${i.get('symbol') or ''} crossed {usd(self.cfg.mc_alert_usd)}"[:250], 'description': desc[:1500],
                'color': AMBER if risky else GREEN, 'fields': fields,
                'footer': {'text': f"{i['mint']} · ✅ safety checks passed · facts, not advice"}, 'timestamp': _iso(i.get('t') or time.time())}

    async def mc_alert(self, i):
        """A 'Buying now' alert: one post per coin. Its 1-hour result edits the post (no extra message: there are many a day)."""
        if not self.enabled or not self.db.discord_new(f"mc:{i['mint']}"):
            return None
        embed = self.mc_alert_embed(i); msg = await self.post(embed)
        self.db.discord_add(f"mc:{i['mint']}", 'mc', msg, i.get('t') or time.time(), i['mint'], i.get('mc_usd'), embed, f"${i.get('symbol') or ''}")
        return msg

    async def call(self, ev):
        """A narrative alert. The market cap at the call is the one the 1-hour result is measured from (the bot's own rating)."""
        if not self.enabled or self.db.discord_has('call', ev['mint']):      # one call per token: re-ratings are not reposted
            return None
        if self.db.discord_has('mc', ev['mint']):      # already posted live as 'Buying now': one post per coin
            return None
        embed = self.call_embed(ev); msg = await self.post(embed)
        m = (ev['data'].get('safety') or {}).get('metrics') or {}; sol = ev.get('sol_usd') or ev['data'].get('sol_usd')
        base = m['mc_sol'] * sol if m.get('mc_sol') and sol else None        # market cap at the call, in dollars
        self.db.discord_add(f"eval:{ev['id']}", 'call', msg, ev['evaluated_t'], ev['mint'], base, embed, f"${ev.get('symbol') or ''}")
        return msg

    async def runner(self, i):
        if not self.enabled or not self.db.discord_new(f"runner:{i['mint']}"):
            return None
        embed = self.runner_embed(i); msg = await self.post(embed)
        self.db.discord_add(f"runner:{i['mint']}", 'runner', msg, time.time(), i['mint'], i.get('mc_usd'), embed, f"${i.get('symbol') or ''}")
        return msg

    # ---------- one hour later ----------
    async def results(self, now, market=None):
        """Every minute: keep the best market cap of 'Still climbing' calls; after an hour, write the result on the post and
        add a short result message. Narrative calls use the bot's own outcome (peak / last market cap in the hour after rating)."""
        if not self.enabled:
            return
        await self.daily(now)
        if market and now - self._track_t >= 300:
            self._track_t = now; await self.track(now, market)
        await self.leaderboards(now, market)
        open_ = self.db.discord_open()
        runners = [p for p in open_ if p['kind'] in ('runner', 'mc') and p['mc_usd']]
        markets = {}
        if runners and market:
            try: markets = await market.tokens_many([p['mint'] for p in runners])
            except Exception: markets = {}
        for p in open_:
            res = None; tier = None
            if p['kind'] in ('runner', 'mc'):
                mc = (markets.get(p['mint']) or {}).get('mc_usd')
                if mc:
                    p['peak_usd'] = max(p['peak_usd'] or 0, mc); self.db.discord_peak(p['key'], p['peak_usd'], mc)
                if now - p['t'] >= RESULT_AFTER_S:
                    last = mc or p['last_usd']
                    if last:
                        res = {'now_x': round(last / p['mc_usd'], 2), 'peak_x': round((p['peak_usd'] or last) / p['mc_usd'], 2),
                               'from': p['mc_usd'], 'now': last}
                    elif now - p['t'] > RESULT_AFTER_S + 3600:
                        res = {'unknown': True}
            elif p['kind'] == 'call':
                ev = self.db.eval_by_id(int(p['key'].split(':')[1]))
                o = (ev or {}).get('outcome') or {}
                sol = ((ev or {}).get('data') or {}).get('sol_usd')
                tier = (ev or {}).get('tier')
                if o.get('final'):
                    res = {'now_x': o['now_x'], 'peak_x': o['peak_x'],
                           'from': o['mc_at_rating_sol'] * sol if sol else None, 'now': o['mc_now_sol'] * sol if sol else None}
                elif now - p['t'] > RESULT_AFTER_S + 3 * 3600:
                    res = {'unknown': True}
            if res is not None:
                await self._publish(p, res, tier)

    def recap(self, since, until):
        """Every call made in [since, until) with its 1-hour result: the honest tally next to the highlights."""
        rows = self.db.discord_calls(since, until)
        done = [r for r in rows if r['result'] and not r['result'].get('unknown')]
        if not rows:
            return None
        up = [r for r in done if r['result']['now_x'] >= 1]; big = [r for r in done if r['result']['peak_x'] >= self.cfg.discord_free_min_x]
        best = max(done, key=lambda r: r['result']['peak_x'], default=None)
        n_call = sum(r['kind'] == 'call' for r in rows); n_mc = sum(r['kind'] == 'mc' for r in rows); n_run = len(rows) - n_call - n_mc
        lines = [f"Calls: **{len(rows)}** ({n_mc} buying now · {n_call} narrative · {n_run} still climbing)",
                 f"🟢 Up after 1 hour: **{len(up)}** · 🔴 Down: **{len(done) - len(up)}**"
                 + (f" · ⚪ no data or pending: {len(rows) - len(done)}" if len(rows) > len(done) else ''),
                 f"🏆 Reached {self.cfg.discord_free_min_x:g}x or more: **{len(big)}**"
                 + (f" · best {best['label']} **{best['result']['peak_x']}x**" if best else '')]
        if done:
            med = sorted(r['result']['now_x'] for r in done)[len(done) // 2]
            lines.append(f"Median after 1 hour: **{med}x**")
        lines.append('Every call counted, winners and losers.')
        return {'title': '📊 Daily recap · 24 hours of calls', 'description': '\n'.join(lines), 'color': GREY, 'timestamp': _iso(until)}

    async def daily(self, now):
        """Once a day at DISCORD_RECAP_HOUR_UTC: the recap of the last 24 hours, in the paid channel and the free one."""
        if now % 86400 < self.cfg.discord_recap_hour_utc * 3600:
            return
        day = time.strftime('%Y-%m-%d', time.gmtime(now))
        if self.db.get('discord_recap_day') == day:
            return
        self.db.put('discord_recap_day', day)
        until = now - now % 86400 + self.cfg.discord_recap_hour_utc * 3600 - 3600     # calls of the last hour still wait for their result
        embed = self.recap(until - 86400, until)
        if not embed:
            log.info('discord daily recap %s: no calls in the window, nothing posted', day); return
        paid = await self._send('POST', '', {'username': self.cfg.discord_username, 'embeds': [embed]}) is not None
        free = None
        if self.free_url:
            fe = {**embed, 'description': embed['description'] + (f"\n{self.cfg.discord_free_note}" if self.cfg.discord_free_note else '')}
            free = await self._send('POST', '', {'username': self.cfg.discord_username, 'embeds': [fe]}, url=self.free_url) is not None
        log.info('discord daily recap %s: paid %s, free %s', day, 'ok' if paid else 'FAILED', 'n/a' if free is None else 'ok' if free else 'FAILED')

    # ---------- best price within DISCORD_TRACK_DAYS, and the leaderboard ----------
    async def track(self, now, market):
        """Every 5 minutes: market cap of every call of the last DISCORD_TRACK_DAYS (DexScreener, 30 tokens per request), keeping
        the best seen. Snapshots, so a spike between two of them is missed: the best is a floor, never inflated."""
        rows = [r for r in self.db.discord_board(now - self.cfg.discord_track_days * 86400, now + 1)]
        if not rows:
            return
        try:
            mk = await market.tokens_many(sorted({r['mint'] for r in rows}))
        except Exception:
            return
        for r in rows:
            base = r['mc_usd']
            res = r['result'] or {}
            if not base and res.get('from'):
                base = res['from']; self.db.discord_set_base(r['key'], base)
            if not base:
                continue
            best = max(r['long_peak_usd'] or 0, (res.get('peak_x') or 0) * base)       # the 1-hour peak counts too
            mc = (mk.get(r['mint']) or {}).get('mc_usd')
            t = r['long_peak_t'] or r['t']
            if mc and mc > best:
                best, t = mc, now
            if best and best != r['long_peak_usd']:
                self.db.discord_long_peak(r['key'], best, t)

    async def _now_mc(self, since, until, market):
        """mint -> market cap right now, for the calls of a leaderboard (empty when the market cannot be read)."""
        if market is None:
            return {}
        try:
            mk = await market.tokens_many(sorted({r['mint'] for r in self.db.discord_board(since, until)}))
        except Exception:
            return {}
        return {m: t['mc_usd'] for m, t in mk.items() if t.get('mc_usd')}

    def board(self, since, until, title, now_mc=None):
        """Top 10 calls of [since, until) by their best price after the call, plus the honest tally of all of them. now_mc
        (mint -> market cap now) adds where each one is today: a best of 16x can be worth nothing a few hours later."""
        now_mc = now_mc or {}
        rows = self.db.discord_board(since, until)
        if not rows:
            return None
        def best_x(r):
            res = r['result'] or {}
            if r['mc_usd'] and r['long_peak_usd']:
                return max(r['long_peak_usd'] / r['mc_usd'], res.get('peak_x') or 0)
            return res.get('peak_x') or 0
        for r in rows:
            r['x'] = round(best_x(r), 2)
        ranked = sorted([r for r in rows if r['x'] > 0], key=lambda r: r['x'], reverse=True)[:10]
        medal = {0: '🥇', 1: '🥈', 2: '🥉'}
        lines = []
        for k, r in enumerate(ranked):
            what = {'runner': 'still climbing', 'mc': 'buying now'}.get(r['kind'], 'narrative')
            when = time.strftime('%b %d', time.gmtime(r['t']))
            nx = now_mc.get(r['mint']) / r['mc_usd'] if now_mc.get(r['mint']) and r['mc_usd'] else None
            now_s = '' if nx is None else f" · now {nx:.2f}x" + (' 🔻' if nx < 0.1 else '')
            lines.append(f"{medal.get(k, f'{k + 1}.')} [{r['label']}](https://dexscreener.com/solana/{r['mint']}) **{r['x']}x** best{now_s} · "
                         f"{what} call at {usd(r['mc_usd'])} · {when}")
        done = [r for r in rows if r['result'] and not r['result'].get('unknown')]
        up = sum(1 for r in done if r['result']['now_x'] >= 1)
        big = sum(1 for r in rows if r['x'] >= self.cfg.discord_free_min_x)
        med = sorted(r['x'] for r in rows)[len(rows) // 2]
        days = self.cfg.discord_track_days
        lines += ['', f"Calls: **{len(rows)}** · reached {self.cfg.discord_free_min_x:g}x or more: **{big}** · median best: **{med}x**",
                  f"🟢 Up after 1 hour: **{up}** · 🔴 Down: **{len(done) - up}**",
                  f"*Best price within {days:g} days of each call (DexScreener snapshots every 5 min; the latest calls are still being "
                  f"measured)" + ("; 'now' is the price when this was posted" if now_mc else '') + ". Every call counted. Facts, not advice.*"]
        return {'title': title, 'description': '\n'.join(lines)[:4000], 'color': 0xf59e0b, 'timestamp': _iso(until)}

    async def leaderboards(self, now, market=None):
        """Weekly top 10 on Mondays and monthly top 10 on the 1st, at DISCORD_RECAP_HOUR_UTC, in the leaderboard channel."""
        if not self.board_url or now % 86400 < self.cfg.discord_recap_hour_utc * 3600:
            return
        g = time.gmtime(now); midnight = now - now % 86400
        if g.tm_wday == 0:
            week = time.strftime('%G-W%V', g)
            if self.db.get('discord_lb_week') != week:
                self.db.put('discord_lb_week', week)
                since = midnight - 7 * 86400
                e = self.board(since, midnight, f"🏆 Weekly leaderboard · {time.strftime('%b %d', time.gmtime(since))} – "
                                                f"{time.strftime('%b %d', time.gmtime(midnight - 1))}", await self._now_mc(since, midnight, market))
                await self._board_post(e, 'weekly ' + week)
        if g.tm_mday == 1:
            month = time.strftime('%Y-%m', g)
            if self.db.get('discord_lb_month') != month:
                self.db.put('discord_lb_month', month)
                prev = time.gmtime(midnight - 86400)
                since = midnight - prev.tm_mday * 86400
                e = self.board(since, midnight, f"🏆 Monthly leaderboard · {time.strftime('%B %Y', prev)}", await self._now_mc(since, midnight, market))
                await self._board_post(e, 'monthly ' + month)

    async def _board_post(self, e, label):
        if not e:
            log.info('discord %s leaderboard: no calls in the period, nothing posted', label); return
        ok = await self._send('POST', '', {'username': self.cfg.discord_username, 'embeds': [e]}, url=self.board_url) is not None
        log.info('discord %s leaderboard: %s', label, 'ok' if ok else 'FAILED')

    async def _publish(self, p, res, tier=None):
        """Writes the 1-hour result on the call's post. A separate result message is added for Still climbing calls and for
        narrative calls of DISCORD_RESULT_MSG_MIN_TIER or better; lower tiers only get their post edited (dozens a day would
        bury the live calls)."""
        if res.get('unknown'):
            line, color = 'No market data after 1 hour.', GREY
        else:
            line = f"Peak **{res['peak_x']}x** · after 1 hour **{res['now_x']}x**" + \
                   (f" ({usd(res['from'])} → {usd(res['now'])})" if res.get('from') and res.get('now') else '')
            color = GREEN if res['now_x'] >= 1 else RED
        emoji = '⚪' if res.get('unknown') else ('🟢' if res['now_x'] >= 1 else '🔴')
        embed = p['embed']
        if embed and p['msg_id']:
            for f in embed.get('fields', []):
                if f['name'] == 'Result after 1 hour': f['value'] = f'{emoji} {line}'
            embed['color'] = color
            await self.edit(p['msg_id'], embed)
        what = {'runner': 'Still climbing call', 'mc': 'Buying now call'}.get(p['kind'], 'Narrative call')
        loud = p['kind'] == 'runner' or (p['kind'] == 'call' and (not tier or at_least(tier, getattr(self.cfg, 'discord_result_msg_min_tier', 'very_bad'))))
        if loud:
            await self._send('POST', '', {'username': self.cfg.discord_username, 'content': f"{emoji} 1h result · {what} {p['label']}: {line}"})
        free_x = getattr(self.cfg, 'discord_free_mc_min_x', 2) if p['kind'] == 'mc' else self.cfg.discord_free_min_x
        if self.free_url and not res.get('unknown') and res['peak_x'] >= free_x:     # highlights only
            called = time.strftime('%H:%M UTC', time.gmtime(p['t']))
            await self._send('POST', '', {'username': self.cfg.discord_username, 'embeds': [{
                'title': f"🏆 Highlight · {what} {p['label']} reached {res['peak_x']}x"[:250], 'color': color,
                'description': f"{line}\nCalled live at {called} in the paid channel." + (f"\n{self.cfg.discord_free_note}" if self.cfg.discord_free_note else ''),
                'footer': {'text': f"{p['mint']} · facts, not advice"}, 'timestamp': _iso(time.time())}]}, url=self.free_url)
        self.db.discord_done(p['key'], res)


def _iso(t):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t))
