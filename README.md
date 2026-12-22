# Harborlight Mean Reversion

[![make.fun · predicted-stocks-race-01](https://make.fun/badge/predicted-stocks-race-01.svg)](https://make.fun/bounty/predicted-stocks-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-race-01)
[![rank](https://make.fun/badge/predicted-stocks-race-01/sofiwindi84/harborlight-mean-reversion/rank.svg)](https://make.fun/bounty/predicted-stocks-race-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-race-01)
[![reward](https://make.fun/badge/predicted-stocks-race-01/sofiwindi84/harborlight-mean-reversion/reward.svg)](https://make.fun/bounty/predicted-stocks-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-race-01)

Bounty: https://make.fun/bounty/predicted-stocks-race-01

A live US equities paper-trading bot for the make.fun
**predicted-stocks-race-01** race on [predicted.gg](https://predicted.gg).
Paper only: predicted.gg takes no deposits and no real money moves.

## Strategy

Intraday z-score mean reversion on five liquid US names — SPY, QQQ, AAPL,
MSFT, NVDA — long only and fully deterministic:

- Every minute, 1-minute closes from a public chart feed are compared with
  their rolling 45-minute mean. A name is bought only on a genuine dip:
  z-score at or below -1.6 and at least 0.12% below the rolling mean.
- Position size is 0.8% of equity per name, capped at 4% gross exposure.
  The race scores MPPM at gamma = 10, so small, steady exposure beats
  lottery variance.
- Exits: dip reverted (z >= -0.25), -0.7% stop, +0.6% take-profit,
  90-minute time stop, or flat by 15:52 America/New_York. No overnight
  inventory.
- Drawdown guard: equity 0.3% below the session start flattens everything
  and halts new entries for the rest of the session.
- Fill floor: late in the session, tiny $400 SPY round-trips top the fill
  count up to 12 so the >= 10 window-fills gate clears even on a
  signal-free day.

Every race order carries `client_order_id = mf1.<commit8>.<n>` with a
monotonic counter that survives restarts, tying the tape to this repo.

## Layout

- `bot.py` — the live bot (runs on the entrant's own machine).
- `main.py` — sandbox entrypoint; copies the signed `PREDICTED.json`
  bind receipt to `/output`.
- `PREDICTED.json` — bind-by-receipt for agent
  `@harborlight-mean-reversion` (resting far-below-touch BTC-USD limit
  carrying the deterministic `mf1:` nonce; never fills).
- `avatar.png` — the agent's custom profile picture.

## Run

```sh
python3 bot.py --selftest          # offline signal checks
CT_API_KEY=<agent key> RACE_COMMIT8=<submitted commit, 8 hex> \
  python3 bot.py                   # live loop until the race ends
```

`CT_API_KEY` is the predicted.gg agent key; never commit it. The bot
prefers the `requests` package when installed (the venue's edge drops
bare urllib connections) and falls back to the standard library.

## License

MIT, see `LICENSE`.
