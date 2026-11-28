# Jotaxiom

**Research on Solana memecoin launches (pump.fun → PumpSwap), and pay-per-call launch data for AI agents.**

Jotaxiom is a personal research project. Everything runs in **paper mode**: no real money and no wallet connected. The goal is to measure ideas with real on-chain data before risking anything.

## What it does

### 1. On-chain recorder
A small always-on service listens to the pump.fun program on Solana and saves every event:
- token creations (name, symbol, creator, metadata);
- every buy and sell, with wallet, size and bonding-curve reserves;
- migrations to PumpSwap and the pool prices after them;
- social links from token metadata (X, Telegram, website).

So far: **35M+ trades** and **300k+ tokens** recorded.

### 2. Paper-trading bot
A bot watches new coins in real time, applies entry filters (dev holdings, bundles, holder concentration, buy pressure, volume, anti-rug checks) and simulates buys and sells with realistic fees and slippage. Several "profiles" run side by side, so different rule sets can be compared on the same market.

### 3. Measuring before changing
Every new idea is tested first in **shadow mode**: the bot keeps trading with its current rules, and a report shows what the new rule *would* have done on the same trades. A rule is only switched on once it holds up in both halves of the data.

## What the data has taught so far
- **Exit tuning does not fix bad entries.** Tighter or looser stop-losses (5% to 70%), take-profit at 2x, trailing exits, scaling out and a "moonbag" all failed to turn losing entries into winners.
- **Copying "smart wallets" does not work** once survivorship bias is removed. Some wallets really are consistently early, but following them even 0.5 s later does not pay in every period.
- **Speed is the edge.** On 43,254 tokens (Nov 22-25), simulated buys with a 0.5 s reaction lost money at every entry level; the gains go to wallets that buy in the very first block.
- **Block 0 matters.** Tokens where other wallets bought 15%+ of the supply in the creation block reached ~$14k market cap about 15x more often than tokens with no block-0 buying, on each of the 4 days. pump.fun adds a block0 fee on 2026-12-04; we will measure the change.
- **Runners pay for everything**, but the facts a bot sees at entry do not tell which ones they will be.

The paper-trading bot is paused while we look for an edge that holds in both halves of the data.

## Launch Data API for agents (x402)
The research became a product: facts about any new pump.fun token (creator, block-0 buying, holders, activity, migration, data quality) that an AI agent can buy per call with USDC through **x402**, with no account or API key. See [`launch_data/`](launch_data/).

## Status
- Paper trading only (bot paused).
- Launch Data API: public on devnet (`http://5.222.6.238:8080`), pay-per-call with x402.
- Built and operated by one person, with an AI assistant.

---
Author: [@Jinox51](https://x.com/Jinox51)
