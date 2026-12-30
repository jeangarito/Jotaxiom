"""Web app + API + the background jobs (pump.fun listener, scan loop, Telegram commands), in one process.
Run:  python -m narrative_alerts.app            (reads the environment, see .env.example)
      python -m narrative_alerts.app --demo     (no network: sample data, to look at the app)"""
import argparse, asyncio, hmac, json, logging, os, re, statistics, time
import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from .clients import key_hash, new_key, view as client_view
from .config import Config
from .db import DB
from . import shadow as shadow_mod, scanner as scanner_mod, lab as lab_mod
from .gmgn import ipv4_client
from .tiers import INFO, ORDER, TIERS

STATIC = os.path.join(os.path.dirname(__file__), 'static')
log = logging.getLogger('app')
MINT_RE = re.compile(r'^[1-9A-HJ-NP-Za-km-z]{32,44}$')


def seen_by_feed(store, mint, cfg, now, sol_usd=None):
    """What the live pump.fun feed knows about a mint right now (it keeps the last 3 hours), plus, in plain words, why the
    bot has not checked it if that is the case. None if the feed does not hold it."""
    if store is None:
        return None
    from launch_risk.features import SUPPLY
    with store.lock:
        tc = store.created.get(mint); L = list(store.trades.get(mint) or []); meta = dict(store.meta.get(mint) or {})
        mig = store.migrated.get(mint)
        q, qinfo = store.quote_of(mint) if hasattr(store, 'quote_of') else (None, None)
    if tc is None and not L:
        return None
    buyers = len({x['wallet'] for x in L if x['side'] == 'buy'})
    priced = [x for x in L if x['price'] > 0]
    mc = priced[-1]['price'] * SUPPLY if priced else None
    peak = max(x['price'] for x in priced) * SUPPLY if priced else None
    qsym = (qinfo or {}).get('symbol') or (q[:4] + '…' if q else None)
    quote = {'mint': q, 'symbol': (qinfo or {}).get('symbol'), 'name': (qinfo or {}).get('name')} if q else None
    unpriced = sum(1 for x in L if x.get('q') and not x['sol_curve'])
    age = now - tc if tc else None
    why = []
    if meta.get('mayhem') and cfg.block_mayhem:
        why.append("Mayhem mode coin (pump.fun's own agent trades it): blocked (BLOCK_MAYHEM).")
    elif meta.get('mayhem') and not cfg.rate_mayhem:
        why.append("Mayhem mode coin (pump.fun's own agent trades it): shown on the Hot board, but not sent to Claude, "
                   'to keep reading costs down (RATE_MAYHEM).')
    if age is not None and age < cfg.min_age_s:
        why.append(f'Too new: checks start {int(cfg.min_age_s)} s after launch.')
    else:
        if len(L) < cfg.min_trades:
            why.append(f'Only {len(L)} trades (needs {cfg.min_trades}).')
        if buyers < cfg.min_unique_buyers:
            why.append(f'Only {buyers} different buyers (needs {cfg.min_unique_buyers}).')
        if mc is not None and mc < cfg.min_mc_sol:
            why.append('Market cap under ' + (f'${cfg.min_mc_sol * sol_usd / 1000:.1f}k' if sol_usd else f'{cfg.min_mc_sol:.0f} SOL') + '.')
        if age is not None and age > cfg.max_age_s:
            why.append(f'Past the first {int(cfg.max_age_s // 60)} minutes, the window the bot checks.')
        if q and unpriced:
            why.append(f'Trades against {qsym}, not SOL: waiting for its price to count them.')
        elif not q and not meta.get('launchpad') and L and not all(x.get('sol_curve', True) for x in L[:5]):
            why.append('Not a standard pump.fun SOL curve.')
    return {'launched_t': tc, 'name': meta.get('name'), 'symbol': meta.get('symbol'), 'creator': meta.get('creator'),
            'trades': len(L), 'buyers': buyers, 'first_trade_t': L[0]['t'] if L else None, 'last_trade_t': L[-1]['t'] if L else None,
            'mc_sol': round(mc, 2) if mc else None, 'peak_mc_sol': round(peak, 2) if peak else None, 'migrated_t': mig,
            'quote': quote, 'launchpad': meta.get('launchpad') or (getattr(store, 'orphan_launchpad', {}) or {}).get(mint) or 'pump',
            'why_not_checked': why}


def tier_stats(db, hours=24):
    rows, counts = db.stats(time.time() - hours * 3600)
    out = []
    for k in ORDER:
        rs = [r for r in rows if r[0] == k]
        safe = [r for r in rs if r[1]]
        fin = [json.loads(r[3]) for r in safe if r[3]]
        fin = [o for o in fin if o.get('final')]
        out.append({**INFO[k], 'rated': len(rs), 'passed_safety': len(safe), 'alerted': sum(1 for r in rs if r[2]),
                    'outcomes_1h': len(fin),
                    'reached_2x_pct': round(100 * sum(1 for o in fin if o['peak_x'] >= 2) / len(fin), 1) if fin else None,
                    'median_peak_x': round(statistics.median(o['peak_x'] for o in fin), 2) if fin else None,
                    'halved_pct': round(100 * sum(1 for o in fin if o['now_x'] <= 0.5) / len(fin), 1) if fin else None})
    hot = {}
    if hasattr(db, 'hot_calls'):
        calls = db.hot_calls(time.time() - hours * 3600)
        for k, want in (('safe', True), ('unsafe', False)):
            cs = [c for c in calls if c['safe'] == want]; fin = [c['outcome'] for c in cs if (c['outcome'] or {}).get('final')]
            hot[k] = {'entered': len(cs), 'outcomes_1h': len(fin),
                      'reached_1_5x_pct': round(100 * sum(1 for o in fin if o['peak_x'] >= 1.5) / len(fin), 1) if fin else None,
                      'reached_2x_pct': round(100 * sum(1 for o in fin if o['peak_x'] >= 2) / len(fin), 1) if fin else None,
                      'median_peak_x': round(statistics.median(o['peak_x'] for o in fin), 2) if fin else None,
                      'halved_pct': round(100 * sum(1 for o in fin if o['now_x'] <= 0.5) / len(fin), 1) if fin else None}
    return {'hours': hours, 'tiers': out, 'checked': counts, 'claude': db.claude_usd(time.time() - hours * 3600), 'hot': hot,
            'note': 'Peak and end market cap during the hour after each rating, from our pump.fun recorder. Measured facts, not advice.'}


def create_app(cfg: Config, db: DB, notifier=None, store=None, market=None, hot=None, runners=None, paper=None, engine=None) -> FastAPI:
    app = FastAPI(title='Narrative Alerts', docs_url=None, redoc_url=None)

    seen_write: dict[int, tuple[float, str]] = {}     # client id -> (last time written, ip): at most one write a minute

    def auth(req: Request) -> dict:
        """The admin key (ADMIN_TOKEN) or a client key that is active and not expired. Returns who it is."""
        if not cfg.admin_token:
            return {'role': 'admin'}
        got = req.headers.get('x-access-key') or req.query_params.get('key') or ''
        if got and hmac.compare_digest(got, cfg.admin_token):
            return {'role': 'admin'}
        c = db.client_by_hash(key_hash(got)) if got else None
        if not c:
            raise HTTPException(401, 'access key required')
        now = time.time()
        if not c['active']:
            raise HTTPException(401, 'access disabled')
        if c['expires_t'] <= now:
            raise HTTPException(401, 'access expired')
        ip = (req.headers.get('x-forwarded-for') or '').split(',')[0].strip() or (req.client.host if req.client else '')
        last = seen_write.get(c['id'])
        if not last or now - last[0] > 60 or last[1] != ip:
            seen_write[c['id']] = (now, ip); db.client_seen(c['id'], now, ip)
        return {'role': 'client', 'id': c['id'], 'name': c['name'], 'expires_t': c['expires_t']}

    def admin(req: Request) -> dict:
        who = auth(req)
        if who['role'] != 'admin':
            raise HTTPException(403, 'admin only')
        return who

    for name, media in (('index.html', 'text/html'), ('sw.js', 'text/javascript'), ('manifest.webmanifest', 'application/manifest+json'),
                        ('icon.svg', 'image/svg+xml'), ('icon-192.png', 'image/png'), ('icon-512.png', 'image/png')):
        def make(n=name, mt=media):
            async def f():
                return FileResponse(os.path.join(STATIC, n), media_type=mt, headers={'Cache-Control': 'no-cache'})
            return f
        app.api_route('/' if name == 'index.html' else f'/{name}', methods=['GET', 'HEAD'], include_in_schema=False)(make())

    @app.api_route('/health', methods=['GET', 'HEAD'])
    async def health():
        return {'ok': True}

    @app.get('/api/config')
    async def config(req: Request):
        return {'tiers': [INFO[k] for k in ORDER], 'alert_min_tier': cfg.alert_min_tier, 'vapid_public_key': cfg.vapid_public_key or None,
                'needs_key': bool(cfg.admin_token), 'telegram': bool(cfg.telegram_bot_token), 'telegram_client_bot': cfg.telegram_client_bot_username or None,
                'pump_link': cfg.pump_link, 'pump_ref_code': cfg.pump_ref_code, 'stonk_link': cfg.stonk_link if cfg.stonk else None}

    @app.get('/api/feed')
    async def feed(req: Request, tier: str = '', include_unsafe: int = 0, limit: int = 100, since: float = 0):
        auth(req)
        tiers = [t for t in tier.split(',') if t in INFO] or None
        return {'items': db.feed(tiers, bool(include_unsafe), max(1, min(limit, 300)), since or None), 'now': time.time(),
                'sol_usd': await market.sol_usd() if market else None}

    @app.get('/api/hot')
    async def hot_board(req: Request):
        """Tokens being bought right now, whatever their narrative (refreshed every 10 s by the engine)."""
        auth(req)
        st = hot.state() if hot else {'items': [], 'updated_t': 0}
        return {**st, 'now': time.time(), 'sol_usd': await market.sol_usd() if market else None}

    @app.get('/api/runners')
    async def runners_board(req: Request):
        """Rated tokens that kept climbing after the rating, also on PumpSwap (refreshed every minute by the engine)."""
        auth(req)
        st = runners.state() if runners else {'items': [], 'updated_t': 0, 'rules': {}}
        return {**st, 'now': time.time()}

    @app.get('/api/lookup/{mint}')
    async def lookup(mint: str, req: Request):
        """Everything about one token: every check the bot made (when and what it found), what the live feed sees now and
        its market right now in dollars."""
        auth(req)
        mint = mint.strip()
        if not MINT_RE.match(mint):
            raise HTTPException(400, 'that does not look like a Solana token address')
        now = time.time()
        sol, mk = (await asyncio.gather(market.sol_usd(), market.token(mint))) if market else (None, None)
        seen = seen_by_feed(store, mint, cfg, now, sol)
        if not mk and seen and seen['mc_sol'] and sol:
            mk = {'source': 'live feed', 'mc_usd': seen['mc_sol'] * sol, 'on_curve': not seen['migrated_t'], 't': seen['last_trade_t']}
        return {'mint': mint, 'now': now, 'sol_usd': sol, 'evals': db.token(mint), 'seen': seen, 'market': mk}

    @app.get('/api/search')
    async def search(req: Request, q: str = ''):
        auth(req)
        q = q.strip().lstrip('$')
        return {'items': db.search(q) if len(q) >= 2 else []}

    @app.get('/api/token/{mint}')
    async def token(mint: str, req: Request):
        auth(req)
        rows = db.token(mint)
        if not rows:
            raise HTTPException(404, 'not rated yet')
        return {'latest': rows[0], 'history': rows[1:]}

    @app.get('/api/stats')
    async def stats(req: Request, hours: int = 24):
        auth(req)
        return tier_stats(db, max(1, min(hours, 24 * 30)))

    @app.get('/api/shadow')
    async def shadow_results(req: Request, hours: int = 168):
        admin(req)
        hours = max(1, min(hours, 24 * 30))
        return {'hours': hours, **shadow_mod.report(db.shadow_trades(time.time() - hours * 3600))}

    @app.get('/api/scan')
    async def scan_results(req: Request, hours: int = 24):
        admin(req)
        hours = max(1, min(hours, 24 * 30))
        return {'hours': hours, **scanner_mod.report(db.scan_trades(time.time() - hours * 3600))}

    @app.get('/api/debug/memory')
    async def debug_memory(req: Request):
        admin(req)
        out = {}
        try:
            with open('/proc/self/status') as f:
                for line in f:
                    if line.startswith(('VmRSS', 'VmSwap', 'VmHWM')):
                        k, v = line.split(':', 1); out[k] = v.strip()
        except OSError:
            pass
        if engine is not None:
            out.update(engine.memory_stats())
        return out

    @app.get('/api/paper')
    async def paper_page(req: Request):
        admin(req)
        if paper is None:
            return {'enabled': False}
        try:
            sol = await market.sol_usd() if market else None
        except Exception:
            sol = None
        return {'enabled': True, **paper.page(sol)}

    @app.post('/api/paper/pause')
    async def paper_pause(req: Request):
        admin(req)
        if paper is None:
            raise HTTPException(404, 'paper wallet is off')
        body = await req.json()
        paper.set_paused(bool(body.get('paused')))
        return {'paused': paper.paused()}

    @app.post('/api/paper/sell/{pid}')
    async def paper_sell(pid: int, req: Request):
        admin(req)
        if paper is None:
            raise HTTPException(404, 'paper wallet is off')
        res = await paper.sell(pid)
        if res is None:
            raise HTTPException(404, 'no open position with that id')
        if res.get('error'):
            raise HTTPException(409, res['error'])
        return res

    @app.get('/api/scan/page')
    async def scan_page(req: Request, hours: int = 168):
        admin(req)
        hours = max(1, min(hours, 24 * 30))
        try:
            sol = await market.sol_usd() if market else None
        except Exception:
            sol = None
        return {'hours': hours, 'enabled': bool(cfg.scan_paper), 'fee_pct': cfg.scan_fee_pct, 'tx_sol': cfg.scan_tx_cost_sol,
                'only_alerted': cfg.scan_only_alerted, 'add_sol': cfg.scan_add_sol, 'whale_sol': cfg.scan_whale_sol, 'stop_pct': cfg.scan_stop_pct,
                'wallet_since': scanner_mod.since_t(cfg.scan_wallet_since) or None,
                **scanner_mod.page(db.scan_trades(max(time.time() - hours * 3600, scanner_mod.since_t(cfg.scan_wallet_since))),
                                   cfg.scan_size_sol, cfg.scan_start_sol, sol)}

    @app.get('/api/lab')
    async def lab_results(req: Request, days: float = 7):
        admin(req)
        days = max(0.1, min(days, 30))
        return {'days': days, **lab_mod.report(db.lab_trades(time.time() - days * 86400), cfg.lab_start_usd, cfg.lab_size_usd)}

    @app.get('/api/me')
    async def me(req: Request):
        return auth(req)

    @app.get('/api/admin/clients')
    async def clients_list(req: Request):
        admin(req); now = time.time()
        return {'items': [client_view(c, now) for c in db.clients()], 'now': now}

    @app.post('/api/admin/clients')
    async def clients_add(req: Request):
        admin(req); body = await req.json(); name = str(body.get('name') or '').strip(); days = float(body.get('days') or 30)
        if not name or not 0 < days <= 3660:
            raise HTTPException(400, 'name and days (1-3660) needed')
        key = new_key(); cid = db.add_client(name, key_hash(key), time.time() + days * 86400)
        return {'client': client_view(db.client(cid)), 'key': key}

    @app.post('/api/admin/clients/{cid}/{action}')
    async def clients_change(cid: int, action: str, req: Request):
        admin(req)
        if not db.client(cid):
            raise HTTPException(404, 'no such client')
        out = {}
        if action == 'extend':
            days = float((await req.json()).get('days') or 30)
            if not 0 < days <= 3660:
                raise HTTPException(400, 'days 1-3660')
            db.extend_client(cid, days * 86400, time.time())
        elif action in ('disable', 'enable'):
            db.set_client_active(cid, action == 'enable')
        elif action == 'newkey':
            out['key'] = new_key(); db.set_client_key(cid, key_hash(out['key']))
        else:
            raise HTTPException(404, 'unknown action')
        return {'client': client_view(db.client(cid)), **out}

    @app.post('/api/push/subscribe')
    async def subscribe(req: Request):
        who = auth(req)
        body = await req.json(); sub = body.get('subscription') or {}; mt = body.get('min_tier') or cfg.alert_min_tier
        if not sub.get('endpoint', '').startswith('https://') or mt not in INFO:
            raise HTTPException(400, 'bad subscription')
        db.add_push(sub['endpoint'], sub, mt, who.get('id'))
        return {'ok': True, 'min_tier': mt}

    @app.post('/api/push/unsubscribe')
    async def unsubscribe(req: Request):
        auth(req)
        body = await req.json(); db.del_push((body.get('endpoint') or ''))
        return {'ok': True}

    @app.post('/api/push/test')
    async def push_test(req: Request):
        auth(req)
        body = await req.json()
        if not notifier:
            return {'sent': 0}
        t = INFO['very_high']
        n = await notifier.push({'title': f"{t['emoji']} Test alert", 'body': 'Notifications work. Purple = very high narrative.',
                                 'tier': 'very_high', 'color': t['color'], 'url': '/', 'tag': 'test'}, only_endpoint=body.get('endpoint'))
        return {'sent': n}

    return app


async def run(cfg: Config):
    import uvicorn
    from launch_risk.live import LiveStore, listen, listen_launchlab, PUMP_MINT_AUTHORITY
    from .engine import Engine
    from .narrative import NarrativeJudge
    from .notify import Notifier, telegram_commands
    from .market import Market
    from .xsource import XSource

    db = DB(cfg.db_path)
    client = httpx.AsyncClient(headers={'User-Agent': 'narrative-alerts/1.0'}, limits=httpx.Limits(max_connections=40))
    notifier = Notifier(cfg, db, client)
    store = LiveStore(creators_path=os.path.splitext(cfg.db_path)[0] + '_creators.sqlite')
    market = Market(client)
    engine = Engine(cfg, store, db, client, XSource(client, cfg.fxtwitter_base, cfg.x_bearer_token), NarrativeJudge(cfg.anthropic_model, cfg.anthropic_effort),
                    notifier, market, gmgn_client=ipv4_client() if cfg.gmgn_api_key else None)
    app = create_app(cfg, db, notifier, store, market, engine.hot, engine.runners, engine.paper, engine)
    server = uvicorn.Server(uvicorn.Config(app, host=cfg.host, port=cfg.port, log_level='warning'))
    log.info('web app on http://%s:%s | pump.fun via %s | model %s | alerts from tier %s', cfg.host, cfg.port, cfg.ws_url.split('?')[0],
             cfg.anthropic_model, cfg.alert_min_tier)
    extra = [listen_launchlab(store, cfg.ws_url, cfg.stonk_rpc_url, launchpad='stonk', log=log.info, via=cfg.ws_connect_via or None)] if cfg.stonk else []
    feeds = [listen(store, cfg.ws_url, log=log.info, via=cfg.ws_connect_via or None, tag=f'#{k + 1}' if cfg.ws_connections > 1 else '')
             for k in range(cfg.ws_connections)]
    create_via = None if cfg.ws_create_route == 'direct' else (cfg.ws_connect_via or None)
    feeds += [listen(store, cfg.ws_url, log=log.info, via=create_via, tag=f'launches #{k + 1}', account=PUMP_MINT_AUTHORITY,
                     silence_s=60.0, gaps=False) for k in range(cfg.ws_create_connections)]
    await asyncio.gather(server.serve(), *feeds, *extra, engine.run(),
                         telegram_commands(cfg, db, notifier, client, lambda n: db.feed(limit=n)))


def main():
    a = argparse.ArgumentParser(); a.add_argument('--demo', action='store_true', help='sample data, no network'); o = a.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(name)s %(message)s')
    from .logsafe import install; install()
    cfg = Config()
    if o.demo:
        import uvicorn
        from .demo import seed
        cfg.db_path = cfg.db_path if os.environ.get('DB_PATH') else 'demo.sqlite'
        db = DB(cfg.db_path); seed(db)
        uvicorn.run(create_app(cfg, db), host=cfg.host, port=cfg.port, log_level='warning')
        return
    asyncio.run(run(cfg))


if __name__ == '__main__':
    main()
