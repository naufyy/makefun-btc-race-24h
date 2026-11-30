"""Bank-and-ride bot for the btc-race-24h bars-replay competition.

Two phases, one position slot:

- GRIND (dip ladder, inherited from the 4h race's v4): buy slices as the
  close falls through dip tiers below the rolling high, exit on take-profit /
  stop-loss / max hold, with a trade floor of cheap probe round trips so the
  20-fill guardrail is always met. Realized losses are capped by a budget.
- BANK: once mark-to-market PnL (less the floor cost still to come and the
  cost of exiting any held position) reaches LOCK_L, the ladder banks its
  profit: no new ladder rounds, a held position is exited if PnL falls back
  to LOCK_L, and the bot switches to RIDE.
- RIDE (trend sleeve): the ladder stays off. Only a genuine breakout starts
  a position: the close must clear the highest close of the last HIGH_N bars
  after a thrust of at least THRUST bps over LB bars. Entry is staged (half
  size first, the rest once the position is +STAGE_GAIN in profit) so a
  fakeout costs half as much. Exits use a two-stage trailing stop: tight
  until the peak gain passes TRAIL_SWITCH, wide afterwards, so a real trend
  day is ridden most of the way with no profit cap. If total PnL falls back
  to RIDE_FLOOR the bot stops for the window: the banked profit is the
  floor, the sleeve is the lottery ticket.

Deterministic: no clock, no randomness. Amounts are integer quote units
(1 USDC = 1_000_000) throughout.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

SYM = "CBBTC"
MIN_NOTIONAL = 100_000_000

# --- ladder (grind) parameters: the 4h v4 set, horizons scaled to 1440 bars ---
L = 60            # bars of history for the rolling high
X = 60            # first tier arms at a 60 bps drop
STEP = 5          # each deeper tier needs 5 more bps
TIERS = 8         # tiers considered
SLICE = 200       # USDC per slice
MAX_SLICES = 5    # at most $1,000 of position
TP_BPS = 120      # take profit
SL_BPS = 100      # stop loss
HOLD = 90         # max bars a ladder position is held
EXIT_CHUNKS = 2   # slices sold per bar on the way out
FLOOR = 22        # own fills to reach (guardrail is 20; +2 margin)
PACE_BY = 1200    # bar by which the floor should be complete
PROBE_HOLD = 2    # bars a floor probe is held
HORIZON = 1436    # last bar by which every probe must be finished
BUY_SLIP = 40     # max_slippage_bps on ladder buys: do not chase a bounce
SELL_SLIP = 300   # max_slippage_bps on sells: make sure exits fill
DUST = True
MAX_IMPACT_BPS = 12
LOSS_BUDGET = 6   # USDC realized-loss budget for ladder entries
LOCK_L = 5.0      # USDC: bank the grind at this adjusted PnL, switch to RIDE
                  # (raised from 3.3 after a measured sweep 2026-12-01: at 5.0
                  # the dev window finishes +12.75 instead of +3.70, the
                  # robustness right tail (windows >= +6) grows 3/30 -> 4/30
                  # with the same +17.36 max, and the 2026-11-30 live tape
                  # replay improves +3.76 -> +5.66; 6.5+ collapsed the
                  # typical window and clipped the max)

# --- sleeve (ride) parameters ---
SLEEVE_LB = 60          # thrust lookback, bars
SLEEVE_THRUST = 260     # bps of thrust over the lookback needed in RIDE
                        # (measured: 150-220 bps thrusts fire on local tops in
                        # chop and bleed the bank; 260 fired nowhere in 32
                        # out-of-sample days, so the grind is untouched unless
                        # the day makes a genuinely historic move)
SLEEVE_THRUST_GRIND = 300  # bps needed while still grinding (rare, strong only)
SLEEVE_HIGH_N = 240     # close must clear the highest close of this many bars
SLEEVE_BUY_SLIP = 150   # breakouts gap up; allow the chase
SLEEVE_SL_BPS = 80      # hard stop on a sleeve position
SLEEVE_HOLD = 1200      # max bars a sleeve position is held
SLEEVE_TRAIL_EARLY = 60   # bps trailing stop while peak gain < TRAIL_SWITCH
SLEEVE_TRAIL = 200        # bps trailing stop after the trend confirms
TRAIL_SWITCH = 0.025      # peak gain at which the trail widens
SLEEVE_COOL = 10          # bars to wait after a sleeve exit
SLEEVE_RECOOL = 240       # bars to wait after a weak sleeve exit (< +0.5%)
STAGE = True              # enter the sleeve in two tranches
STAGE_GAIN = 0.01         # add the second tranche at +1% position gain
RIDE_FLOOR = 0.3          # USDC: stop for good if PnL falls back to this
SLEEVE_UNTIL = 1430       # last bar a sleeve entry may start


def make_strategy():
    st = {
        "k": -1,
        "closes": [],
        "first": None,
        "fills": 0,
        "probe": False,
        "mode": None,        # None | "ladder" | "sleeve"
        "peak": 0.0,         # peak gain of the current sleeve position
        "staged": False,     # second sleeve tranche already added
        "s_cool_until": -1,
        "last_sleeve_r": None,
        "start_cash": None,
        "lock": False,
        "ride": False,
        "stopped": False,
    }

    def urgent(k):
        if st["fills"] >= FLOOR:
            return False
        per = 3 if DUST else 2
        need = -(-(FLOOR - st["fills"]) // per)
        return HORIZON - k <= need * (PROBE_HOLD + 4) + 6

    def on_batch(state, batch):
        st["k"] += 1
        k = st["k"]
        if st["start_cash"] is None:
            st["start_cash"] = state.cash
        for f in batch["fills"]:
            if f["status"] == "filled":
                st["fills"] += 1
        if not batch["bars"]:
            return []
        close = int(batch["bars"][0]["c"])
        st["closes"].append(close)

        window = st["closes"][-L - 1:]
        drop_bps = 1e4 * (close / max(window) - 1)
        armed = 0
        for i in range(TIERS):
            if drop_bps <= -(X + i * STEP):
                armed = i + 1

        slice_u = SLICE * 1_000_000
        held = state.positions.get(SYM)
        if held is None:
            if st["mode"] == "sleeve":
                st["s_cool_until"] = k + (
                    SLEEVE_RECOOL if (st["last_sleeve_r"] is not None and st["last_sleeve_r"] < 0.005)
                    else SLEEVE_COOL)
            st["mode"] = None
            st["first"] = None
            st["probe"] = False
            st["peak"] = 0.0
            st["staged"] = False
            st["last_sleeve_r"] = None
        elif st["first"] is None:
            st["first"] = k
            if st["mode"] is None:
                st["mode"] = "ladder"

        # Bank check (v4 lock semantics): arm at LOCK_L adjusted PnL; a held
        # position is exited if PnL falls back to LOCK_L; once flat, RIDE.
        force_exit = False
        mtm = None
        if st["start_cash"] is not None:
            equity = state.cash + (state.value(SYM, held.qty) if held is not None else 0)
            mtm = (equity - st["start_cash"]) / 1e6
            left = max(0, FLOOR - st["fills"])
            adj = mtm - 0.15 * (-(-left // 3))
            if held is not None:
                v = state.value(SYM, held.qty)
                n_sl = max(1, round(held.cost / slice_u))
                chunk_u = int(v * min(1.0, EXIT_CHUNKS / n_sl))
                imp = state.impact_bps(SYM, chunk_u) if chunk_u > 0 else 0
                adj -= (v / 1e6) * (6 + imp) / 1e4 + 0.20
            if not st["lock"] and adj >= LOCK_L:
                st["lock"] = True
            if st["lock"]:
                if held is None:
                    st["ride"] = True
                elif adj <= LOCK_L:
                    force_exit = True
            if st["ride"] and mtm <= RIDE_FLOOR:
                st["stopped"] = True
                if held is not None and st["mode"] == "sleeve":
                    force_exit = True

        lb_hit = st["start_cash"] is not None \
            and state.cash - st["start_cash"] <= -int(LOSS_BUDGET * 1e6)

        if held is not None:
            value = state.value(SYM, held.qty)
            r = value / held.cost - 1.0
            age = k - st["first"]
            if st["mode"] == "sleeve":
                st["last_sleeve_r"] = r
                if r > st["peak"]:
                    st["peak"] = r
                trail = SLEEVE_TRAIL_EARLY if st["peak"] < TRAIL_SWITCH else SLEEVE_TRAIL
                exit_now = (
                    r <= -SLEEVE_SL_BPS / 1e4
                    or age >= SLEEVE_HOLD
                    or (st["peak"] > 0 and r <= st["peak"] - trail / 1e4)
                    or (urgent(k) and k < HORIZON)
                    or force_exit
                )
                if exit_now:
                    return [{"side": "sell", "symbol": SYM, "qty": held.qty,
                             "max_slippage_bps": SELL_SLIP}]
                if STAGE and not st["staged"] and r >= STAGE_GAIN \
                        and state.cash >= MIN_NOTIONAL:
                    st["staged"] = True
                    return [{"side": "buy", "symbol": SYM,
                             "notional_quote_units": int(state.cash * 0.97),
                             "max_slippage_bps": SLEEVE_BUY_SLIP}]
                return []
            # ladder / probe position
            max_age = PROBE_HOLD if st["probe"] else HOLD
            exit_now = (
                r >= TP_BPS / 1e4
                or r <= -SL_BPS / 1e4
                or age >= max_age
                or (urgent(k) and k < HORIZON)
                or force_exit
            )
            if exit_now and DUST and value >= MIN_NOTIONAL + 600_000 \
                    and round(held.cost / slice_u) <= EXIT_CHUNKS:
                keep = held.qty * 300_000 // value + 1
                return [{"side": "sell", "symbol": SYM, "qty": held.qty - keep,
                         "max_slippage_bps": SELL_SLIP}]
            if exit_now or (DUST and value < MIN_NOTIONAL // 10):
                n_slices = max(1, round(held.cost / slice_u))
                if n_slices <= EXIT_CHUNKS:
                    qty = held.qty
                else:
                    qty = held.qty * EXIT_CHUNKS // n_slices
                    if state.value(SYM, held.qty - qty) < MIN_NOTIONAL:
                        qty = held.qty
                return [{"side": "sell", "symbol": SYM, "qty": qty,
                         "max_slippage_bps": SELL_SLIP}]
            if not st["probe"] and armed > 0 and not st["lock"]:
                n_slices = round(held.cost / slice_u)
                if n_slices < min(armed, MAX_SLICES) and state.cash >= slice_u \
                        and state.impact_bps(SYM, slice_u) <= MAX_IMPACT_BPS:
                    return [{"side": "buy", "symbol": SYM,
                             "notional_quote_units": slice_u,
                             "max_slippage_bps": BUY_SLIP}]
            return []

        # --- flat ---
        if st["stopped"]:
            return []
        # ladder entry (grind phase only; the lock/ride turns it off)
        if armed > 0 and not st["lock"] and not lb_hit \
                and state.cash >= slice_u \
                and state.impact_bps(SYM, slice_u) <= MAX_IMPACT_BPS:
            st["mode"] = "ladder"
            return [{"side": "buy", "symbol": SYM,
                     "notional_quote_units": slice_u,
                     "max_slippage_bps": BUY_SLIP}]
        # sleeve breakout entry
        need = SLEEVE_THRUST if st["ride"] else SLEEVE_THRUST_GRIND
        if k >= st["s_cool_until"] and k <= SLEEVE_UNTIL \
                and len(st["closes"]) > SLEEVE_LB and not lb_hit:
            win = st["closes"][-SLEEVE_LB - 1:]
            hi_ok = len(st["closes"]) > SLEEVE_HIGH_N \
                and close >= max(st["closes"][-SLEEVE_HIGH_N - 1:])
            size = int(state.cash * 0.97)
            if STAGE:
                size = int(size * 0.5)
            if close >= max(win) and close / win[0] - 1 >= need / 1e4 and hi_ok \
                    and size >= MIN_NOTIONAL and state.cash >= size:
                st["mode"] = "sleeve"
                return [{"side": "buy", "symbol": SYM,
                         "notional_quote_units": size,
                         "max_slippage_bps": SLEEVE_BUY_SLIP}]
        # trade floor probes
        if st["fills"] < FLOOR and k < HORIZON - PROBE_HOLD - 3 and (
            st["fills"] + 1 < FLOOR * (k + 1) / PACE_BY or urgent(k)
        ):
            st["probe"] = True
            st["mode"] = "ladder"
            probe_u = int(101.5e6) if DUST else MIN_NOTIONAL
            return [{"side": "buy", "symbol": SYM,
                     "notional_quote_units": probe_u,
                     "max_slippage_bps": BUY_SLIP}]
        return []

    return on_batch


if __name__ == "__main__":
    makefun_bars.run(make_strategy())
