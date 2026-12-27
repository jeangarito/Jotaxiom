"""Alerts: Web Push to the installed web app (no Firebase, VAPID keys only) and Telegram."""
import asyncio, hmac, html, json, logging, time
from .clients import key_hash
import httpx
from .safety import safety_line, dev_dumped, DEV_DUMP_LINE, same_name_line, warning_lines
from .tiers import INFO, ORDER, at_least

log = logging.getLogger('notify')


def alert_text(ev: dict, pump_url: str | None = None, ref_code: str = '') -> str:
    stonk = (ev.get('launchpad') or ev['data'].get('launchpad')) == 'stonk'
    if stonk:
        ref_code = ''      # the pump referral does not apply
    """Telegram message (HTML)."""
    t = INFO[ev['tier']]; d = ev['data']; n = d.get('narrative') or {}; x = d.get('x') or {}; m = (d.get('safety') or {}).get('metrics') or {}
    e = html.escape
    lines = [f"{t['emoji']} <b>{e(t['label'].upper())}</b> · score {ev['score']:.0f}/100",
             f"<b>${e(ev.get('symbol') or '')}</b> — {e(ev.get('name') or '')}",
             e(n.get('summary') or '')]
    if n.get('categories'):
        lines.append('🏷 ' + ', '.join(e(c.replace('_', ' ')) for c in n['categories']))
    if x.get('kind') == 'tweet':
        lines.append(f"𝕏 @{e((x.get('author') or {}).get('handle') or '')}: {fmt(x.get('views'))} views · {fmt(x.get('likes'))} likes · "
                     f"{fmt(x.get('reposts'))} reposts · {fmt(x.get('replies'))} replies")
    q = ev.get('quote') or d.get('quote')
    if q:
        lines.append(f"💱 Paired with {e(q.get('symbol') or 'a token')}{' (' + e(q['name']) + ')' if q.get('name') and q['name'] != q.get('symbol') else ''}, not SOL")
    lines.append(f"MC {mc_text(m.get('mc_sol'), ev.get('sol_usd') or d.get('sol_usd'))} · top10 {m.get('top10_pct')}% · {m.get('unique_buyers')} buyers · age {int((m.get('age_s') or 0) // 60)} min")
    w = [x_['code'].replace('_', ' ') for x_ in (d.get('safety') or {}).get('warnings', [])]
    if w:
        lines.append('⚠️ ' + e(', '.join(w)))
    lines.extend(f'<b>{e(l)}</b>' for l in warning_lines((d.get('safety') or {}).get('warnings')))
    lines.append(f"✅ Safety checks passed\n<code>{ev['mint']}</code>")
    if stonk:
        lines.insert(2, '🏛 Launched on Stonk.fun')
    links = [f'<a href="{e(pump_url or "https://pump.fun/coin/" + ev["mint"])}"><b>See on {"Stonk" if stonk else "pump"}</b></a>',
             f'<a href="https://dexscreener.com/solana/{ev["mint"]}">DexScreener</a>']
    if x.get('url'):
        links.append(f'<a href="{e(x["url"])}">X post</a>')
    lines.append(' · '.join(links))
    if ref_code:
        lines.append(f'<i>New to pump? Enter code {e(ref_code)} in the pump app before your first buy (my referral: I may get a reward).</i>')
    return '\n'.join(l for l in lines if l)


def runner_text(i: dict, link: str, ref_code: str = '') -> str:
    """Telegram message for a token that joined 'Still climbing' (HTML)."""
    from .tiers import INFO as T
    e = html.escape; ch = i.get('change_pct') or {}
    hours = (i.get('alert_t') or 0) - (i.get('rated_t') or 0)
    tier = T.get(i.get('tier') or '', {}).get('label')
    lines = [f"📈 <b>STILL CLIMBING</b> · <b>${e(i.get('symbol') or '')}</b> — {e(i.get('name') or '')}",
             f"<b>{i['x']}x</b> since " + ('the $5k alert' if i.get('from_mc_alert') else f"the bot {'scanned' if i.get('no_x_link') else 'rated'} it") + f"{f' {hours / 3600:.1f} h ago' if hours > 0 else ''} "
             f"(${fmt(i.get('mc_at_rating_usd'))} → ${fmt(i.get('mc_usd'))} MC)",
             ' · '.join(p for p in (f"{ch['h1']:+.0f}% 1h" if ch.get('h1') is not None else '', f"{ch['m5']:+.0f}% 5m" if ch.get('m5') is not None else '',
                                   'on the curve' if i.get('on_curve') else f"on {e(i.get('dex') or 'a DEX')}",
                                   f"${fmt(i.get('liquidity_usd'))} liquidity" if i.get('liquidity_usd') else '') if p),
             (f'Rated: {e(tier)} · ' if tier else 'Buying now alert at $5k · ' if i.get('from_mc_alert') else 'Not rated (no X link in the token) · ' if i.get('no_x_link') else '') + safety_line(i),
             f'<b>{DEV_DUMP_LINE}</b>' if dev_dumped(i) else '',
             f'<b>{same_name_line(i)}</b>' if i.get('same_name') else '',
             *[f'<b>{e(l)}</b>' for l in warning_lines(i.get('safety_warnings'))],
             f"<i>Already up {i['x']}x: late entries can fall fast. Facts, not advice.</i>",
             f"<code>{i['mint']}</code>",
             f'<a href="{e(link)}"><b>See on {"Stonk" if i.get("launchpad") == "stonk" else "pump"}</b></a> · '
             f'<a href="https://dexscreener.com/solana/{i["mint"]}">DexScreener</a>']
    if ref_code and i.get('launchpad') != 'stonk':
        lines.append(f'<i>New to pump? Enter code {e(ref_code)} in the pump app before your first buy (my referral: I may get a reward).</i>')
    return '\n'.join(l for l in lines if l)


def mc_alert_line(i: dict) -> str:
    """Holders verdict of a 'Buying now' alert."""
    if i.get('risk') == 'risky':
        return f"⚠️ Risky holders: top 10 {i.get('top10_pct')}% · bundle {i.get('bundle_pct')}% (over 35%)"
    return f"✅ Healthy holders: top 10 {i.get('top10_pct')}% · bundle {i.get('bundle_pct')}%"


def mc_alert_text(i: dict, link: str, ref_code: str = '') -> str:
    """Telegram message for a 'Buying now' alert (HTML)."""
    e = html.escape; stonk = i.get('launchpad') == 'stonk'
    q = i.get('quote') or {}
    lines = [f"🟢 <b>BUYING NOW</b> · <b>${e(i.get('symbol') or '')}</b> — {e(i.get('name') or '')}",
             f"Crossed <b>${fmt(i.get('mc_usd'))}</b> MC · age {int((i.get('age_s') or 0) // 60)} min · {i.get('buyers')} buyers"
             + (f" · {i['net_buy_sol_5m']:+.1f} SOL net 5 min" if i.get('net_buy_sol_5m') is not None else ''),
             mc_alert_line(i),
             *[f'<b>{e(l)}</b>' for l in i.get('warning_lines') or []],
             f"💱 Paired with {e(q.get('symbol') or 'a token')}, not SOL" if q.get('mint') else '',
             "<i>People are buying: it can keep going or dump. Your call. Facts, not advice.</i>",
             f"<code>{i['mint']}</code>",
             f'<a href="{e(link)}"><b>See on {"Stonk" if stonk else "pump"}</b></a> · '
             f'<a href="https://dexscreener.com/solana/{i["mint"]}">DexScreener</a>']
    if ref_code and not stonk:
        lines.append(f'<i>New to pump? Enter code {e(ref_code)} in the pump app before your first buy (my referral: I may get a reward).</i>')
    return '\n'.join(l for l in lines if l)


def mc_text(mc_sol, sol_usd):
    """Market cap in dollars ("$10.2k MC" style); in SOL only if the SOL price is unknown."""
    if mc_sol is None:
        return '?'
    return f'${fmt(mc_sol * sol_usd)}' if sol_usd else f'{mc_sol:.0f} SOL'


def fmt(n):
    if n is None:
        return '?'
    n = float(n)
    for div, suf in ((1e6, 'M'), (1e3, 'k')):
        if n >= div:
            return f'{n / div:.1f}{suf}'
    return f'{n:.0f}'


class Notifier:
    def __init__(self, cfg, db, client: httpx.AsyncClient):
        self.cfg, self.db, self.c = cfg, db, client
        from .discord import Discord
        self.discord = Discord(cfg, db, client)
        if cfg.telegram_chat_id:
            for cid in cfg.telegram_chat_id.split(','):
                if cid.strip() and not any(c == cid.strip() for c, _ in db.chats()):
                    db.add_chat(cid.strip(), cfg.alert_min_tier)

    async def telegram(self, chat_id, text, preview=False):
        token = self.cfg.telegram_bot_token
        if str(chat_id).startswith(CLIENT):          # a chat of the clients' bot
            token, chat_id = self.cfg.telegram_client_bot_token, str(chat_id)[len(CLIENT):]
            stored = CLIENT + chat_id
        else:
            stored = chat_id
        if not token:
            return False
        try:
            r = await self.c.post(f'https://api.telegram.org/bot{token}/sendMessage', timeout=8.0,
                                  json={'chat_id': chat_id, 'text': text, 'parse_mode': 'HTML', 'disable_web_page_preview': not preview})
            if r.status_code == 403:      # the user blocked the bot
                self.db.del_chat(stored)
            elif r.status_code != 200:
                try:
                    desc = (r.json() or {}).get('description') or ''
                except ValueError:
                    desc = ''
                log.warning('telegram sendMessage (%s): HTTP %s %s', 'client bot' if stored.startswith(CLIENT) else 'main bot', r.status_code, desc[:120])
            return r.status_code == 200
        except httpx.HTTPError as e:
            log.warning('telegram error: %s', type(e).__name__); return False

    def _push_one(self, sub, payload):
        from pywebpush import webpush, WebPushException
        try:
            webpush(sub, json.dumps(payload), vapid_private_key=self.cfg.vapid_private_key, vapid_claims={'sub': self.cfg.vapid_subject}, ttl=600)
            return 'ok'
        except WebPushException as e:
            code = getattr(e.response, 'status_code', None)
            return 'gone' if code in (404, 410) else f'error {code}'

    async def push(self, payload, min_tier_of_alert=None, only_endpoint=None):
        if not (self.cfg.vapid_private_key and self.cfg.vapid_public_key):
            return 0
        sent = 0
        for endpoint, sub, min_tier in self.db.pushes():
            if only_endpoint and endpoint != only_endpoint:
                continue
            if min_tier_of_alert and not at_least(min_tier_of_alert, min_tier or self.cfg.alert_min_tier):
                continue
            res = await asyncio.to_thread(self._push_one, sub, payload)
            if res == 'gone':
                self.db.del_push(endpoint)
            elif res == 'ok':
                sent += 1
            else:
                log.warning('web push %s', res)
        return sent

    async def runner_alert(self, i: dict):
        """A rated token joined 'Still climbing': to every Web Push subscription and Telegram chat, whatever their tier setting."""
        import time as _t
        i = {**i, 'alert_t': _t.time()}; link = self.cfg.pump_url(i['mint'], i.get('launchpad'))
        payload = {'title': f"📈 Still climbing · ${i.get('symbol') or ''} {i['x']}x since " + ('the $5k alert' if i.get('from_mc_alert') else 'rated'),
                   'body': f"${fmt(i.get('mc_at_rating_usd'))} → ${fmt(i.get('mc_usd'))} MC" + (f" · {i['change_pct']['h1']:+.0f}% 1h" if (i.get('change_pct') or {}).get('h1') is not None else '') + (' · ⚠️ dev dumped' if dev_dumped(i) else '') + (' · ⚠️ same name as another coin' if i.get('same_name') else ''),
                   'tier': i.get('tier') or 'regular', 'color': '#22c55e', 'url': f"/#/token/{i['mint']}", 'tag': 'climb-' + i['mint'], 'pump_url': link}
        pushed = await self.push(payload)
        text = runner_text(i, link, self.cfg.pump_ref_code); tg = 0
        for chat_id, _min_tier in self.db.chats():
            if await self.telegram(chat_id, text):
                tg += 1
        dc = bool(await self.discord.runner(i)) if self.cfg.discord_runners else False
        return {'push': pushed, 'telegram': tg, 'discord': dc}

    async def mc_alert(self, i: dict):
        """A coin crossed MC_ALERT_USD with safety passed: the paid Discord channel, and every Telegram chat if MC_ALERT_TELEGRAM."""
        link = self.cfg.pump_url(i['mint'], i.get('launchpad')); tg = 0
        if self.cfg.mc_alert_telegram:
            text = mc_alert_text(i, link, self.cfg.pump_ref_code)
            for chat_id, _min_tier in self.db.chats():
                if await self.telegram(chat_id, text):
                    tg += 1
        dc = bool(await self.discord.mc_alert(i)) if self.cfg.mc_alert_discord and self.discord.enabled else False
        return {'telegram': tg, 'discord': dc}

    async def alert(self, ev: dict):
        t = INFO[ev['tier']]; n = (ev['data'].get('narrative') or {}); m = (ev['data'].get('safety') or {}).get('metrics') or {}
        lp = ev.get('launchpad') or ev['data'].get('launchpad')
        mc = mc_text(m.get('mc_sol'), ev.get('sol_usd') or ev['data'].get('sol_usd')) if m.get('mc_sol') else ''
        payload = {'title': f"{t['emoji']} {t['label']} · ${ev.get('symbol') or ''} ({ev['score']:.0f})" + (f' · {mc} MC' if mc else ''),
                   'body': (n.get('summary') or ev.get('name') or '')[:180], 'tier': ev['tier'], 'color': t['color'],
                   'url': f"/#/token/{ev['mint']}", 'tag': ev['mint'], 'pump_url': self.cfg.pump_url(ev['mint'], lp)}
        pushed = await self.push(payload, ev['tier'])
        text = alert_text(ev, self.cfg.pump_url(ev['mint'], lp), self.cfg.pump_ref_code); tg = 0
        for chat_id, min_tier in self.db.chats():
            if at_least(ev['tier'], min_tier or self.cfg.alert_min_tier) and await self.telegram(chat_id, text):
                tg += 1
        return {'push': pushed, 'telegram': tg}


HELP = ("<b>Narrative Alerts</b>\n"
        "/start — get alerts here\n/min &lt;tier&gt; — minimum tier: very_high, high, regular, low, very_bad\n"
        "/last — last 5 rated tokens\n/status — your settings\n/stop — no more alerts")


CLIENT = 'client:'     # chats of the clients' bot are stored as 'client:<chat id>' (same people can use both bots)


async def handle_command(cfg, db, notifier, chat: str, text: str, feed_fn, client_bot: bool = False) -> bool:
    """One Telegram command. chat is the stored chat key ('client:<id>' for the clients' bot). Returns True when the message
    carried an access key (so the caller can delete it from the chat)."""
    cmd, *args = text.split()
    cmd = cmd.split('@')[0].lower()
    send = lambda t: notifier.telegram(chat, t)
    info = db.chat_info(chat)                          # (min_tier, client_id) even when the client's access ended
    live = any(c == chat for c, _ in db.chats())
    if cmd == '/start':
        cid, ok = None, not cfg.admin_token and not client_bot
        if args and cfg.admin_token and hmac.compare_digest(args[0], cfg.admin_token):
            ok = True
        elif args:
            c = db.client_by_hash(key_hash(args[0]))
            if c and c['active'] and c['expires_t'] > time.time():
                ok, cid = True, c['id']
            elif c:
                await send('This key has expired or was disabled. Contact the seller to renew it, then send /start again.'); return True
        if not ok:
            await send('Welcome to <b>Narrative Alerts</b>. This bot is for subscribers: send <code>/start YOUR_KEY</code> '
                       'with the access key you were given.'); return bool(args)
        db.add_chat(chat, (info or (None,))[0] or cfg.alert_min_tier, cid)
        exp = f"\nAccess until <b>{time.strftime('%b %d, %Y %H:%M UTC', time.gmtime(db.client(cid)['expires_t']))}</b>." if cid else ''
        await send(f"✅ Alerts on. Minimum tier: <b>{INFO[(db.chat_info(chat) or (cfg.alert_min_tier,))[0]]['label']}</b>.{exp}\n"
                   + ("<i>Your key message was deleted from this chat for safety.</i>\n" if args else '') + '\n' + HELP)
        return bool(args)
    if not live:
        if info and info[1]:
            c = db.client(info[1])
            await send('Your access has ended' + (f" ({time.strftime('%b %d, %Y', time.gmtime(c['expires_t']))})" if c else '')
                       + '. Contact the seller to renew it: alerts come back here automatically, no need to /start again.')
        else:
            await send('Send <code>/start YOUR_KEY</code> first.')
        return False
    if cmd == '/min' and args and args[0].lower() in ORDER:
        db.add_chat(chat, args[0].lower()); await send(f"Minimum tier: <b>{INFO[args[0].lower()]['label']}</b>")
    elif cmd == '/stop':
        db.del_chat(chat); await send('Alerts off. /start YOUR_KEY to turn them back on.')
    elif cmd == '/status':
        mt = dict(db.chats()).get(chat); c = db.client(info[1]) if info and info[1] else None
        await send(f"Alerts on · minimum tier <b>{INFO[mt]['label']}</b>" +
                   (f"\nAccess until <b>{time.strftime('%b %d, %Y %H:%M UTC', time.gmtime(c['expires_t']))}</b>" if c else ''))
    elif cmd == '/last':
        rows = feed_fn(5)
        await send('\n'.join(f"{INFO[r['tier']]['emoji']} ${html.escape(r['symbol'] or '')} {r['score']:.0f} — "
                             f"{html.escape((r['data'].get('narrative') or {}).get('summary', '')[:90])}" for r in rows) or 'Nothing rated yet.')
    else:
        await send(HELP)
    return False


async def remind_expiring(cfg, db, notifier, now: float, days: float = 3):
    """Once per access period: tell a client on Telegram that their access ends in less than `days` days."""
    for c in db.clients():
        left = c['expires_t'] - now
        if not c['active'] or not 0 < left < days * 86400:
            continue
        k = f"tg_remind:{c['id']}:{int(c['expires_t'])}"
        if db.get(k):
            continue
        db.put(k, '1')
        for chat in db.client_chats(c['id']):
            await notifier.telegram(chat, f"⏳ Your Narrative Alerts access ends in <b>{max(1, round(left / 86400))} day(s)</b> "
                                          f"({time.strftime('%b %d, %Y', time.gmtime(c['expires_t']))}). Contact the seller to renew it.")


def as_command(text: str, client_bot: bool) -> str:
    """A client key pasted alone in the clients' bot counts as /start KEY."""
    if client_bot and text.startswith('na_') and len(text.split()) == 1:
        return '/start ' + text
    return text


async def _poll(cfg, db, notifier, client, feed_fn, token, offset_key, prefix, client_bot):
    """Long-polls one bot. Only one program may poll a bot token: a 409 means another program polls this one."""
    base = f'https://api.telegram.org/bot{token}'
    offset = int(db.get(offset_key, '0') or 0); last_remind = 0.0; polled = False
    while True:
        try:
            if client_bot and time.time() - last_remind > 3600:
                last_remind = time.time(); await remind_expiring(cfg, db, notifier, last_remind)
            r = await client.get(f'{base}/getUpdates', params={'offset': offset, 'timeout': 25}, timeout=35.0)
            if r.status_code == 409:
                log.error('another program is polling this Telegram bot (409); commands paused 60 s'); await asyncio.sleep(60); continue
            if r.status_code != 200:     # e.g. 401: the token in .env is wrong or was revoked
                desc = ''
                try:
                    desc = (r.json() or {}).get('description') or ''
                except ValueError:
                    pass
                log.error('telegram %s getUpdates: HTTP %s %s; retry in 30 s', 'client bot' if client_bot else 'main bot', r.status_code, desc[:120])
                await asyncio.sleep(30); continue
            if not polled:
                polled = True; log.info('telegram %s: polling ok', 'client bot' if client_bot else 'main bot')
            for u in (r.json().get('result') or []):
                offset = u['update_id'] + 1; db.put(offset_key, offset)
                msg = u.get('message') or {}
                text = (msg.get('text') or '').strip(); chat = str((msg.get('chat') or {}).get('id', ''))
                text = as_command(text, client_bot)
                if not chat or not text.startswith('/') or (msg.get('chat') or {}).get('type') != 'private':
                    continue
                had_key = await handle_command(cfg, db, notifier, prefix + chat, text, feed_fn, client_bot)
                if had_key:          # the access key should not stay in the chat history
                    try:
                        await client.post(f'{base}/deleteMessage', json={'chat_id': chat, 'message_id': msg.get('message_id')}, timeout=8.0)
                    except httpx.HTTPError:
                        pass
        except asyncio.CancelledError:
            raise
        except Exception as e:   # network hiccups must not stop the bot
            log.warning('telegram polling: %s', type(e).__name__); await asyncio.sleep(5)


async def telegram_commands(cfg, db, notifier: Notifier, client: httpx.AsyncClient, feed_fn):
    """The clients' bot (TELEGRAM_CLIENT_BOT_TOKEN), always polled when set, and the main bot only with TELEGRAM_COMMANDS=true
    (keep it false while another program, like an older bot, polls the same token)."""
    jobs = []
    if cfg.telegram_client_bot_token:
        jobs.append(_poll(cfg, db, notifier, client, feed_fn, cfg.telegram_client_bot_token, 'tg_client_offset', CLIENT, True))
    if cfg.telegram_bot_token and cfg.telegram_commands:
        jobs.append(_poll(cfg, db, notifier, client, feed_fn, cfg.telegram_bot_token, 'tg_offset', '', False))
    if jobs:
        await asyncio.gather(*jobs)
