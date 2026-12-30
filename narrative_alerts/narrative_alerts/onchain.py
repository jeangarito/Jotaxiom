"""On-chain reads for tokens whose launch the live feed did not see (a websocket disconnection or a service restart): name, ticker
and metadata link from the Token-2022 mint account, the launch time from the mint's oldest signature, and the real holders
(top 10 and creator), since the trades before we joined are missing. Standard JSON-RPC; every failure returns None."""
import asyncio, logging
import httpx

log = logging.getLogger('onchain')
SUPPLY_TOKENS = 1_000_000_000          # pump.fun: 1B tokens, 6 decimals
CURVE_RESERVED = 206_900_000           # tokens the bonding curve keeps for the migration, on top of real_token_reserves


async def rpc(client: httpx.AsyncClient, url: str, method: str, params: list, timeout=10.0):
    for attempt in range(2):          # one retry on rate limits (the public RPC limits heavy calls such as getTokenLargestAccounts)
        try:
            r = await client.post(url, json={'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}, timeout=timeout)
            j = r.json()
        except (httpx.HTTPError, ValueError):
            return None
        if isinstance(j, dict) and 'error' not in j:
            return j.get('result')
        if attempt == 0 and (r.status_code == 429 or ((j or {}).get('error') or {}).get('code') == 429):
            await asyncio.sleep(1.5); continue
        log.debug('%s failed: %s', method, (j or {}).get('error'))
        return None


async def token_metadata(client, url, mint) -> dict | None:
    """name / symbol / uri from the Token-2022 metadata extension (pump.fun create_v2). None for older SPL tokens."""
    v = ((await rpc(client, url, 'getAccountInfo', [mint, {'encoding': 'jsonParsed', 'commitment': 'confirmed'}])) or {}).get('value') or {}
    info = ((v.get('data') or {}).get('parsed') or {}).get('info') if isinstance(v.get('data'), dict) else None
    for e in (info or {}).get('extensions') or []:
        if isinstance(e, dict) and e.get('extension') == 'tokenMetadata':
            st = e.get('state') or {}
            if st.get('uri') or st.get('name'):
                return {'name': (st.get('name') or '')[:60], 'symbol': (st.get('symbol') or '')[:20], 'uri': (st.get('uri') or '')[:300]}
    return None


async def mint_decimals(client, url, mint) -> int | None:
    v = ((await rpc(client, url, 'getAccountInfo', [mint, {'encoding': 'jsonParsed', 'commitment': 'confirmed'}])) or {}).get('value') or {}
    info = ((v.get('data') or {}).get('parsed') or {}).get('info') if isinstance(v.get('data'), dict) else None
    d = (info or {}).get('decimals')
    return d if isinstance(d, int) and 0 <= d <= 18 else None


async def launch_backfill(client, sig_url, tx_url, mint, until_t, max_pages=5, max_txs=300, workers=3):
    """The mint's transactions from its launch up to until_t (the first trade the live feed saw), read from the chain, to fill
    the gap a websocket disconnection left: the CreateEvent, the creator's buy, block-0 snipes, an early dump.
    Returns (txs, oldest_t, exact): txs oldest first as {'signature', 'slot', 't', 'logs'}, or None when the launch is out of
    reach (more than max_pages x 1000 signatures) or the gap holds more than max_txs transactions (a restart, not a short drop).
    Signatures from sig_url, transactions from tx_url (one getTransaction each, a few per second)."""
    sigs, before, exact = [], None, False
    for _ in range(max_pages):
        p = {'limit': 1000, 'commitment': 'confirmed', **({'before': before} if before else {})}
        page = await rpc(client, sig_url, 'getSignaturesForAddress', [mint, p], timeout=15.0)
        if page is None:
            break
        sigs += page
        if len(page) < 1000:
            exact = True; break
        before = page[-1].get('signature')
    times = [x.get('blockTime') for x in sigs if x.get('blockTime')]
    oldest = min(times) if times else None
    if not exact:
        return None, oldest, False
    gap = [x for x in reversed(sigs) if x.get('err') is None and x.get('blockTime') and x['blockTime'] <= until_t + 1]
    if not gap or len(gap) > max_txs:
        return None, oldest, True
    sem = asyncio.Semaphore(workers)

    async def one(x):
        async with sem:
            tx = await rpc(client, tx_url, 'getTransaction', [x['signature'], {'encoding': 'json', 'maxSupportedTransactionVersion': 1,
                                                                              'commitment': 'confirmed'}], timeout=15.0)
            await asyncio.sleep(0.3)
        logs = ((tx or {}).get('meta') or {}).get('logMessages')
        if not tx or ((tx.get('meta') or {}).get('err') is not None) or not logs:
            return None
        return {'signature': x['signature'], 'slot': tx.get('slot') or x.get('slot'), 't': float(tx.get('blockTime') or x['blockTime']),
                'logs': logs}

    got = await asyncio.gather(*(one(x) for x in gap))
    if got and got[0] is None:          # the launch transaction itself could not be read: the gap stays open
        return None, oldest, True
    return [g for g in got if g], oldest, True


def as_notification(tx: dict) -> dict:
    """A transaction from launch_backfill in the shape of a live logsNotification (LiveStore.on_notification)."""
    return {'method': 'logsNotification', 'params': {'context': {'slot': tx['slot']}, 'result': {
        'context': {'slot': tx['slot']}, 'value': {'signature': tx['signature'], 'err': None, 'logs': tx['logs']}}}}


async def first_seen_time(client, url, mint, max_pages=5) -> tuple[float | None, bool]:
    """(time of the oldest signature on the mint, exact?). Pages back up to max_pages x 1000 transactions: exact when it reaches
    the first one, otherwise the oldest found (the token is at least that old)."""
    oldest, before = None, None
    for _ in range(max_pages):
        p = {'limit': 1000, 'commitment': 'confirmed', **({'before': before} if before else {})}
        sigs = await rpc(client, url, 'getSignaturesForAddress', [mint, p], timeout=15.0)
        if sigs is None:
            return oldest, False
        times = [s.get('blockTime') for s in sigs if s.get('blockTime')]
        if times:
            oldest = min(times + ([oldest] if oldest else []))
        if len(sigs) < 1000:
            return oldest, True
        before = sigs[-1].get('signature')
    return oldest, False


PUMP_PROGRAM = '6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P'


async def _is_curve_account(client, url, address) -> bool:
    if not address:
        return False
    acct = ((await rpc(client, url, 'getAccountInfo', [address, {'encoding': 'jsonParsed', 'commitment': 'confirmed'}])) or {}).get('value')
    owner = (((acct or {}).get('data') or {}).get('parsed') or {}).get('info', {}).get('owner')
    if not owner:
        return False
    o = ((await rpc(client, url, 'getAccountInfo', [owner, {'encoding': 'base64', 'commitment': 'confirmed'}])) or {}).get('value')
    return (o or {}).get('owner') == PUMP_PROGRAM


async def holders(client, url, mint, creator, curve_tokens) -> dict:
    """Real holder concentration: top 10 token accounts without the bonding curve's, and what the creator holds."""
    largest = ((await rpc(client, url, 'getTokenLargestAccounts', [mint, {'commitment': 'confirmed'}])) or {}).get('value')
    if not largest:
        return {'ok': None}
    amounts = sorted((float(a.get('uiAmount') or 0) for a in largest), reverse=True)
    curve = curve_tokens + CURVE_RESERVED if curve_tokens is not None else None
    # drop the curve's own account: the one whose balance matches real_token_reserves + the reserved part (never a whale's)
    i = next((k for k, x in enumerate(amounts) if curve is not None and abs(x - curve) <= max(0.005 * curve, 50_000)), None)
    if i is None and curve is None and amounts and amounts[0] >= CURVE_RESERVED:
        i = 0
    if i is None and largest and float(largest[0].get('uiAmount') or 0) >= CURVE_RESERVED:
        # no balance matched our curve estimate (the feed misses some trades, so the last price can be a few trades old):
        # ask the chain whose account the largest one is. The curve's token account belongs to the bonding curve, an account of
        # the pump.fun program; counting it as a holder made healthy coins read top 10 = 80% and get blocked (Dec 30, $AllBurn)
        top = max(largest, key=lambda a: float(a.get('uiAmount') or 0))
        if await _is_curve_account(client, url, top.get('address')):
            i = 0
    if i is not None:
        amounts = amounts[:i] + amounts[i + 1:]
    out = {'ok': True, 'top10_pct': round(100 * sum(amounts[:10]) / SUPPLY_TOKENS, 2), 'dev_hold_pct': None}
    if creator:
        accts = ((await rpc(client, url, 'getTokenAccountsByOwner', [creator, {'mint': mint}, {'encoding': 'jsonParsed'}])) or {}).get('value')
        if accts is not None:
            bal = sum(float((((a.get('account') or {}).get('data') or {}).get('parsed') or {}).get('info', {}).get('tokenAmount', {}).get('uiAmount') or 0)
                      for a in accts)
            out['dev_hold_pct'] = round(100 * bal / SUPPLY_TOKENS, 2)
    return out
