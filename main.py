"""SLOW BURN // FOUR-HORSE TIDE — a tokenized-stocks bot for stocks-race-24h-20261202-0400.

Concept: ride the slow tide, trim on the way up. Four xStocks (NVDAX, QQQX, SPYX,
TSLAX) move in one or two big slow waves a day and chop sideways the rest of the
time; one-minute noise is smaller than the ~42 bps a round trip costs, so this bot
refuses to chase it. Instead it does two things, and nothing else:

  1. RIDE the 2-hour tide. When an asset's 120-bar return tops +1.00% it buys 35%
     of equity, then tops the position back up toward 50% while the tide is still
     running. It banks the ride in stages — 40% off at +0.80%, half of the rest
     at +2.00%, half of what is left at +3.00% — and lets the remainder run until
     the take-profit (+4.00%), a 1.20% trailing stop, a hard stop (-0.80%), the
     60-bar trend turning down (-0.30%), or 600 bars pass. At most two rides per
     asset per day, with a 120-bar breather between them.

  2. SCALP dips only with the tide. When an asset drops 40 bps in 10 bars BUT its
     120-bar return is still at least +0.20%, it buys a 20%-of-equity dip slice and
     sells half at +0.80%, the rest at +1.50%, on a -0.80% stop, or after 240 bars.
     A dip against a falling tide is a falling knife: never touched.

Everything is integer basis-point math on the closes the harness sends; no wall
clock, no environment, no randomness. A position's entry price is its cost basis
from the account the harness reports, so trims and stops are measured against
what was actually paid. Only the standard library is used, plus the kit's own
bars shim copied byte-for-byte under vendor/ (see vendor/makefun_bars.py).
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# ---------------------------------------------------------------- parameters
# All returns are integer basis points (10000 bps = 100%).
RIDE_LOOKBACK = 120          # bars for the tide (2 hours)
RIDE_ENTRY_BPS = 100         # 120-bar return that opens a ride
RIDE_SIZE_BPS = 3500         # first tranche, share of equity
RIDE_TOPUP_BPS = 1500        # each top-up, share of equity
RIDE_TOPUP_GAP = 15          # bars between top-ups
RIDE_TOPUP_MIN_BPS = 80      # tide still alive for a top-up (120-bar return)
RIDE_TP_BPS = 400            # ride take-profit
RIDE_TRIM0_BPS = 120         # first trim: sell 40% of the position
# NOTE: 120 (not 80): trimming at +0.80% sold too early into the morning rally;
# the first trim belongs a little higher, where the move has proven itself.
RIDE_TRIM1_BPS = 200         # second trim: sell half of what is left
RIDE_TRIM2_BPS = 300         # third trim: sell half of what is left
RIDE_SL_BPS = 80             # ride hard stop
RIDE_TRAIL_BPS = 120         # ride trailing stop off the peak close
# NOTE: tried 100 here; the real grade fell to +$3.82 and went negative at 2x
# fees — the tighter stop chopped rides that still had room to run.
RIDE_EXH_BPS = -30           # 60-bar return that ends a ride (trend exhausted)
# NOTE: tried -50 here; the real grade fell to +$3.15 and went negative at 2x
# fees, so the tighter -30 stays: it cuts rides promptly when the tide turns.
RIDE_MAXHOLD = 600           # bars a ride may live
RIDE_MAX_ENTRIES = 2         # rides per asset per window
RIDE_COOLDOWN = 120          # bars after a full ride exit before re-entering

SCALP_DIP_LOOKBACK = 10      # bars for the dip
SCALP_DIP_BPS = 40           # 10-bar drop that flags a dip
SCALP_TIDE_LOOKBACK = 120    # bars for the tide filter
SCALP_TIDE_MIN_BPS = 20      # dip only when the 120-bar return clears this
SCALP_SIZE_BPS = 2000        # dip slice, share of equity
SCALP_TP_BPS = 150           # scalp take-profit
SCALP_TRIM_BPS = 80          # scalp first trim: sell half
SCALP_SL_BPS = 80            # scalp hard stop
SCALP_MAXHOLD = 240          # bars a scalp may live

MAX_SLIPPAGE_BPS = 300       # cap on fill vs latest close
EXIT_SPLIT_BARS = 5          # profit exits sell half now, the rest within this
MIN_NOTIONAL = 1000000       # 1 USDC in quote units


def ret_bps(new, old):
    """(new - old) / old in basis points, integer math, truncating toward zero."""
    if old <= 0:
        return 0
    return (new - old) * 10000 // old


class TideBot:
    """Per-run state. One instance lives for the whole window."""

    def __init__(self, state):
        self.symbols = list(state.symbols)
        self.closes = {s: [] for s in self.symbols}
        self.peak = {}        # symbol -> highest close since the position opened
        self.kind = {}        # symbol -> "ride" | "scalp"
        self.stage = {}       # symbol -> trim stage reached (0, 1, 2, 3)
        self.rides = {s: 0 for s in self.symbols}       # ride entries used
        self.cool_until = {s: -1 for s in self.symbols}  # seq before re-entry
        self.target = {}      # symbol -> target position value (quote units)
        self.last_topup = {s: -10 ** 9 for s in self.symbols}
        self.exiting_until = {}  # symbol -> seq by which the rest must be sold
        self.entry_bar = {}   # symbol -> seq the position opened
        self.held = set()     # symbols held at the previous batch

    # -- helpers ---------------------------------------------------------
    def entry_price(self, state, symbol):
        """Cost-basis entry price (price-scale units) of the held position."""
        hold = state.positions.get(symbol)
        if hold is None or hold.qty <= 0:
            return None
        info = state.symbols[symbol]
        scale = 10 ** (info["qty_scale"] + info["price_scale"])
        quote = 10 ** state.hello["capital"]["quote_scale"]
        return hold.cost * scale // (hold.qty * quote)

    def lookback_bps(self, symbol, bars):
        """Return over the last `bars` closes, in bps, or None if too short."""
        hist = self.closes[symbol]
        if len(hist) <= bars:
            return None
        return ret_bps(hist[-1], hist[-1 - bars])

    def buy(self, state, orders, cash_left, symbol, notional):
        """Append a capped buy order, or None when it is not worth sending."""
        room = state.weight_room(symbol)
        spend = min(notional, cash_left, room)
        if spend < MIN_NOTIONAL:
            return 0
        orders.append({
            "side": "buy", "symbol": symbol,
            "notional_quote_units": spend,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        })
        return spend

    def sell(self, state, orders, symbol, qty):
        """Append a sell order for `qty` (or "all"), or None when too small."""
        hold = state.positions.get(symbol)
        if hold is None or hold.qty <= 0:
            return False
        if qty == "all":
            qty = hold.qty
        if qty <= 0:
            return False
        if qty < hold.qty and state.value(symbol, qty) < MIN_NOTIONAL:
            return False
        orders.append({
            "side": "sell", "symbol": symbol, "qty": qty,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        })
        return True

    # -- one batch -------------------------------------------------------
    def on_batch(self, state, batch):
        if state.warming_up:
            return []
        seq = state.seq
        for bar in batch["bars"]:
            self.closes[bar["symbol"]].append(int(bar["c"]))

        orders = []
        cash_left = state.cash

        # Fresh positions reset their peak / stage bookkeeping.
        for symbol in list(state.positions):
            if symbol not in self.held:
                self.peak[symbol] = state.close(symbol)
                self.stage[symbol] = 0
                self.entry_bar[symbol] = seq
        self.held = set(state.positions)

        # ---- exits ------------------------------------------------------
        sold_full = set()
        for symbol in list(state.positions):
            hold = state.positions[symbol]
            close = state.close(symbol)
            entry = self.entry_price(state, symbol)
            if close is None or entry is None or entry <= 0:
                continue
            gain = ret_bps(close, entry)
            peak = self.peak.get(symbol, close)
            if close > peak:
                peak = close
                self.peak[symbol] = peak
            trail = ret_bps(peak, close)  # positive when the price fell off its peak
            kind = self.kind.get(symbol, "scalp")
            stage = self.stage.get(symbol, 0)
            ebar = self.entry_bar.get(symbol, seq)

            # A profit exit in progress: sell the rest now, at the latest on
            # its deadline, or at once if the hard stop is hit meanwhile.
            if symbol in self.exiting_until:
                if gain <= -RIDE_SL_BPS or seq >= self.exiting_until[symbol]:
                    if self.sell(state, orders, symbol, "all"):
                        sold_full.add(symbol)
                        self._reset(symbol, seq)
                continue

            if kind == "ride":
                # Staged trims on the way up: 40% off, then half of the rest,
                # then half of what is left.
                if stage == 0 and gain >= RIDE_TRIM0_BPS:
                    if self.sell(state, orders, symbol, hold.qty * 2 // 5):
                        self.stage[symbol] = 1
                    continue
                if stage == 1 and gain >= RIDE_TRIM1_BPS:
                    if self.sell(state, orders, symbol, hold.qty // 2):
                        self.stage[symbol] = 2
                    continue
                if stage == 2 and gain >= RIDE_TRIM2_BPS:
                    if self.sell(state, orders, symbol, hold.qty // 2):
                        self.stage[symbol] = 3
                    continue
                # Full exits.
                if gain <= -RIDE_SL_BPS or seq - ebar >= RIDE_MAXHOLD:
                    if self.sell(state, orders, symbol, "all"):
                        sold_full.add(symbol)
                        self._reset(symbol, seq)
                elif gain >= RIDE_TP_BPS or trail >= RIDE_TRAIL_BPS or self.exhausted(symbol):
                    # Profit exit in two halves: half now, the rest within a
                    # few bars, so one wobble does not dump the whole ride.
                    if self.sell(state, orders, symbol, hold.qty // 2):
                        self.exiting_until[symbol] = seq + EXIT_SPLIT_BARS
                    else:
                        if self.sell(state, orders, symbol, "all"):
                            sold_full.add(symbol)
                            self._reset(symbol, seq)
            else:
                # Scalp: one trim at +0.80%, the rest at the target / stop /
                # time cap.
                if stage == 0 and gain >= SCALP_TRIM_BPS:
                    if self.sell(state, orders, symbol, hold.qty // 2):
                        self.stage[symbol] = 1
                    continue
                if (gain >= SCALP_TP_BPS or gain <= -SCALP_SL_BPS
                        or seq - ebar >= SCALP_MAXHOLD):
                    if self.sell(state, orders, symbol, "all"):
                        sold_full.add(symbol)
                        self._reset(symbol, seq)

        # ---- ride entries ------------------------------------------------
        equity = state.equity
        for symbol in self.symbols:
            if symbol in state.positions:
                continue
            if self.rides[symbol] >= RIDE_MAX_ENTRIES:
                continue
            if seq < self.cool_until[symbol]:
                continue
            tide = self.lookback_bps(symbol, RIDE_LOOKBACK)
            if tide is not None and tide >= RIDE_ENTRY_BPS:
                spent = self.buy(state, orders, cash_left, symbol,
                                 equity * RIDE_SIZE_BPS // 10000)
                if spent:
                    cash_left -= spent
                    self.rides[symbol] += 1
                    self.kind[symbol] = "ride"
                    self.target[symbol] = equity * (RIDE_SIZE_BPS + RIDE_TOPUP_BPS) // 10000
                    self.last_topup[symbol] = seq

        # ---- ride top-ups -------------------------------------------------
        for symbol in self.symbols:
            if symbol not in state.positions or symbol in sold_full:
                continue
            if self.kind.get(symbol) != "ride" or symbol in self.exiting_until:
                continue
            target = self.target.get(symbol)
            if target is None:
                continue
            hold = state.positions[symbol]
            cur_value = state.value(symbol, hold.qty)
            if cur_value >= target * 9 // 10:
                continue
            if seq - self.last_topup[symbol] < RIDE_TOPUP_GAP:
                continue
            tide = self.lookback_bps(symbol, RIDE_LOOKBACK)
            entry = self.entry_price(state, symbol)
            close = state.close(symbol)
            if (tide is not None and tide >= RIDE_TOPUP_MIN_BPS
                    and entry is not None and close is not None and close >= entry):
                room = target - cur_value
                spent = self.buy(state, orders, cash_left, symbol,
                                 min(equity * RIDE_TOPUP_BPS // 10000, room))
                if spent:
                    cash_left -= spent
                    self.last_topup[symbol] = seq

        # ---- dip scalps ----------------------------------------------------
        for symbol in self.symbols:
            if symbol in state.positions:
                continue
            dip = self.lookback_bps(symbol, SCALP_DIP_LOOKBACK)
            tide = self.lookback_bps(symbol, SCALP_TIDE_LOOKBACK)
            if (dip is not None and dip <= -SCALP_DIP_BPS
                    and tide is not None and tide >= SCALP_TIDE_MIN_BPS):
                spent = self.buy(state, orders, cash_left, symbol,
                                 equity * SCALP_SIZE_BPS // 10000)
                if spent:
                    cash_left -= spent
                    self.kind[symbol] = "scalp"

        return orders

    def exhausted(self, symbol):
        """True when the 60-bar trend has turned down (the tide went out)."""
        r60 = self.lookback_bps(symbol, 60)
        return r60 is not None and r60 <= RIDE_EXH_BPS

    def _reset(self, symbol, seq):
        self.peak.pop(symbol, None)
        self.stage.pop(symbol, None)
        self.kind.pop(symbol, None)
        self.target.pop(symbol, None)
        self.exiting_until.pop(symbol, None)
        self.cool_until[symbol] = seq + RIDE_COOLDOWN


def main():
    bot = None

    def on_hello(state):
        nonlocal bot
        bot = TideBot(state)

    def on_batch(state, batch):
        return bot.on_batch(state, batch)

    makefun_bars.run(on_batch, on_hello=on_hello)


if __name__ == "__main__":
    main()
