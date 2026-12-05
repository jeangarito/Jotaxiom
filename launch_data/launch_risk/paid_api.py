"""Pay-per-call API (x402, official Solana Foundation SDK) over the live store.
  GET /health                 free
  GET /webacy, /v1/webacy     free: Webacy Benchmark (launch_risk.webacy_bench)
  GET /v1/token/{mint}?age=   paid: PRICE in USDC per call, to PAY_TO, on NETWORK (x402 'exact' scheme, settled by the facilitator)
                              + a `webacy` risk block (snipers, bundlers, holders, authorities) when WEBACY_API_KEY is set
Env: PAY_TO (public receiving address; never a private key), PRICE (default $0.002), NETWORK (solana-devnet | solana),
     FACILITATOR_URL (an x402 facilitator that supports that Solana network), WS_URL (websocket; may hold an API key, never printed).
Run: uvicorn launch_risk.paid_api:create_app --factory --host 0.0.0.0 --port 8080"""
import asyncio, json, os, re, time
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from .stats_page import stats_html
from .survival_page import survival_html
from .webacy_page import webacy_html
from x402 import x402ResourceServer
from x402.http import HTTPFacilitatorClient, FacilitatorConfig
from x402.http.middleware import fastapi_payment_middleware
from x402.mechanisms.svm.exact import ExactSvmServerScheme
from x402.mechanisms.svm.constants import SOLANA_MAINNET_CAIP2, SOLANA_DEVNET_CAIP2
from .live import LiveStore, listen
from .report import report
from . import webacy

PAY_TO = os.environ.get('PAY_TO', 'CxZ3DU7yj4twWn6mgf6Txx2ZiZDMJMUZ7UdwraHi4F4')
PRICE = os.environ.get('PRICE', '$0.002').strip()
if not PRICE.startswith('$'): PRICE = '$' + PRICE   # api.env sin '$' (systemd)
NETWORK = {'solana': SOLANA_MAINNET_CAIP2, 'solana-devnet': SOLANA_DEVNET_CAIP2}[os.environ.get('NETWORK', 'solana-devnet')]
MINT_RX = re.compile(r'^[1-9A-HJ-NP-Za-km-z]{32,44}$')

ROUTES = {'GET /v1/token/*': {'accepts': {'scheme': 'exact', 'payTo': PAY_TO, 'price': PRICE, 'network': NETWORK},
                              'description': 'pump.fun launch facts for one token (creator and creator track record, block-0 buying, holders, activity, migration). Facts, not advice.'}}


class _JsonFile:
    """Reads a JSON file written by another process (the daily survival job) and re-reads it only when it changes."""
    def __init__(self, path): self.path, self.mtime, self.data = path, None, None

    def get(self):
        try: m = os.path.getmtime(self.path)
        except OSError: return None
        if m != self.mtime:
            try:
                with open(self.path) as f: self.data = json.load(f)
                self.mtime = m
            except (OSError, json.JSONDecodeError): pass
        return self.data


def build_app(store=None, facilitator=None, start_listener=True, risk=None):
    """risk: a webacy.WebacyClient (tests); default from WEBACY_API_KEY, or None = no `webacy` block."""
    risk = risk if risk is not None else webacy.from_env()
    store = store or LiveStore(stats_path=os.environ.get('STATS_FILE', 'stats.json'), creators_path=os.environ.get('CREATORS_DB', 'creators.sqlite'))
    if facilitator is not None: fac = facilitator
    elif os.environ.get('FACILITATOR_URL'): fac = HTTPFacilitatorClient(FacilitatorConfig(url=os.environ['FACILITATOR_URL']))
    else: raise SystemExit('FACILITATOR_URL is required: an x402 facilitator that supports the chosen Solana network')
    server = x402ResourceServer(fac); server.register('solana:*', ExactSvmServerScheme())

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(listen(store, os.environ.get('WS_URL') or 'wss://api.mainnet-beta.solana.com')) if start_listener else None
        yield
        if task: task.cancel()

    app = FastAPI(title='pump.fun Launch Data for Agents', lifespan=lifespan)
    pay = fastapi_payment_middleware(ROUTES, server)

    @app.middleware('http')
    async def x402_mw(request: Request, call_next):
        return await pay(request, call_next)

    @app.get('/health')
    def health():
        now = time.time()
        with store.lock:
            return {'ok': store.last_msg is not None and now - store.last_msg < 60, 'tokens_in_memory': len(store.trades),
                    'last_message_age_s': round(now - store.last_msg, 1) if store.last_msg else None, 'gaps_last_hour': sum(1 for g in store.gaps if g > now - 3600),
                    'price_per_call': PRICE, 'network': NETWORK, 'pay_to': PAY_TO,
                    'webacy': {'enabled': risk is not None, 'calls': risk.calls if risk else 0}}

    @app.get('/v1/stats')
    def stats(hours: float = 72):
        """Free: hourly block-0 statistics measured live (share of launches sniped in block 0, and how often each bucket reached 200 SOL)."""
        with store.lock: return store.stats.report(max(1.0, min(hours, 24 * 60)))

    @app.get('/stats', response_class=HTMLResponse)
    def stats_page():
        with store.lock: r = store.stats.report(24 * 14)
        return stats_html(r)

    surv_dir = os.environ.get('SURVIVAL_DIR', 'survival_data')
    surv, surv_meta = _JsonFile(os.path.join(surv_dir, 'survival.json')), _JsonFile(os.path.join(surv_dir, 'scan_meta.json'))

    @app.get('/v1/survival')
    def survival_json():
        """Free: Launch Survival. Share of migrated pump.fun tokens still trading on day 1/3/7/14/30, by block-0 bucket.
        Market data from the CoinGecko API (attribution required when shown); block-0 data from our recorder."""
        r = surv.get()
        if r is None: raise HTTPException(503, 'survival data not ready yet')
        return dict(r, attribution='Data provided by CoinGecko (https://www.coingecko.com/en/api)', damaged_files_skipped=(surv_meta.get() or {}).get('damaged_files_skipped', []))

    @app.get('/survival', response_class=HTMLResponse)
    def survival_page(g: str = 'sol_curve_only', t: int = 0):
        r = surv.get()
        if r is None: return HTMLResponse('<p>Launch Survival: data not ready yet.</p>', status_code=503)
        return survival_html(r, g, t or None, surv_meta.get())

    bench = _JsonFile(os.path.join(surv_dir, 'webacy_bench.json'))

    @app.get('/v1/webacy')
    def webacy_json():
        """Free: Webacy Benchmark. Webacy's Solana sniper/bundler flags vs our block-0 measurement and CoinGecko-based survival."""
        r = bench.get()
        if r is None: raise HTTPException(503, 'webacy benchmark not ready yet')
        return dict(r, attribution=[webacy.ATTRIBUTION, 'Data provided by CoinGecko (https://www.coingecko.com/en/api)'])

    @app.get('/webacy', response_class=HTMLResponse)
    def webacy_page():
        r = bench.get()
        if r is None: return HTMLResponse('<p>Webacy Benchmark: data not ready yet.</p>', status_code=503)
        return webacy_html(r)

    @app.get('/v1/recent')
    def recent(minutes: float = 10, limit: int = 50):
        """Free: tokens created in the last minutes that this API has in memory (to pick one for /v1/token)."""
        return {'tokens': store.recent(max(1.0, min(minutes, 180.0)), max(1, min(limit, 200)))}

    @app.get('/v1/token/{mint}')
    def token(mint: str, age: float | None = None):
        if not MINT_RX.match(mint): raise HTTPException(400, 'invalid mint address')
        if age is not None: age = max(0.0, min(age, 3 * 3600))
        creators = store.creators()
        with store.lock: r = report(store, mint, age=age, creators=creators)
        if 'error' in r: raise HTTPException(404, r['error'])
        if risk is not None: r['webacy'] = webacy.token_block(risk, mint, deadline_s=3.0)   # outside the store lock; cached per token
        return r

    app.state.store = store
    return app


def create_app():
    """uvicorn factory: uvicorn launch_risk.paid_api:create_app --factory --host 0.0.0.0 --port 8080"""
    return build_app()
