"""Pump.fun 6H paper sprint bot: buy-side flow momentum with hard exits.

Idea in one line: most fresh pump.fun coins die quietly, so this bot only
spends when a young coin shows broad, one-sided buying (many distinct
wallets, buy SOL far above sell SOL) into a curve that already holds real
SOL, and it leaves quickly on take-profit, stop-loss, a trailing give-back,
flow reversal, or a time stop. Position size is laddered batch by batch
because the harness caps one batch's buys at 1% of real reserves.

Deterministic: no clock, no randomness, no environment reads. All state is
derived from the batches the harness sends.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- entry filters -------------------------------------------------------
FLOW_WINDOW_SLOTS = 175          # ~70 seconds of trades count as "now"
MIN_REAL_QUOTE = 14 * SOL        # curve must already hold real SOL
MAX_REAL_QUOTE = 420 * SOL       # past this the easy multiple is gone
MIN_AGE_SLOTS = 12               # let the first prints settle
MAX_AGE_SLOTS = 5200             # only young coins (~35 min)
MIN_BUY_SOL_WINDOW = 9 * SOL     # real money arriving in the window
MIN_FLOW_RATIO = 2.6             # buy SOL / sell SOL in the window
MIN_UNIQUE_BUYERS = 7            # breadth, not one wallet painting
MAX_SINGLE_BUYER_SHARE = 0.45    # one wallet may not dominate the flow
MAX_RUNUP_FROM_FIRST = 4.2       # do not chase a coin already up 4x+
MIN_PRICE_VS_PEAK = 0.82         # still near its high, not a falling knife

# --- sizing --------------------------------------------------------------
BASE_TARGET = 38 * SOL // 100    # 0.38 SOL first target per coin
MAX_TARGET = 72 * SOL // 100     # strongest flow may ladder to 0.72 SOL
MIN_ORDER = SOL // 50            # 0.02 SOL: below this fees eat the trade
CASH_RESERVE = SOL // 4          # keep 0.25 SOL unspent for fees/exits
MAX_BUYS_PER_COIN = 6            # ladder steps, then let it ride or exit

# --- exits ---------------------------------------------------------------
TAKE_PROFIT = 1.46               # sell all at +46% over average cost
STOP_LOSS = 0.815                # sell all at -18.5%
TRAIL_ARM = 1.24                 # trailing stop arms after +24%
TRAIL_GIVEBACK = 0.86            # ...and fires 14% below the peak ratio
TIME_STOP_SLOTS = 4200           # ~28 min held with little to show: leave
TIME_STOP_MAX_RATIO = 1.10
REVERSAL_RATIO = 1.7             # sell SOL > 1.7x buy SOL in window: leave
MIN_HOLD_SLOTS = 20              # avoid same-breath flip on noise

BUY_SLIPPAGE_BPS = 900
SELL_SLIPPAGE_BPS = 1500


class Coin:
    """Per-mint rolling picture built only from harness events."""

    __slots__ = (
        "mint", "created_slot", "creator", "first_price", "peak_price",
        "last_price", "trades", "buys_done", "target", "entered_slot",
        "peak_ratio", "exited", "creator_sold",
    )

    def __init__(self, mint, slot, creator):
        self.mint = mint
        self.created_slot = slot
        self.creator = creator
        self.first_price = None
        self.peak_price = 0.0
        self.last_price = 0.0
        self.trades = deque()       # (slot, is_buy, sol_lamports, user)
        self.buys_done = 0
        self.target = 0
        self.entered_slot = None
        self.peak_ratio = 0.0
        self.exited = False
        self.creator_sold = 0


coins = {}


def price_of(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def note_events(state, batch):
    slot = batch["slot"]
    for event in batch["events"]:
        mint = event["mint"]
        coin = coins.get(mint)
        if coin is None:
            coin = Coin(mint, event.get("slot", slot), event.get("creator"))
            coins[mint] = coin
        if event["event"] == "CreateEvent":
            coin.created_slot = event.get("slot", slot)
            coin.creator = event.get("creator") or coin.creator
        elif event["event"] == "TradeEvent":
            try:
                sol_amount = int(event.get("sol_amount") or 0)
            except (TypeError, ValueError):
                sol_amount = 0
            is_buy = bool(event.get("is_buy"))
            user = event.get("user") or ""
            coin.trades.append((event.get("slot", slot), is_buy, sol_amount, user))
            if not is_buy and coin.creator and user == coin.creator:
                coin.creator_sold += sol_amount
        curve = state.curves.get(mint)
        price = price_of(curve)
        if price > 0:
            if coin.first_price is None:
                coin.first_price = price
            coin.last_price = price
            if price > coin.peak_price:
                coin.peak_price = price
    # Trim stale flow history for coins we might still act on; forget the
    # rest so memory stays flat over a 24h final window.
    cutoff = slot - FLOW_WINDOW_SLOTS
    dead = []
    for mint, coin in coins.items():
        while coin.trades and coin.trades[0][0] < cutoff:
            coin.trades.popleft()
        held = mint in state.positions
        if not held and coin.exited and slot - (coin.entered_slot or slot) > 9000:
            dead.append(mint)
        elif not held and coin.buys_done == 0 and slot - coin.created_slot > MAX_AGE_SLOTS + 6000:
            dead.append(mint)
    for mint in dead:
        del coins[mint]


def flow_stats(coin):
    buy_sol = 0
    sell_sol = 0
    buyers = {}
    for _slot, is_buy, sol_amount, user in coin.trades:
        if is_buy:
            buy_sol += sol_amount
            buyers[user] = buyers.get(user, 0) + sol_amount
        else:
            sell_sol += sol_amount
    biggest = max(buyers.values()) if buyers else 0
    return buy_sol, sell_sol, len(buyers), biggest


def entry_score(state, coin, slot):
    """Return a 0..1 conviction score, or None when any filter fails."""
    curve = state.curves.get(coin.mint)
    if curve is None or curve.complete or coin.exited:
        return None
    age = slot - coin.created_slot
    if age < MIN_AGE_SLOTS or age > MAX_AGE_SLOTS:
        return None
    real_quote = curve.real_quote_reserves
    if real_quote < MIN_REAL_QUOTE or real_quote > MAX_REAL_QUOTE:
        return None
    if coin.creator_sold > SOL // 2:
        return None  # creator already dumping into the bid
    if not coin.first_price or coin.peak_price <= 0:
        return None
    if coin.last_price / coin.first_price > MAX_RUNUP_FROM_FIRST:
        return None
    if coin.last_price < MIN_PRICE_VS_PEAK * coin.peak_price:
        return None
    buy_sol, sell_sol, unique_buyers, biggest = flow_stats(coin)
    if buy_sol < MIN_BUY_SOL_WINDOW:
        return None
    if unique_buyers < MIN_UNIQUE_BUYERS:
        return None
    if buy_sol < MIN_FLOW_RATIO * max(sell_sol, 1):
        return None
    if biggest > MAX_SINGLE_BUYER_SHARE * buy_sol:
        return None
    # Conviction blends flow strength, breadth and reserve depth; each
    # term saturates so one freak print cannot max the size alone.
    flow_term = min(1.0, buy_sol / (26 * SOL))
    breadth_term = min(1.0, unique_buyers / 16)
    depth_term = min(1.0, real_quote / (90 * SOL))
    ratio_term = min(1.0, (buy_sol / max(sell_sol, 1)) / 6.0)
    return 0.34 * flow_term + 0.26 * breadth_term + 0.20 * depth_term + 0.20 * ratio_term


def exit_reason(state, coin, slot, ratio):
    if coin.entered_slot is not None and slot - coin.entered_slot < MIN_HOLD_SLOTS:
        return None
    if ratio >= TAKE_PROFIT:
        return "take_profit"
    if ratio <= STOP_LOSS:
        return "stop_loss"
    if coin.peak_ratio >= TRAIL_ARM and ratio <= TRAIL_GIVEBACK * coin.peak_ratio:
        return "trailing"
    buy_sol, sell_sol, _unique, _biggest = flow_stats(coin)
    if sell_sol > 3 * SOL and sell_sol > REVERSAL_RATIO * max(buy_sol, 1):
        return "flow_reversal"
    if (
        coin.entered_slot is not None
        and slot - coin.entered_slot > TIME_STOP_SLOTS
        and ratio < TIME_STOP_MAX_RATIO
    ):
        return "time_stop"
    return None


def on_batch(state, batch):
    slot = batch["slot"]
    note_events(state, batch)
    caps = state.hello["caps"]
    max_orders = caps["max_orders_per_batch"]
    tx_fee = state.tx_fee_lamports()
    orders = []

    # Exits first: freeing a slot matters more than a new entry, and a
    # coin we are leaving must never also receive a ladder buy.
    leaving = set()
    for mint, holding in list(state.positions.items()):
        if len(orders) >= max_orders:
            break
        coin = coins.get(mint)
        if coin is None:
            coin = Coin(mint, slot, None)
            coins[mint] = coin
        if coin.entered_slot is None:
            coin.entered_slot = slot
        curve = state.curves.get(mint)
        price = price_of(curve)
        if price <= 0 or holding.token_amount <= 0 or holding.cost_lamports <= 0:
            continue
        ratio = price * holding.token_amount / holding.cost_lamports
        if ratio > coin.peak_ratio:
            coin.peak_ratio = ratio
        if curve is not None and curve.complete:
            continue  # harness closes completed curves itself
        if exit_reason(state, coin, slot, ratio) is None:
            continue
        orders.append({
            "side": "sell",
            "mint": mint,
            "token_amount": holding.token_amount,
            "max_slippage_bps": SELL_SLIPPAGE_BPS,
        })
        leaving.add(mint)
        coin.exited = True

    # Entries and ladder adds, strongest flow first.
    free_cash = state.free_cash_lamports() - CASH_RESERVE
    slots_open = caps["max_open_positions"] - state.committed_position_count()
    # A sell in flight does not free its slot until it fills, so only
    # count positions we already hold as continuing.
    candidates = []
    for coin in coins.values():
        if coin.mint in leaving:
            continue
        held = coin.mint in state.positions
        if held and coin.buys_done >= MAX_BUYS_PER_COIN:
            continue
        if held and coin.target and state.positions[coin.mint].cost_lamports >= coin.target:
            continue
        if not held and coin.buys_done > 0:
            continue  # bought and gone: one shot per coin, no revenge re-entry
        score = entry_score(state, coin, slot)
        if score is not None:
            candidates.append((score, coin))
    candidates.sort(key=lambda item: (-item[0], item[1].mint))

    for score, coin in candidates:
        if len(orders) >= max_orders:
            break
        held = coin.mint in state.positions
        if not held and slots_open <= 0:
            continue
        if not coin.target:
            coin.target = int(BASE_TARGET + score * (MAX_TARGET - BASE_TARGET))
        already = state.positions[coin.mint].cost_lamports if held else 0
        want = coin.target - already
        if want < MIN_ORDER:
            continue
        cap = state.max_buy_lamports(coin.mint)
        amount = min(cap, want)
        if amount < MIN_ORDER or free_cash < amount + tx_fee:
            continue
        orders.append({
            "side": "buy",
            "mint": coin.mint,
            "quote_lamports": amount,
            "max_slippage_bps": BUY_SLIPPAGE_BPS,
        })
        free_cash -= amount + tx_fee
        coin.buys_done += 1
        if coin.entered_slot is None:
            coin.entered_slot = slot
        if not held:
            slots_open -= 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
