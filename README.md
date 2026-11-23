# Jotaxiom

**Research on Solana memecoin launches (pump.fun → PumpSwap), with an AI layer that learns which new coins are worth buying.**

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
- **Exit tuning does not fix bad entries.** Tighter or looser stop-losses, volume-based exits and pausing in slow markets all failed to turn losing entries into winners.
- **Copying "smart wallets" does not work** once survivorship bias is removed. Wallets that won yesterday do not predict today's winners.
- **What a coin looks like in the minute before the buy matters**: thin activity, few distinct buyers, or buying at the local top all lead to worse outcomes.
- **Runners pay for everything.** Selling 100% early misses the rare coin that goes 10–20x, so the bot now keeps a small part of each winner running.

## What's next: the AI layer
Score each new coin using:
- dev history (how many coins the same creator launched recently);
- bundles and holder concentration;
- early-buyer behavior;
- narrative and social signals: recycled names, dev-posted tweets, trending themes.

The model will run in shadow first, with a criterion fixed in advance, and only go live if it beats the current rules.

## Status
- Paper trading only.
- Built and operated by one person, with an AI assistant.

---
Author: [@Jinox51](https://x.com/Jinox51)
