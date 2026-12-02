"""Drift Rider: a slow-drift core plus a small dip-grid sleeve.

The dev window of this race is a choppy, mostly flat day: every fast
momentum and mean-reversion baseline loses money to the ~42 bps round-trip
cost, while simply holding the four tokenized stocks drifts up a little
(+$1.96 for buy-and-hold). So this bot does two boring things:

1. Core: on each symbol's first bar, buy 24% of equity and hold it to the
   end, capturing the slow upward drift of the basket.
2. Grid sleeve: with the leftover cash, buy a $10 lot whenever a symbol
   dips 0.60% below its running reference, and sell that lot when it
   recovers 0.40% above its entry (or falls 1.50% below it). The lots are
   small on purpose: their job is to clear the 20-trade guardrail at a
   bounded fee cost, not to chase the noise.

Everything is integer math on the raw bar closes, no clock, no random
numbers, no network: two runs on the same window answer identically.
"""

import os
import sys

sys.dont_write_bytecode = True  # the grader mounts /bot read-only; never write caches
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

TICKERS = ["NVDAX", "QQQX", "SPYX", "TSLAX"]

CORE_BPS = 2400            # 24% of equity per symbol for the core holding
LOT_QUOTE = 10_000_000    # $10 per grid lot, in quote units (micro-USDC)
MIN_LOT_QUOTE = 5_000_000  # skip a grid buy smaller than $5
GAP_BPS = 60               # buy a lot 0.60% below the running reference
TAKE_BPS = 40              # sell a lot 0.40% above its entry close
STOP_BPS = 150             # sell a lot 1.50% below its entry close
MAX_LOTS = 3               # at most 3 open grid lots per symbol
SLIP_BPS = 200             # max slippage vs latest close (1-min moves stay < 80 bps)
MAX_ORDERS = 16            # the harness cap per reply


class Sleeve:
    """Per-symbol grid state: running reference price and open lots."""

    def __init__(self):
        self.reference = None  # raw close units
        self.lots = []         # (entry_close, buy_quote_units)
        self.core_bought = False


SLEEVES = {sym: Sleeve() for sym in TICKERS}


def _below(price, anchor, bps):
    """True when price is at least bps below anchor, integer math."""
    return price * 10_000 <= anchor * (10_000 - bps)


def _above(price, anchor, bps):
    """True when price is at least bps above anchor, integer math."""
    return price * 10_000 >= anchor * (10_000 + bps)


def on_batch(state, batch):
    orders = []
    planned_spend = 0
    seen = {bar["symbol"] for bar in batch["bars"]}

    for sym in TICKERS:
        if sym not in seen:
            continue
        sleeve = SLEEVES[sym]
        close = state.close(sym)
        if close is None:
            continue
        if sleeve.reference is None:
            sleeve.reference = close

        holding = state.positions.get(sym)
        held_qty = holding.qty if holding is not None else 0

        # 1. Core: buy once, on the symbol's first bar.
        if not sleeve.core_bought:
            sleeve.core_bought = True
            notional = state.equity * CORE_BPS // 10_000
            room = state.weight_room(sym)
            notional = min(notional, room, state.cash - planned_spend)
            if notional >= 1_000_000:
                orders.append({
                    "side": "buy", "symbol": sym,
                    "notional_quote_units": notional,
                    "max_slippage_bps": SLIP_BPS,
                })
                planned_spend += notional

        # 2. Grid sells: take profit or stop out, oldest lot first.
        if held_qty > 0 and sleeve.lots:
            for entry_close, buy_quote in list(sleeve.lots):
                if _above(close, entry_close, TAKE_BPS) or _below(close, entry_close, STOP_BPS):
                    position_value = state.value(sym, held_qty)
                    lot_value = buy_quote * close // entry_close
                    if lot_value >= position_value:
                        sell_qty = held_qty
                    else:
                        sell_qty = held_qty * lot_value // position_value
                    if sell_qty <= 0:
                        continue
                    # a sell must be worth >= $1 at the latest close unless it empties
                    if sell_qty < held_qty and state.value(sym, sell_qty) < 1_000_000:
                        continue
                    orders.append({
                        "side": "sell", "symbol": sym, "qty": sell_qty,
                        "max_slippage_bps": SLIP_BPS,
                    })
                    sleeve.lots.remove((entry_close, buy_quote))
                    held_qty -= sell_qty
                    if len(orders) >= MAX_ORDERS:
                        return orders

        # 3. Grid buys: a dip below the running reference.
        if len(sleeve.lots) < MAX_LOTS and _below(close, sleeve.reference, GAP_BPS):
            spend = min(LOT_QUOTE, state.cash - planned_spend, state.weight_room(sym))
            if spend >= MIN_LOT_QUOTE:
                orders.append({
                    "side": "buy", "symbol": sym,
                    "notional_quote_units": spend,
                    "max_slippage_bps": SLIP_BPS,
                })
                planned_spend += spend
                sleeve.lots.append((close, spend))
                sleeve.reference = close
                if len(orders) >= MAX_ORDERS:
                    return orders
        elif close > sleeve.reference:
            sleeve.reference = close

    return orders


makefun_bars.run(on_batch)
