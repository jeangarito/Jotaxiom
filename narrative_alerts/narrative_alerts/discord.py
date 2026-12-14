"""Discord channel: every call the bot makes (narrative alerts and 'Still climbing' alerts) is posted through a channel webhook,
and one hour later the same post is updated with what happened and a short result message is added, winners and losers alike,
so the channel is an honest track record. Needs only DISCORD_WEBHOOK_URL (no bot account). Never logs the URL (it is a secret)."""
import json, logging, time
import httpx
from .tiers import INFO

log = logging.getLogger('discord')
RESULT_AFTER_S = 3600
GREEN, RED, GREY = 0x22c55e, 0xef4444, 0x64748b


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
            + ('\n🏛 Launched on Stonk.fun' if lp == 'stonk' else '')
        fields.append({'name': 'Links', 'value': self._links(ev['mint'], lp), 'inline': False})
        fields.append({'name': 'Result after 1 hour', 'value': '⏳ pending', 'inline': False})
        return {'title': f"{t['emoji']} {t['label']} narrative · ${ev.get('symbol') or ''} ({ev['score']:.0f}/100)",
                'description': desc[:1500], 'color': _hex(t['color']), 'fields': fields,
                'footer': {'text': f"{ev['mint']} · ✅ safety checks passed · facts, not advice"}, 'timestamp': _iso(ev['evaluated_t'])}

    def runner_embed(self, i):
        ch = i.get('change_pct') or {}; lp = i.get('launchpad')
        tier = INFO.get(i.get('tier') or '', {}).get('label')
        fields = [{'name': 'Since rated', 'value': f"{i['x']}x ({usd(i.get('mc_at_rating_usd'))} → {usd(i.get('mc_usd'))})", 'inline': True},
                  {'name': '1h', 'value': f"{ch['h1']:+.0f}%" if ch.get('h1') is not None else '?', 'inline': True},
                  {'name': 'Liquidity', 'value': usd(i.get('liquidity_usd')), 'inline': True},
                  {'name': 'Links', 'value': self._links(i['mint'], lp), 'inline': False},
                  {'name': 'Result after 1 hour', 'value': '⏳ pending', 'inline': False}]
        return {'title': f"📈 Still climbing · ${i.get('symbol') or ''} — {i.get('name') or ''}"[:250],
                'description': (f'Rated {tier} narrative, ' if tier else '') + f"already up {i['x']}x: late entries can fall fast.",
                'color': GREEN, 'fields': fields, 'footer': {'text': f"{i['mint']} · ✅ safety checks passed when rated · facts, not advice"},
                'timestamp': _iso(time.time())}

    async def call(self, ev):
        """A narrative alert. The market cap at the call is the one the 1-hour result is measured from (the bot's own rating)."""
        if not self.enabled or self.db.discord_has('call', ev['mint']):      # one call per token: re-ratings are not reposted
            return None
        embed = self.call_embed(ev); msg = await self.post(embed)
        self.db.discord_add(f"eval:{ev['id']}", 'call', msg, ev['evaluated_t'], ev['mint'], None, embed, f"${ev.get('symbol') or ''}")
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
        open_ = self.db.discord_open()
        runners = [p for p in open_ if p['kind'] == 'runner' and p['mc_usd']]
        markets = {}
        if runners and market:
            try: markets = await market.tokens_many([p['mint'] for p in runners])
            except Exception: markets = {}
        for p in open_:
            res = None
            if p['kind'] == 'runner':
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
                if o.get('final'):
                    res = {'now_x': o['now_x'], 'peak_x': o['peak_x'],
                           'from': o['mc_at_rating_sol'] * sol if sol else None, 'now': o['mc_now_sol'] * sol if sol else None}
                elif now - p['t'] > RESULT_AFTER_S + 3 * 3600:
                    res = {'unknown': True}
            if res is not None:
                await self._publish(p, res)

    async def _publish(self, p, res):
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
        what = 'Still climbing call' if p['kind'] == 'runner' else 'Narrative call'
        await self._send('POST', '', {'username': self.cfg.discord_username, 'content': f"{emoji} 1h result · {what} {p['label']}: {line}"})
        if self.free_url:
            called = time.strftime('%H:%M UTC', time.gmtime(p['t']))
            await self._send('POST', '', {'username': self.cfg.discord_username, 'embeds': [{
                'title': f"{emoji} {what} {p['label']}"[:250], 'color': color,
                'description': f"{line}\nCalled live at {called} in the paid channel." + (f"\n{self.cfg.discord_free_note}" if self.cfg.discord_free_note else ''),
                'footer': {'text': f"{p['mint']} · facts, not advice"}, 'timestamp': _iso(time.time())}]}, url=self.free_url)
        self.db.discord_done(p['key'], res)


def _iso(t):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t))
