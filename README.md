[![make.fun · u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899?utm_source=github&utm_medium=readme&utm_campaign=u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)
[![rank](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/Mitselwixel/pump-fun-6h-dec25/rank.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)
[![reward](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/Mitselwixel/pump-fun-6h-dec25/reward.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899?utm_source=github&utm_medium=readme&utm_campaign=u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)

# Pump.fun 6H paper sprint bot (Dec 25)

A deterministic Python bot for the make.fun `pumpfun-replay/v2` harness.

## Strategy

Fresh pump.fun coins either move in their first seconds or bleed out, so
the bot scalps the launch window only:

- **Entry filters** — coin age 1–4 slots, creator's own buy between 1
  and 2 SOL (enough skin in the game, not a dump setup), 3–6 other
  distinct buyers already in, real quote reserves 0.5–28 SOL, sell SOL
  at most 25% of buy SOL so far, price not already up 2.6x from the
  create print, and the creator has not sold.
- **Sizing** — 0.80 SOL total target per coin, laddered batch by batch
  (the harness caps one batch's buys at 1% of real reserves). Adds only
  happen into strength (position worth 1.03–1.35x its cost), at most
  five adds, spaced at least two slots apart. No averaging down and no
  re-entry after an exit.
- **Exits** — take-profit +22%, stop-loss −14%, trailing stop armed at
  +12% and firing 8% below the peak ratio, immediate exit if the
  creator sells, staleness exit after 10 slots without a trade, and a
  hard maximum hold of 10 slots: in this market the dump usually
  arrives before a longer hold pays.

Parameters were tuned on the kit's published dev window with
`grade-local` (dev net PnL about +0.14 SOL, guardrails met), favouring
plateaus over single-point optima: the launch filters and the short
maximum hold mattered far more than the exact take-profit level.

## Layout

- `main.py` — the strategy (standard library only).
- `vendor/makefun_bot.py` — the kit's Python shim for the replay wire
  protocol, copied from the official bounty kit SDK.

Run by the grader as `python3 -P -s main.py`. No clock, randomness, or
environment reads: identical batches always produce identical orders.
