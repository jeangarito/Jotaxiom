#!/usr/bin/env python3
"""Demo agent: discovers brand-new pump.fun tokens (free), buys launch facts for the most active ones with x402 (USDC),
and explains them in plain words. Spending is capped twice: per call (x402 SDK spend controls) and per run (budget).

  python demo_agent.py new-wallet                      # creates a throwaway DEVNET wallet, prints only its public address
  python demo_agent.py run [--api URL] [--tokens 3] [--budget 0.01]
  python demo_agent.py forget-wallet                   # deletes the throwaway wallet

The wallet file holds a private key: it never leaves this machine, is never printed, and is meant for devnet test USDC only."""
import argparse, asyncio, base64, json, os, sys

WALLET = os.path.expanduser(os.environ.get('DEMO_WALLET', '~/demo-agent/wallet.json'))
EXPLORER = 'https://explorer.solana.com/tx/{sig}?cluster=devnet'


def money(x): return f'${x:.3f}'


def summarize(r):
    """Plain-language lines from one /v1/token report. Facts only; no buy/sell advice."""
    out = [f"{r.get('name') or '?'} ({r.get('symbol') or '?'})  {r['mint']}  age {r.get('age_minutes')} min"]
    L = r.get('launch') or {}; B = r.get('launch_block') or {}; H = r.get('holders') or {}; A = r.get('activity') or {}
    ctx = (r.get('context') or {}).get('block0_base_rates') or {}
    if L.get('creator_buy_pct_supply') is not None:
        sold = L.get('creator_sold_fraction')
        out.append(f"  creator bought {L['creator_buy_pct_supply']}% of supply" + (f", already sold {round(100 * sold)}% of it" if sold else ", has not sold"))
    if B.get('observed'):
        b = B.get('bucket'); C = r.get('context') or {}
        rate = (ctx.get(b) or {}).get('reached_200_sol_mc_pct') if C.get('applies', r.get('quote') == 'SOL') else None
        out.append(f"  block 0: other wallets bought {B['others_pct_supply']}% ({B['other_buyers']} wallets) -> bucket {b}"
                   + (f"; historically {rate}% of such tokens reached 200 SOL market cap" if rate is not None
                      else ("; historical rates do not apply (not a SOL-quoted curve)" if r.get('quote') != 'SOL' else '')))
    else:
        out.append('  block 0: not observed (the recorder missed the creation), unknown')
    CH = r.get('creator_history')
    if CH is not None:
        if CH.get('previous_tokens'):
            out.append(f"  creator track record: {CH['previous_tokens']} earlier tokens ({CH.get('previous_tokens_24h')} in 24h), {CH.get('migrated')} migrated, "
                       f"{CH.get('creator_sold_90pct_in_20m')} where the creator sold 90%+ in 20 min, {CH.get('never_traded')} never traded")
        else:
            out.append(f"  creator track record: no earlier tokens seen since {CH.get('recorded_since_utc')}")
    if H: out.append(f"  holders: top 10 hold {H.get('top10_pct_supply')}%, {H.get('unique_buyers')} buyers, first 10 buyers already selling: {round(100 * (H.get('first10_buyers_already_selling') or 0))}%")
    sol = (r.get('quote') or 'SOL') == 'SOL'
    if not sol: out.append('  note: this curve is not quoted in SOL (other token or mayhem curve)')
    if A: out.append(f"  activity: {A.get('trades')} trades, {A.get('buyers_last_minute')} buyers in the last minute, market cap {A.get('market_cap_sol')} {'SOL' if sol else '(curve units, not SOL)'}, {A.get('from_peak_pct')}% from peak")
    return out


def pick(recent, n, min_trades, prefer_sol=True):
    """Most active brand-new tokens first; SOL-quoted curves first when prefer_sol (their base rates apply)."""
    c = [t for t in recent if (t.get('trades') or 0) >= min_trades]
    return sorted(c, key=lambda t: ((not t.get('sol_curve', True)) if prefer_sol else False, -(t.get('trades') or 0)))[:n]


def settled(headers):
    """(success, signature) from the x402 payment-response header, if any."""
    for k, v in headers.items():
        if k.lower() in ('payment-response', 'x-payment-response'):
            try:
                j = json.loads(base64.b64decode(v)); return bool(j.get('success')), j.get('transaction')
            except Exception: return False, None
    return False, None


async def run(api, n, budget, max_per_call, min_trades, http_free, http_paid, log=print, prefer_sol=True):
    h = (await http_free.get(f'{api}/health')).json()
    price = float(str(h.get('price_per_call', '$0')).lstrip('$'))
    log(f"API {api}: price {money(price)} per call on {h.get('network')}, budget {money(budget)}, max per call {money(max_per_call)}")
    if price > max_per_call: log('price is above my per-call limit: stopping'); return 0.0, []
    recent = (await http_free.get(f'{api}/v1/recent', params={'minutes': 5, 'limit': 200})).json()['tokens']
    chosen = pick(recent, n, min_trades, prefer_sol)
    log(f'{len(recent)} new tokens in the last 5 min (free list); buying facts for the {len(chosen)} most active' + (' (SOL-quoted curves first)' if prefer_sol else ''))
    spent, sigs = 0.0, []
    for t in chosen:
        if spent + price > budget + 1e-12: log('budget reached: stopping'); break
        r = await http_paid.get(f"{api}/v1/token/{t['mint']}")
        ok, sig = settled(r.headers)
        if r.status_code == 200:
            if ok: spent += price; sigs.append(sig)
            log(''); [log(x) for x in summarize(r.json())]
            if sig: log('  paid: ' + EXPLORER.format(sig=sig))
        else:
            log(f"  {t['mint']}: HTTP {r.status_code} (not charged)")
    log(f'\nspent {money(spent)} of {money(budget)} on {len(sigs)} paid calls')
    return spent, sigs


def main(argv=None):
    a = argparse.ArgumentParser(); a.add_argument('cmd', choices=('new-wallet', 'run', 'forget-wallet'))
    a.add_argument('--api', default='http://localhost:8080'); a.add_argument('--tokens', type=int, default=3)
    a.add_argument('--budget', type=float, default=0.01); a.add_argument('--max-per-call', type=float, default=0.005)
    a.add_argument('--min-trades', type=int, default=20); a.add_argument('--any-curve', action='store_true', help='do not prefer SOL-quoted curves'); a.add_argument('--rpc', default='https://api.devnet.solana.com')
    o = a.parse_args(argv)
    if o.cmd == 'new-wallet':
        from solders.keypair import Keypair
        if os.path.exists(WALLET): sys.exit('a wallet already exists; run forget-wallet first')
        os.makedirs(os.path.dirname(WALLET), mode=0o700, exist_ok=True); kp = Keypair()
        with os.fdopen(os.open(WALLET, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as f: json.dump(list(bytes(kp)), f)
        print('throwaway DEVNET wallet created. Public address (fund it with devnet USDC at faucet.circle.com):', kp.pubkey()); return
    if o.cmd == 'forget-wallet':
        if os.path.exists(WALLET):
            with open(WALLET, 'r+b') as f: f.write(b'0' * os.path.getsize(WALLET)); f.flush(); os.fsync(f.fileno())
            os.remove(WALLET)
        print('wallet deleted:', not os.path.exists(WALLET)); return
    import httpx
    from solders.keypair import Keypair
    from x402 import x402Client
    from x402.http.clients import wrapHttpxWithPayment
    from x402.mechanisms.svm.exact import ExactSvmClientScheme
    from x402.mechanisms.svm.signers import KeypairSigner
    from x402.mechanisms.svm.constants import SOLANA_DEVNET_CAIP2
    if not os.path.exists(WALLET): sys.exit('no wallet: run new-wallet first')
    kp = Keypair.from_bytes(bytes(json.load(open(WALLET))))
    c = x402Client(); c.register(SOLANA_DEVNET_CAIP2, ExactSvmClientScheme(signer=KeypairSigner(kp), rpc_url=o.rpc))
    c.set_spend_controls({'max_amount_per_payment': f'${o.max_per_call}'})   # SDK refuses any single payment above this
    async def go():
        async with httpx.AsyncClient(timeout=30) as free, wrapHttpxWithPayment(c, timeout=60) as paid:
            await run(o.api, o.tokens, o.budget, o.max_per_call, o.min_trades, free, paid, prefer_sol=not o.any_curve)
    asyncio.run(go())


if __name__ == '__main__':
    main()
