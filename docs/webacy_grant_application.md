# Webacy × Superteam Earn grant: application draft (Jotaxiom)

> Draft to copy into the form. Each section answers a likely field; trim to the form's limits.
> Everything below is checkable in the public repo and live pages. No user numbers are claimed that we do not have.

---

## Project name
**Jotaxiom**: Solana launch data and risk signals for traders and AI agents

## Links
- Live API (HTTPS): https://5.222.6.238.sslip.io
- Live research page: https://5.222.6.238.sslip.io/survival (JSON: `/v1/survival`)
- Block 0 Watch: https://5.222.6.238.sslip.io/stats
- Code: https://github.com/jeangarito/Jotaxiom
- X: https://x.com/Jinox51

## One-liner
We record every pump.fun launch on Solana (35M+ trades, 300k+ tokens) and sell per-call launch facts to AI agents through x402. We want to add Webacy risk scores next to our own on-chain data, and publish how well each one predicts which launches die.

## What we have today
- **Our own Solana recorder** that decodes every Create, Trade and Migration event of the pump.fun program, with exact slots. Over 35M trades and 300k tokens so far.
- **Launch Data API for agents (x402):** per-token facts (creator track record, block-0 buying, holders, activity, migration) that an agent pays for per call in USDC, with no account. It runs on devnet for now.
- **Public, free research pages that update every day:**
  - *Launch Survival*: launches sniped 15%+ in block 0 are **4–5x less likely** to still trade $1,000/day on day 7 after migrating to PumpSwap (about 1.8% vs 7.8%, two-proportion z test, |z| = 7–20).
  - *Block Shift Watch*: tracks whether snipers moved from block 0 to block 1 after pump.fun's Dec 4 block-0 fee.
- 42 tests that run with no network and no keys, and a reproducible sample dataset.

## What we will build with Webacy
1. **Webacy risk in the paid token endpoint (`/v1/token`).** For each Solana token, add a `webacy` block with:
   - **Holder Analysis**: sniping and bundling of early holders,
   - **Contract Risk**: risk score and flags for the mint,
   - **Threat Risks**: flags on the creator wallet (sanctioned, malicious, spam/sybil).

   An agent then gets our on-chain facts and Webacy's risk view in one paid call, before it decides to swap.
2. **Public benchmark: Webacy vs on-chain ground truth.** We already know, for every launch, exactly who bought in block 0 and whether the token was still trading on day 1, 3, 7, 14 and 30. We will publish a free page and JSON showing:
   - how often Webacy's sniping and bundling flags agree with our block-0 measurement,
   - survival rates by Webacy risk level, next to our block-0 buckets.

   This gives Webacy an independent, reproducible check of its Solana holder analysis on thousands of real launches, with honest notes (correlation, not cause; significance tests; minimum sample sizes), like our current pages.
3. **Risk gate in our copy-trading bot (paper mode).** Before the bot copies a leader's buy, it checks the token (Contract Risk, Holder Analysis) and the leader wallet (Threat Risks). We will report how many simulated losses the gate would have avoided.

## Already built (code done and tested, waiting for an API key and live data)
All three integrations below are written and tested, without network access or a key. What is left is real data, and the credits are for that.
1. **`webacy` block in `/v1/token`:** a Webacy client for `GET /trading-lite/{mint}?chain=sol`. It caches each token's result, paces calls to the plan's limits, retries only on 429/5xx and stops once the monthly quota is used up. A slow or failing Webacy call never breaks the paid response and never delays it by more than 3 s ([`launch_risk/webacy.py`](https://github.com/jeangarito/Jotaxiom/blob/main/launch_data/launch_risk/webacy.py)).
2. **Benchmark page:** free `/webacy` + `/v1/webacy`, built from a seeded sample that takes the same number of tokens from each block-0 bucket. It shows the agreement matrix (our block-0 bucket vs Webacy's sniper share), heavy-sniping recall and precision, and day-7 survival of flagged vs other tokens, with z tests and a minimum sample size before any claim. Planned to update daily from our survival job ([`launch_risk/webacy_bench.py`](https://github.com/jeangarito/Jotaxiom/blob/main/launch_data/launch_risk/webacy_bench.py)).
3. **Risk gate in the copy-trading bot:** it runs in parallel with the bot's on-chain checks before each copied buy. It starts in **shadow mode**: it records on each paper position what Webacy would have blocked, and a report compares flagged positions with clean ones, including how much SOL the gate would have saved. It only starts blocking (`enforce`) if the numbers justify it.

25 new tests across both repos, all without network access.

Webacy also sells calls through x402, and so do we. An agent that pays for our facts already speaks the same protocol, which makes a Webacy + Jotaxiom pre-trade check a natural fit for agents.

## Which Webacy APIs
**Trading Lite** for Solana (`/trading-lite`: snipers, bundlers, top holders, dev holding, mint/freeze authority) from day one; **Holder Analysis** (`/holder-analysis`, invite-only, requested) for the benchmark's block-by-block view; **Threat Risks** (`/addresses`) for creator and leader wallets. Later, if useful: Transaction Risks, for a pre-swap check in the agent demo.

## Why this yields results quickly
- The data pipeline, API server, payments and public pages already run in production. Webacy becomes one more enrichment step in an existing, tested flow.
- We already call an external API at scale with resumable jobs, call budgets, retries and rate-limit pacing (CoinGecko: ~36k calls in the first run, 15k/day cap). The same pattern applies to Webacy calls.
- Calls stay economical: we fetch each migrated token once, plus on demand when an agent queries a token through the paid API, and we cache results.

## Timeline (within the 3-month window)
| When | Deliverable |
|---|---|
| Week 1 | API key in production: `webacy` block live in `/v1/token`, the bot's shadow gate on, first benchmark sample fetched |
| Week 2–4 | Benchmark page public and updated daily; sample grows until each side has enough tokens with a complete day 7 |
| Week 4–6 | Shadow report from the bot (flagged vs clean positions, SOL saved), then a decision on `enforce` |
| Week 6–8 | Write-up + X thread with the results, whatever they show; Holder Analysis added if access is granted |
| Every 2 weeks | Short update to Webacy on integration status (as required) |

## Co-marketing we can offer
- "Risk data by Webacy" attribution with a link on the API responses and the benchmark page.
- A write-up and an X thread with the benchmark results.

## Team
Solo builder ([@Jinox51](https://x.com/Jinox51)) working with an AI coding assistant. Everything shipped so far is public in the repo, including the Launch Survival study built Dec 1–4, 2026 for the CoinGecko × Superteam "Long Tail" hackathon.

## Honest notes
- The bot runs in **paper mode** (no real funds), and the x402 API is on **devnet** for now. Moving the API to mainnet payments is on our roadmap.
- We will publish benchmark results whether they favor the flags or not. That is what makes the benchmark worth reading.
