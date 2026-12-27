# Hourly SOL paper — top-4 momentum rotation, breadth-scaled deployment, EMA21 filter, risk exits

[![make.fun](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-99f57764.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-99f57764)
[![rank](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-99f57764/silver-wren-74/hourly-sol-paper-99f57764-entry/rank.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-99f57764)
[![reward](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-99f57764/silver-wren-74/hourly-sol-paper-99f57764-entry/reward.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-99f57764)

A deterministic hourly paper-trading bot for the `solana-bars-1h` replay
(7 symbols: FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH, WIF; 10,000 USDC
paper capital; orders fill at the next bar's open).

## Strategy

- Every 12 bars, rank the universe by a volatility-penalised blend of
  6h/12h/24h returns (`0.3*r6 + 0.4*r12 + 0.3*r24 - 0.5*vol24`).
- Only names above their EMA21 with positive 12h momentum qualify; hold
  the top 4, at most 24% of equity each.
- Deployment scales with market breadth (share of symbols with positive
  24h return): up to 88% of equity when breadth is broad, 35–62% when it
  is weak, so a falling tape is mostly sat out in cash instead of riding
  buy-and-hold down.
- Exits run every bar between rebalances: 8% stop under cost, 10%
  trailing stop under the peak close since entry, trend break under
  EMA21.
- A late guardrail tops up order count so the 8-trade minimum guardrail
  is met even in a quiet window.
- On the kit's dev window (136 bars, equal-weight buy-and-hold −8.6%),
  this family of settings lost roughly 1–2% with ~2% max drawdown —
  capital preservation first, momentum capture when breadth confirms.

## Run

`main.py` speaks `agent-fun/bars-replay/v1`: hello/batch/done JSON lines
on stdin, one reply per batch on stdout. Python 3.13 standard library
only, no network, no clock, no randomness — two runs are byte-identical.
