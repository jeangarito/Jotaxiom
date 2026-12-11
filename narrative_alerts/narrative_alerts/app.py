"""Web app + API + the background jobs (pump.fun listener, scan loop, Telegram commands), in one process.
Run:  python -m narrative_alerts.app            (reads the environment, see .env.example)
      python -m narrative_alerts.app --demo     (no network: sample data, to look at the app)"""
import argparse, asyncio, hmac, json, logging, os, statistics, time
import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from .config import Config
from .db import DB
from .tiers import INFO, ORDER, TIERS

STATIC = os.path.join(os.path.dirname(__file__), 'static')
log = logging.getLogger('app')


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
    return {'hours': hours, 'tiers': out, 'checked': counts,
            'note': 'Peak and end market cap during the hour after each rating, from our pump.fun recorder. Measured facts, not advice.'}


def create_app(cfg: Config, db: DB, notifier=None) -> FastAPI:
    app = FastAPI(title='Narrative Alerts', docs_url=None, redoc_url=None)

    def auth(req: Request):
        if not cfg.admin_token:
            return
        got = req.headers.get('x-access-key') or req.query_params.get('key') or ''
        if not hmac.compare_digest(got, cfg.admin_token):
            raise HTTPException(401, 'access key required')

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
                'needs_key': bool(cfg.admin_token), 'telegram': bool(cfg.telegram_bot_token),
                'pump_link': cfg.pump_link, 'pump_ref_code': cfg.pump_ref_code}

    @app.get('/api/feed')
    async def feed(req: Request, tier: str = '', include_unsafe: int = 0, limit: int = 100, since: float = 0):
        auth(req)
        tiers = [t for t in tier.split(',') if t in INFO] or None
        return {'items': db.feed(tiers, bool(include_unsafe), max(1, min(limit, 300)), since or None), 'now': time.time()}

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

    @app.post('/api/push/subscribe')
    async def subscribe(req: Request):
        auth(req)
        body = await req.json(); sub = body.get('subscription') or {}; mt = body.get('min_tier') or cfg.alert_min_tier
        if not sub.get('endpoint', '').startswith('https://') or mt not in INFO:
            raise HTTPException(400, 'bad subscription')
        db.add_push(sub['endpoint'], sub, mt)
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
    from launch_risk.live import LiveStore, listen
    from .engine import Engine
    from .narrative import NarrativeJudge
    from .notify import Notifier, telegram_commands
    from .xsource import XSource

    db = DB(cfg.db_path)
    client = httpx.AsyncClient(headers={'User-Agent': 'narrative-alerts/1.0'}, limits=httpx.Limits(max_connections=40))
    notifier = Notifier(cfg, db, client)
    store = LiveStore(creators_path=os.path.splitext(cfg.db_path)[0] + '_creators.sqlite')
    engine = Engine(cfg, store, db, client, XSource(client, cfg.fxtwitter_base, cfg.x_bearer_token), NarrativeJudge(cfg.anthropic_model, cfg.anthropic_effort), notifier)
    app = create_app(cfg, db, notifier)
    server = uvicorn.Server(uvicorn.Config(app, host=cfg.host, port=cfg.port, log_level='warning'))
    log.info('web app on http://%s:%s | pump.fun via %s | model %s | alerts from tier %s', cfg.host, cfg.port, cfg.ws_url.split('?')[0],
             cfg.anthropic_model, cfg.alert_min_tier)
    await asyncio.gather(server.serve(), listen(store, cfg.ws_url, log=log.info), engine.run(),
                         telegram_commands(cfg, db, notifier, client, lambda n: db.feed(limit=n)))


def main():
    a = argparse.ArgumentParser(); a.add_argument('--demo', action='store_true', help='sample data, no network'); o = a.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(name)s %(message)s')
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
