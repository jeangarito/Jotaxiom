# pump.fun Launch Data for Agents

**Status (2026-11-28):** public on Solana **devnet** at `https://5.222.6.238.sslip.io` (live pump.fun data through a Solana websocket RPC). First paid call settled on devnet: [transaction](https://explorer.solana.com/tx/45V25ZhqBcWEKootfAqri7wPJTj83xX52iRz9GD65Rg1R5zqsLrGVmz3m7Mau747vdqX7mjjRAiyJ1GzwiPsBjVJ?cluster=devnet) ($0.002 test USDC, x402 `exact` scheme). Mainnet after more testing.

Try it:
```bash
curl https://5.222.6.238.sslip.io/health                 # free
curl "https://5.222.6.238.sslip.io/v1/recent?minutes=5"   # free: tokens in memory
curl "https://5.222.6.238.sslip.io/v1/stats?hours=24"    # free: Block 0 Watch (page: https://5.222.6.238.sslip.io/stats)
curl https://5.222.6.238.sslip.io/v1/survival            # free: Launch Survival, CoinGecko data (page: https://5.222.6.238.sslip.io/survival)
curl -i https://5.222.6.238.sslip.io/v1/token/<MINT>     # 402 Payment Required -> pay with x402 (devnet USDC)
python examples/demo_agent.py run --api https://5.222.6.238.sslip.io --tokens 3 --budget 0.01
```

Facts about a pump.fun token that an agent can buy per call. **No buy/sell advice**: every field is a measured fact with a note on how it was measured.

```bash
python3 -m launch_risk.report DATA.csv.gz MINT --age 300 [--fondeo fondeo.csv]
```

| Block | Facts |
|---|---|
| launch | creator, how much the creator bought and already sold, supply bought by others in the launch block (bundle), tokens the same creator launched in the last 24 h |
| creator_history | **creator track record** (since recording started, kept 30 days): earlier tokens (24 h, 7 d, total), how many migrated, reached 200 SOL in 20 min, never traded, where the creator sold 90%+ within 20 min, heavy block-0 buying; last 5 tokens |
| launch_block | **block 0**: share of supply bought in the creation slot by wallets other than the creator, total share, number of those wallets, and a bucket (none / 0-5% / 5-15% / 15%+) |
| holders | top 10 share of supply, unique buyers, share of the first 10 buyers already selling |
| activity | trades, distinct buyers and sell share in the last minute, market cap, peak, distance from peak and from the launch price |
| migration | whether and when it migrated to PumpSwap |
| early_buyer_funding | early buyers funded by the same non-exchange wallet; wallets tagged rugger/scammer (when funding data exists) |
| (free) `/v1/stats` and the `/stats` page | **Block 0 Watch**: hour by hour, share of SOL-curve launches sniped in block 0 and how often each bucket reached 200 SOL in 20 min, measured live (kept 60 days) |
| (free) `/v1/recent` | tokens created in the last minutes that the API has in memory (mint, name, symbol, age, trades) |
| context | historical base rates per block-0 bucket (see below) and which bucket this token is in |
| data_quality | recorder gaps in the window, how the creator was identified |

**Block 0, measured** (43,254 SOL-curve tokens created 2026-11-22..25, first 20 minutes, our own recorder; same pattern on each of the 4 days):

| Others bought in block 0 | Tokens | Reached 200 SOL MC | Reached 400 SOL MC | Migrated in 20 min |
|---|---|---|---|---|
| none | 21,647 | 0.9% | 0.5% | 0.6% |
| 0-5% | 5,801 | 2.5% | 0.7% | 1.0% |
| 5-15% | 7,826 | 2.9% | 0.9% | 1.3% |
| 15%+ | 7,980 | 15.4% | 6.9% | 7.7% |

About half of all launches have someone other than the creator buying in the creation block. pump.fun adds a **block0 fee from 2026-12-04**; we will re-measure after it.

**Honest note:** heavy block-0 buying goes with tokens that reach higher market caps, but in our simulations (0.5 s reaction, fees, own price impact) buying those tokens after launch still lost money on average, and no single fact turned into a profitable rule. This is a transparency tool, not a crystal ball.

Note on prices: price = virtual SOL / virtual token reserves reported after each trade (checked: 99.6% of trades match the constant-product formula). Only curves with virtual SOL = real SOL + 30 are quoted in SOL; the rest (about 2 in 3 tokens recorded on Nov 19-20) are quoted in another token or are 'mayhem' curves, and the report says so in `quote`.

## Live mode + HTTP API
```bash
pip install websockets
WS_URL=wss://api.mainnet-beta.solana.com python3 -m launch_risk.api --port 8080
curl http://127.0.0.1:8080/health
curl "http://127.0.0.1:8080/v1/token/<MINT>?age=300"
```
- Listens to the pump.fun program (`logsSubscribe`), decodes Create/Trade/Complete events (same decoder as the recorder), keeps the last 3 hours of up to 60,000 tokens in memory, ignores duplicate and failed transactions, and records disconnections as gaps.
- Live reports use the **exact creator** from the CreateEvent, plus the token name and symbol.
- The websocket URL may contain an API key: it is never printed or returned.
- Tests: `python3 -m unittest discover -s tests` (14 tests, no network, no money; x402 tests use a fake facilitator).

## Pay per call (x402)
Uses the official x402 Python SDK (Solana Foundation). Unpaid calls get **402 Payment Required** with the price, the USDC asset and the receiving address; an agent pays and retries with the `PAYMENT-SIGNATURE` header, and the facilitator verifies and settles.
```bash
pip install "x402[fastapi,svm]" websockets uvicorn
PAY_TO=<public receiving address> PRICE='$0.002' NETWORK=solana-devnet FACILITATOR_URL=<x402 facilitator for Solana> \
WS_URL=wss://api.mainnet-beta.solana.com uvicorn launch_risk.paid_api:create_app --factory --host 0.0.0.0 --port 8080
```
- `/health` and `/v1/recent` (tokens the API has in memory) are free; `/v1/token/{mint}` is paid.
- If the token has no recorded data, the API answers 404 and **the payment is not settled** (the agent is not charged).
- If the recorder missed a token's creation (connection gap), the block-0 fields are `null` with `observed: false`, never a misleading 0.
- Start on **devnet** (test USDC) and switch to `NETWORK=solana` when it works end to end.
- Only the **public** receiving address is configured. The server never holds a private key.

## Demo agent
`examples/demo_agent.py`: an agent that lists brand-new tokens for free, buys facts for the 3 most active ones with x402, and explains them in plain words. Spending is capped per call (x402 SDK spend controls) and per run (budget); a 404 is never charged.
```bash
python examples/demo_agent.py new-wallet        # throwaway devnet wallet; fund it with devnet USDC (faucet.circle.com)
python examples/demo_agent.py run --api http://<host>:8080 --tokens 3 --budget 0.01
python examples/demo_agent.py forget-wallet
```
