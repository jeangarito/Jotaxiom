"""Measure a Solana WebSocket endpoint for the pump.fun feed without touching the running app: one logsSubscribe on the
pump.fun program for N minutes, counting messages, launches seen and disconnections. Prints the URL without its query
(API keys stay out of the output).

    python -m launch_risk.wsprobe "wss://..." --minutes 30"""
import argparse, asyncio, json, time
from .events import PUMP_PROGRAM, events_from_logs


async def probe(url, minutes):
    import websockets
    name = url.split('?')[0]; end = time.time() + minutes * 60
    msgs = creates = drops = 0
    while time.time() < end:
        try:
            async with websockets.connect(url, max_size=None, ping_interval=20, ping_timeout=30, open_timeout=20) as ws:
                await ws.send(json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'logsSubscribe',
                                          'params': [{'mentions': [PUMP_PROGRAM]}, {'commitment': 'confirmed'}]}))
                while time.time() < end:
                    raw = await asyncio.wait_for(ws.recv(), 20)
                    msg = json.loads(raw)
                    if msg.get('method') == 'logsNotification':
                        msgs += 1
                        val = ((msg.get('params') or {}).get('result') or {}).get('value') or {}
                        creates += sum(1 for k, _e in events_from_logs(val.get('logs')) if k == 'C')
        except Exception as e:
            drops += 1; print(f'{time.strftime("%H:%M:%S")} dropped: {type(e).__name__}', flush=True)
            await asyncio.sleep(1)
    print(f'endpoint {name} | {minutes:g} min | messages {msgs} | launches seen {creates} | disconnections {drops} '
          f'| launches per min {creates / minutes:.1f}', flush=True)


def main():
    a = argparse.ArgumentParser(); a.add_argument('url'); a.add_argument('--minutes', type=float, default=30)
    o = a.parse_args(); asyncio.run(probe(o.url, o.minutes))


if __name__ == '__main__':
    main()
