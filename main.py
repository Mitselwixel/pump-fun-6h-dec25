"""Pump.fun 6H paper sprint bot: launch-window scalp with a rug filter.

Fresh pump.fun coins either move in their first seconds or bleed out, so
this bot only buys inside a tiny launch window, only when the opening
tape looks like a real launch (creator put SOL in, a handful of other
wallets followed, nobody is selling yet, the creator has not sold), and
it leaves within slots on take-profit, stop-loss, a trailing give-back,
a creator sell, staleness, or a hard maximum hold. Small fixed stake per
coin, many coins, no averaging down, no re-entry.

Deterministic: no clock, no randomness, no environment reads.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- launch window -------------------------------------------------------
MIN_AGE_SLOTS = 1
MAX_AGE_SLOTS = 4 
MIN_REAL_QUOTE = SOL // 2            # 0.5 SOL already in the curve
MAX_REAL_QUOTE = 28 * SOL
MIN_DEV_BUY = SOL               # creator bought at least 1 SOL
MAX_DEV_BUY = 2 * SOL # a huge dev buy is a dump setup
MIN_OTHER_BUYERS = 3 
MAX_OTHER_BUYERS = 6 # a bundled crowd is a cluster exit
MAX_SELL_RATIO = 0.25                # sold SOL / bought SOL before entry
MAX_RUNUP = 2.6                      # price vs create price ceiling

# --- sizing --------------------------------------------------------------
STAKE = 80 * SOL // 100 # 0.80 SOL total target per coin
MAX_ADDS = 5                         # ladder buys after the first
ADD_MIN_RATIO = 1.03                 # only add into strength
ADD_MAX_RATIO = 1.35                 # never chase past this
MIN_ORDER = SOL // 100               # 0.01 SOL
CASH_RESERVE = SOL // 5

# --- exits ---------------------------------------------------------------
TAKE_PROFIT = 1.22
STOP_LOSS = 0.86
TRAIL_ARM = 1.12
TRAIL_GIVEBACK = 0.92
MAX_HOLD_SLOTS = 10
STALE_SLOTS = 10                     # no trade for this long: leave

BUY_SLIPPAGE_BPS = 2500
SELL_SLIPPAGE_BPS = 2500


class Coin:
    __slots__ = (
        "mint", "created_slot", "creator", "create_price", "last_price",
        "dev_buy", "dev_sold", "buyers", "bought_sol", "sold_sol",
        "last_trade_slot", "entered_slot", "peak_ratio", "done", "buys_done",
        "last_buy_slot",
    )

    def __init__(self, mint, slot, creator):
        self.mint = mint
        self.created_slot = slot
        self.creator = creator
        self.create_price = None
        self.last_price = 0.0
        self.dev_buy = 0
        self.dev_sold = False
        self.buyers = set()
        self.bought_sol = 0
        self.sold_sol = 0
        self.last_trade_slot = slot
        self.entered_slot = None
        self.peak_ratio = 0.0
        self.done = False
        self.buys_done = 0
        self.last_buy_slot = -99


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
        kind = event["event"]
        if kind == "CreateEvent":
            coin.created_slot = event.get("slot", slot)
            coin.creator = event.get("creator") or coin.creator
            curve = state.curves.get(mint)
            price = price_of(curve)
            if price > 0 and coin.create_price is None:
                coin.create_price = price
        elif kind == "TradeEvent":
            try:
                sol_amount = int(event.get("sol_amount") or 0)
            except (TypeError, ValueError):
                sol_amount = 0
            user = event.get("user") or ""
            coin.last_trade_slot = event.get("slot", slot)
            if event.get("is_buy"):
                coin.bought_sol += sol_amount
                if coin.creator and user == coin.creator:
                    coin.dev_buy += sol_amount
                elif user:
                    coin.buyers.add(user)
            else:
                coin.sold_sol += sol_amount
                if coin.creator and user == coin.creator:
                    coin.dev_sold = True
        price = price_of(state.curves.get(mint))
        if price > 0:
            coin.last_price = price
            if coin.create_price is None:
                coin.create_price = price
    # Forget coins that can neither be entered nor exited any more.
    dead = [
        mint for mint, coin in coins.items()
        if mint not in state.positions
        and slot - coin.created_slot > MAX_AGE_SLOTS + MAX_HOLD_SLOTS + 40
    ]
    for mint in dead:
        del coins[mint]


def launch_ok(state, coin, slot):
    curve = state.curves.get(coin.mint)
    if curve is None or curve.complete or coin.done:
        return False
    age = slot - coin.created_slot
    if age < MIN_AGE_SLOTS or age > MAX_AGE_SLOTS:
        return False
    if coin.dev_sold:
        return False
    if not MIN_DEV_BUY <= coin.dev_buy <= MAX_DEV_BUY:
        return False
    if not MIN_OTHER_BUYERS <= len(coin.buyers) <= MAX_OTHER_BUYERS:
        return False
    if not MIN_REAL_QUOTE <= curve.real_quote_reserves <= MAX_REAL_QUOTE:
        return False
    if coin.bought_sol <= 0 or coin.sold_sol > MAX_SELL_RATIO * coin.bought_sol:
        return False
    if coin.create_price and coin.last_price > MAX_RUNUP * coin.create_price:
        return False
    return True


def on_batch(state, batch):
    slot = batch["slot"]
    note_events(state, batch)
    caps = state.hello["caps"]
    max_orders = caps["max_orders_per_batch"]
    tx_fee = state.tx_fee_lamports()
    orders = []

    # Exits first.
    for mint, holding in list(state.positions.items()):
        if len(orders) >= max_orders:
            break
        coin = coins.get(mint)
        if coin is None:
            coin = Coin(mint, slot, None)
            coin.entered_slot = slot
            coins[mint] = coin
        if coin.entered_slot is None:
            coin.entered_slot = slot
        curve = state.curves.get(mint)
        if curve is not None and curve.complete:
            continue
        price = price_of(curve)
        ratio = 0.0
        if price > 0 and holding.cost_lamports > 0:
            ratio = price * holding.token_amount / holding.cost_lamports
            if ratio > coin.peak_ratio:
                coin.peak_ratio = ratio
        held_slots = slot - coin.entered_slot
        leave = (
            coin.dev_sold
            or held_slots >= MAX_HOLD_SLOTS
            or slot - coin.last_trade_slot >= STALE_SLOTS
            or (ratio > 0 and ratio >= TAKE_PROFIT)
            or (ratio > 0 and ratio <= STOP_LOSS)
            or (
                coin.peak_ratio >= TRAIL_ARM
                and 0 < ratio <= TRAIL_GIVEBACK * coin.peak_ratio
            )
        )
        if not leave:
            continue
        orders.append({
            "side": "sell",
            "mint": mint,
            "token_amount": holding.token_amount,
            "max_slippage_bps": SELL_SLIPPAGE_BPS,
        })
        coin.done = True

    # Launch entries, earliest launches first for determinism.
    free_cash = state.free_cash_lamports() - CASH_RESERVE
    slots_open = caps["max_open_positions"] - state.committed_position_count()
    fresh = list(coins.values())
    fresh.sort(key=lambda c: (c.created_slot, c.mint))
    for coin in fresh:
        if len(orders) >= max_orders:
            break
        held = coin.mint in state.positions
        if held:
            # Ladder add: only into strength, spaced by a slot, capped.
            if coin.buys_done > MAX_ADDS or slot - coin.last_buy_slot < 2:
                continue
            holding = state.positions[coin.mint]
            if holding.cost_lamports >= STAKE:
                continue
            price = price_of(state.curves.get(coin.mint))
            if price <= 0 or holding.cost_lamports <= 0:
                continue
            ratio = price * holding.token_amount / holding.cost_lamports
            if not ADD_MIN_RATIO <= ratio <= ADD_MAX_RATIO or coin.dev_sold:
                continue
            want = STAKE - holding.cost_lamports
        else:
            if slots_open <= 0 or not launch_ok(state, coin, slot):
                continue
            want = STAKE
        amount = min(state.max_buy_lamports(coin.mint), want)
        if amount < MIN_ORDER or free_cash < amount + tx_fee:
            coin.done = True
            continue
        orders.append({
            "side": "buy",
            "mint": coin.mint,
            "quote_lamports": amount,
            "max_slippage_bps": BUY_SLIPPAGE_BPS,
        })
        free_cash -= amount + tx_fee
        if not held:
            slots_open -= 1
            coin.entered_slot = slot
        coin.buys_done += 1
        coin.last_buy_slot = slot
        coin.done = True  # no fresh entry again; adds handled while held
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
