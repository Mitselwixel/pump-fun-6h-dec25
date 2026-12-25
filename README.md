# Pump.fun 6H paper sprint bot (Dec 25)

A deterministic Python bot for the make.fun `pumpfun-replay/v2` harness.

## Strategy

Fresh pump.fun coins mostly die quietly, so the bot only spends when a
young coin shows broad, one-sided buying into a curve that already holds
real SOL:

- **Entry filters** — coin age 12–5200 slots, real quote reserves between
  14 and 420 SOL, at least 9 SOL of buys in the last ~175 slots, buy/sell
  SOL ratio at least 2.6, at least 7 distinct buyers, no single buyer
  above 45% of the flow, price not already up 4.2x from first print and
  still within 18% of its peak, creator not dumping.
- **Sizing** — conviction score (flow, breadth, depth, ratio) sets a
  0.38–0.72 SOL target per coin; buys ladder batch by batch because the
  harness caps one batch at 1% of real reserves. At most 5 open
  positions (harness cap), 0.25 SOL cash reserve kept back.
- **Exits** — take-profit +46%, stop-loss −18.5%, trailing stop armed at
  +24% and firing 14% below the peak, flow-reversal exit when sell SOL
  overwhelms buy SOL, and a ~28-minute time stop for positions that go
  nowhere. One shot per coin: no re-entry after an exit.

## Layout

- `main.py` — the strategy (standard library only).
- `vendor/makefun_bot.py` — the kit's Python shim for the replay wire
  protocol, copied from the official bounty kit SDK.

Run by the grader as `python3 -P -s main.py`. No clock, randomness, or
environment reads: identical batches always produce identical orders.
