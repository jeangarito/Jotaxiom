"""pump.fun program events (Anchor 'Program data:' log lines) -> dicts. Same decoding as the Jotaxiom recorder, which has
parsed 35M+ trades with it. Standard library only."""
import base64, hashlib, struct

PUMP_PROGRAM = '6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P'
_ALF = '123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz'


def b58(b):
    n = int.from_bytes(b, 'big'); s = ''
    while n:
        n, r = divmod(n, 58); s = _ALF[r] + s
    return '1' * (len(b) - len(b.lstrip(b'\0'))) + s


def _disc(name): return hashlib.sha256(('event:' + name).encode()).digest()[:8]
D_TRADE, D_CREATE, D_COMPLETE = _disc('TradeEvent'), _disc('CreateEvent'), _disc('CompleteEvent')


def _str(d, o):
    n = struct.unpack_from('<I', d, o)[0]; o += 4
    if n > 2000: raise ValueError('string too long')
    return d[o:o + n].decode('utf-8', 'replace'), o + n


def parse_trade(d):
    if len(d) < 121: return None
    sol, tok = struct.unpack_from('<QQ', d, 32); ts, = struct.unpack_from('<q', d, 81); vs, vt, rs, rt = struct.unpack_from('<QQQQ', d, 89)
    r = {'mint': b58(d[0:32]), 'sol': sol / 1e9, 'tokens': tok / 1e6, 'side': 'buy' if d[48] else 'sell', 'wallet': b58(d[49:81]),
         'ts': ts, 'vsol': vs / 1e9, 'vtok': vt / 1e6, 'rsol': rs / 1e9, 'rtok': rt / 1e6}
    if len(d) >= 201:     # newer layout: fee_recipient, fee_basis_points, fee, then the coin's creator
        r['creator'] = b58(d[169:201])
    if len(d) >= 255:     # ... creator fees, volume tracking, ix_name (string), then mayhem_mode
        try:
            n = struct.unpack_from('<I', d, 250)[0]
            if n <= 64 and len(d) > 254 + n: r['mayhem'] = bool(d[254 + n])
        except struct.error:
            pass
    return r


def parse_create(d):
    name, o = _str(d, 0); sym, o = _str(d, o); uri, o = _str(d, o)
    if len(d) < o + 96: return None
    r = {'name': name[:60], 'symbol': sym[:20], 'uri': uri[:300], 'mint': b58(d[o:o + 32]), 'curve': b58(d[o + 32:o + 64]), 'user': b58(d[o + 64:o + 96])}
    o += 96; r['creator'] = b58(d[o:o + 32]) if len(d) >= o + 32 else r['user']
    # then timestamp (8), 4 reserves (32), token_program (32), is_mayhem_mode (pump.fun's own agent trades the coin)
    if len(d) >= o + 32 + 72 + 1: r['mayhem'] = bool(d[o + 32 + 72])
    return r


def parse_complete(d):
    return {'user': b58(d[0:32]), 'mint': b58(d[32:64])} if len(d) >= 64 else None


def events_from_logs(logs):
    out = []
    for line in logs or ():
        if not isinstance(line, str) or not line.startswith('Program data: '): continue
        try: raw = base64.b64decode(line[14:])
        except Exception: continue
        if len(raw) < 8: continue
        d, body = raw[:8], raw[8:]
        try:
            e = parse_trade(body) if d == D_TRADE else parse_create(body) if d == D_CREATE else parse_complete(body) if d == D_COMPLETE else None
            if e: out.append(({D_TRADE: 'T', D_CREATE: 'C', D_COMPLETE: 'M'}[d], e))
        except Exception: continue
    return out
