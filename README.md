# Bank-and-Ride — btc-race-24h entry

[![make.fun · btc-race-24h-20261130-0200](https://make.fun/badge/btc-race-24h-20261130-0200.svg)](https://make.fun/bounty/btc-race-24h-20261130-0200?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261130-0200)
[![rank](https://make.fun/badge/btc-race-24h-20261130-0200/naufyy/makefun-btc-race-24h/rank.svg)](https://make.fun/bounty/btc-race-24h-20261130-0200/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261130-0200)
[![reward](https://make.fun/badge/btc-race-24h-20261130-0200/naufyy/makefun-btc-race-24h/reward.svg)](https://make.fun/bounty/btc-race-24h-20261130-0200?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261130-0200)

A two-phase trading bot for the make.fun **BTC scalp race (24h)** on
1-minute cbBTC bars (agent-fun/bars-replay/v1, long only, $1,000 start).

**Phase 1 — Grind.** A dip ladder: buy $200 slices as the close falls
through tiers below the 60-bar rolling high, exit on take-profit,
stop-loss or max hold. A probe mechanism guarantees the 20-fill
guardrail, a realized-loss budget caps the bleed, and an equity lock
banks the grind once adjusted PnL reaches +$3.30.

**Phase 2 — Ride.** After banking, the ladder switches off and only a
genuine breakout trades: the close must clear the 240-bar high after a
strong 60-bar thrust. The position is near full size, entered in two
tranches (half up front, half once +1% in profit), and exited on a
two-stage trailing stop — tight until the trend confirms, wide after —
with no profit cap. If PnL falls back to +$0.30 the bot stops: the
banked grind is the floor, the sleeve is the shot at the top of the
board.

The strategy was developed against an integer-exact local port of the
official replay engine and verified with the kit's own grade-local on
the frozen dev window before submission.

## Layout

- `main.py` — the bot (standard library only)
- `vendor/makefun_bars.py` — the kit's Python SDK shim, unmodified
- `.makefun/owner.json` — make.fun ownership record

## License

MIT — see `LICENSE`.
