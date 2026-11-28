"""HTTP API over the live store. Standard library only.
  GET /health                         -> status, tokens in memory, last message age, gaps in the last hour
  GET /v1/token/<mint>[?age=SECONDS]  -> facts report (default: now). Payment (x402) is added in front of this route later.
Run: WS_URL=wss://... python3 -m launch_risk.api --port 8080   (the URL can hold an API key: it is never printed or returned)"""
import argparse, asyncio, json, os, re, threading, time, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from .live import LiveStore, listen
from .report import report

MINT_RX = re.compile(r'^[1-9A-HJ-NP-Za-km-z]{32,44}$')


def make_handler(store):
    class H(BaseHTTPRequestHandler):
        def _send(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(body)))
            self.end_headers(); self.wfile.write(body)

        def log_message(self, *a): pass   # no request logging (queries could be sensitive for users)

        def do_GET(self):
            u = urllib.parse.urlsplit(self.path); q = urllib.parse.parse_qs(u.query)
            if u.path == '/health':
                now = time.time()
                with store.lock:
                    return self._send(200, {'ok': store.last_msg is not None and now - store.last_msg < 60, 'tokens_in_memory': len(store.trades),
                                            'last_message_age_s': round(now - store.last_msg, 1) if store.last_msg else None,
                                            'gaps_last_hour': sum(1 for g in store.gaps if g > now - 3600)})
            m = re.fullmatch(r'/v1/token/([^/]+)', u.path)
            if not m: return self._send(404, {'error': 'not found'})
            mint = m.group(1)
            if not MINT_RX.match(mint): return self._send(400, {'error': 'invalid mint address'})
            age = None
            if 'age' in q:
                try: age = max(0.0, min(float(q['age'][0]), 3 * 3600))
                except ValueError: return self._send(400, {'error': 'age must be seconds'})
            creators = store.creators()
            with store.lock:
                r = report(store, mint, age=age, creators=creators)
            return self._send(404 if 'error' in r else 200, r)
    return H


def serve(store, port, host='127.0.0.1'):
    srv = ThreadingHTTPServer((host, port), make_handler(store)); threading.Thread(target=srv.serve_forever, daemon=True).start(); return srv


def main():
    a = argparse.ArgumentParser(); a.add_argument('--port', type=int, default=8080); a.add_argument('--host', default='127.0.0.1'); o = a.parse_args()
    url = os.environ.get('WS_URL') or 'wss://api.mainnet-beta.solana.com'
    store = LiveStore(); serve(store, o.port, o.host)
    print(f'API on http://{o.host}:{o.port} | listening to pump.fun on {url.split("?")[0]}', flush=True)
    asyncio.run(listen(store, url))


if __name__ == '__main__':
    main()
