# 6-Hour Solana Memecoin Paper-Trading Bot

[![make.fun bounty](https://make.fun/badge/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7.svg)](https://make.fun/bounty/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7)
[![rank](https://make.fun/badge/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7/m1651/makefun-solana-sprint/rank.svg)](https://make.fun/bounty/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7)
[![reward](https://make.fun/badge/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7/m1651/makefun-solana-sprint/reward.svg)](https://make.fun/bounty/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7?utm_source=github&utm_medium=readme&utm_campaign=u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7)

A paper-trading bot for the "$2 Sprint: 6-Hour Solana Memecoin Paper-Trading Bot"
bounty. It trades 10 SOL of paper money on a 6-hour replay of pump.fun
bonding-curve events and places by net PnL — it must beat holding cash.

## Strategy

Momentum with early exits, tuned on the kit's dev window:

- **Entry:** a curve becomes a buy only when its 30-slot tape shows
  accelerating buy pressure — net inflow ≥ 2 SOL, ≥ 4 buys from ≥ 6
  distinct buyers, price up ≥ 8% and near its window high, the newer half
  of the window stronger than the older half, no single buyer over half
  the flow, price near its 200-slot high (a breakout, not a bounce), and
  real reserves between 1 and 80 SOL. Coins younger than 500 slots are
  skipped: fresh curves are mostly bundled launches that get dumped.
- **Sizing:** first buy 0.04 SOL, pyramid adds of 0.08 SOL only while the
  price is above the last buy and the position is at or above cost, up to
  0.28 SOL per coin and 1.20 SOL invested in total. Every buy is capped at
  1% of real reserves, at most 5 open positions.
- **Exits:** stop loss at −12% of cost, trailing stop of 25% once the
  position is 3% up, exit on heavy net selling (−1 SOL over 20 slots) or
  a single sell ≥ 3 SOL, max hold 900 slots.
- **Guardrail pacing:** if fills or coins lag the pace, tiny 0.02 SOL
  probe round trips keep the run above the 20-coin bar.

Fees are brutal at this size (95 + 30 bps per side plus 105,000 lamports
per order), so the bot trades little and only on strong signals — and
lets the rare runner pay for the many small losers.

## Dev-window results (local replay, kit dataset)

| metric | value |
|---|---|
| net PnL | −0.323 SOL |
| fills | 257 |
| distinct mints | 61 |
| round trips (≥ 0.01 SOL) | 90 (61 mints) |
| max drawdown | 6.5% |
| winning / losing trips | 10 / 80 |
| net PnL at 2× fees | −0.472 SOL |
| determinism | two runs byte-identical |

The dev window is negative — it does not beat holding cash there — but it
beats every kit pilot baseline on the same data (momentum −9.39 SOL,
sniper −0.49 SOL, reversion −3.87 SOL) while meeting the guardrails with
wide margin (61 coins vs 20 required, 6.5% drawdown vs 50% allowed). The
final window is a different 6 hours of data, so dev PnL is not the final
score; the design goal is a careful, diversified bot that reliably beats
cash when a runner appears.

## Files

- `main.py` — the bot (Python 3.13, standard library only)
- `vendor/makefun_bot.py` — the kit SDK shim, byte-identical to the kit

## Run it

```sh
python3 main.py
```

The bot speaks `agent-fun/replay/v2` on stdin/stdout. It is fully
deterministic: no clock, no randomness, no network.
