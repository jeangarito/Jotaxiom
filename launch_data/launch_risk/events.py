"""pump.fun program events (Anchor 'Program data:' log lines) -> dicts. Same decoding as the Jotaxiom recorder, which has
parsed 35M+ trades with it. Standard library only."""
import base64, hashlib, struct

PUMP_PROGRAM = '6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P'
WSOL = 'So11111111111111111111111111111111111111112'
SOL_QUOTES = {WSOL, '1' * 32}     # wrapped SOL, or an empty pubkey (older events)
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
            if n <= 64 and len(d) > 254 + n:
                o = 254 + n; r['mayhem'] = bool(d[o]); o += 1
                # then cashback bps/amount, buyback bps/amount (4 x u64), shareholders (vec of 32-byte address + u16), and the quote:
                # coins can be paired with SOL, USDC or another token. For those, sol_amount / virtual_sol_reserves are 0 and the
                # amounts are in the quote mint's base units (decimals not in the event).
                o += 32; k = struct.unpack_from('<I', d, o)[0]; o += 4
                if k <= 64 and len(d) >= o + 34 * k + 56:
                    o += 34 * k; q = b58(d[o:o + 32]); qa, vq, rq = struct.unpack_from('<QQQ', d, o + 32)
                    if q not in SOL_QUOTES:
                        r.update(quote_mint=q, quote_raw=qa, vquote_raw=vq, rquote_raw=rq)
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
    if len(d) >= o + 32 + 72 + 2 + 32:     # is_cashback_enabled, then quote_mint (SOL, USDC or another token)
        q = b58(d[o + 32 + 74:o + 32 + 106])
        if q not in SOL_QUOTES: r['quote_mint'] = q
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


# ---------- Raydium LaunchLab (used by Stonk.fun and other launchpads; each launchpad has its own platform_config account) ----------
LAUNCHLAB_PROGRAM = 'LanMV9sAd7wArD4vJFi2qDdfnVhFxYSUg6eADduJ3uj'
STONK_PLATFORM = '6BwHHDg3u1854jC8PDLXvR4spTcLNaoBxLJNGC4nTESt'      # platform_config of stonkfun.xyz (its name/web fields say so)
LL_CREATE = bytes([151, 215, 226, 9, 118, 161, 115, 174])             # PoolCreateEvent
LL_TRADE = bytes([189, 219, 127, 211, 78, 230, 97, 238])              # TradeEvent (same name as pump.fun's: tell them apart by program)
LL_POOL_STATE = bytes([247, 237, 227, 245, 215, 195, 222, 70])


def ll_parse_create(d):
    """PoolCreateEvent body: pool_state, creator, global config, mint params (decimals, name, symbol, uri), curve params.
    The mint itself is not in the event (only the pool): it comes from the pool account."""
    if len(d) < 97: return None
    r = {'pool': b58(d[0:32]), 'creator': b58(d[32:64]), 'decimals': d[96]}
    o = 97; r['name'], o = _str(d, o); r['symbol'], o = _str(d, o); r['uri'], o = _str(d, o)
    r['name'], r['symbol'], r['uri'] = r['name'][:60], r['symbol'][:20], r['uri'][:300]
    if len(d) > o:
        r['curve'] = d[o]       # 0 constant product (the one priced here), 1 fixed, 2 linear
        if d[o] == 0 and len(d) >= o + 25:
            r['supply'], r['total_base_sell'], r['raise'] = struct.unpack_from('<QQQ', d, o + 1)
    return r


def ll_parse_trade(d):
    if len(d) < 32 + 13 * 8 + 3: return None
    v = struct.unpack_from('<13Q', d, 32)
    keys = ('total_base_sell', 'virtual_base', 'virtual_quote', 'real_base_before', 'real_quote_before', 'real_base_after',
            'real_quote_after', 'amount_in', 'amount_out', 'protocol_fee', 'platform_fee', 'creator_fee', 'share_fee')
    r = dict(zip(keys, v)); r['pool'] = b58(d[0:32])
    o = 32 + 104; r['side'] = 'buy' if d[o] == 0 else 'sell'; r['status'] = d[o + 1]   # status 0 = on the curve, 1/2 = migrating/migrated
    return r


def launchlab_events_from_logs(logs):
    """('C', create) / ('T', trade) events emitted by the LaunchLab program itself. A transaction can also touch pump.fun, whose
    TradeEvent has the same discriminator, so the emitting program is tracked through the invoke/success lines."""
    out, stack = [], []
    for line in logs or ():
        if not isinstance(line, str): continue
        if line.startswith('Program ') and ' invoke [' in line:
            stack.append(line.split(' ')[1]); continue
        if line.startswith('Program ') and (line.endswith(' success') or ' failed' in line):
            if stack: stack.pop()
            continue
        if not line.startswith('Program data: ') or not stack or stack[-1] != LAUNCHLAB_PROGRAM: continue
        try: raw = base64.b64decode(line[14:])
        except Exception: continue
        try:
            if raw[:8] == LL_CREATE:
                e = ll_parse_create(raw[8:]); e and out.append(('C', e))
            elif raw[:8] == LL_TRADE:
                e = ll_parse_trade(raw[8:]); e and out.append(('T', e))
        except Exception: continue
    return out


def ll_parse_pool(data):
    """PoolState account -> mint, quote mint, decimals, curve numbers, platform, creator."""
    if len(data) < 8 + 101 + 40 + 7 * 32 or data[:8] != LL_POOL_STATE: return None
    d = data[8:]
    r = {'status': d[9], 'base_decimals': d[10], 'quote_decimals': d[11]}
    (r['supply'], r['total_base_sell'], r['virtual_base'], r['virtual_quote'], r['real_base'], r['real_quote'],
     r['raise']) = struct.unpack_from('<7Q', d, 13)
    o = 13 + 80 + 40
    for k in ('global_config', 'platform_config', 'mint', 'quote_mint', 'base_vault', 'quote_vault', 'creator'):
        r[k] = b58(d[o:o + 32]); o += 32
    return r
