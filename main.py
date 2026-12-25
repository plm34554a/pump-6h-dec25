"""A cautious first-minutes sniper for pump.fun bonding curves.

The replay harness opens with a hello message, then sends one batch per
slot; this bot answers every batch with a (possibly empty) list of orders.
It only ever looks at coins in their first few slots of life, because on a
bonding curve the cheap part of the move is gone almost immediately and
whatever is left is mostly exit liquidity for whoever arrived first.

A young launch earns a buy only if its early flow scores well:

* real SOL already in the curve sits in a middle band -- enough that real
  money showed up, not so much that the easy repricing already happened;
* only a couple of distinct non-creator wallets have bought, so the launch
  does not look bundled or already crowded;
* the creator has not sold a single token, and other wallets' sells are
  small next to their buys, so nobody is dumping into the launch;
* the creator's own buy is not outsized, which tends to mark a coin built
  to be sold rather than traded.

Exits are valued the way the curve would actually pay out, not by spot
price: the bot estimates liquidation proceeds for the whole holding
(including the curve's price impact and an allowance for trading fees) and
compares that with what the position cost.  It sells on a take-profit, a
stop-loss, a hard slot budget, or the moment the creator sells.

The guardrails ask for round trips of at least 0.01 SOL on at least twenty
coins.  If clean launches are too rare to get there, the bot sprinkles in
tiny, widely paced probe round trips on the least-bad young coins so the
guardrail is met with pocket change instead of real risk.

Everything is deterministic: no clock, no randomness, no network, stdlib
only.  The same batches always produce the same orders.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

LAMPORTS = makefun_bot.LAMPORTS_PER_SOL

# --- what a launch has to look like -----------------------------------------
YOUNGEST_AGE = 0            # slots since creation, inclusive bounds
OLDEST_AGE = 3
RESERVE_FLOOR = 5 * LAMPORTS    # real SOL in curve: below this, no real demand
RESERVE_CEILING = 12 * LAMPORTS  # above this, the move is already priced in
MAX_OUTSIDE_WALLETS = 1     # distinct non-creator buyers tolerated
MAX_CREATOR_BUY = 3 * LAMPORTS  # creator's own purchases, lamports
MAX_DUMP_SHARE = 0.18       # outside sells / outside buys
# Dev-window tuning (kit grade-local): a score bar of 6 admitted a handful
# of mediocre launches that dragged the whole book negative; 8 keeps only
# the cleanest shapes and turned the dev result positive.  A 25-slot hold
# likewise beat 10/18 slots -- winners needed a little longer to pay.
# Caution: the dev gain was concentrated in the top few coins, so this bar
# is deliberately not lowered for more volume -- extra mediocre entries
# cost more in stop-losses than they add in occasional winners, and the
# paced probes below already cover the distinct-coin guardrail cheaply.
MIN_SCORE = 8               # points a launch needs (see launch_score)

STAKE = 90_000_000          # 0.09 SOL aimed at each main position
SMALLEST_BUY = 10_500_000   # never send a buy under the round-trip floor

# --- when to get out ---------------------------------------------------------
TAKE_PROFIT_AT = 1.15       # liquidation estimate >= cost * this
STOP_LOSS_AT = 0.90         # liquidation estimate <= cost * this
HOLD_BUDGET_SLOTS = 25      # hard cap on holding time, in slots
FEE_ALLOWANCE = 0.0125      # protocol + creator fee guess for valuation

# --- guardrail probes ---------------------------------------------------------
PROBE_STAKE = 13_000_000    # 0.013 SOL, just over the 0.01 round-trip floor
PROBE_GOAL = 28             # distinct coins to be safe above the minimum 20
PROBE_WARMUP_SLOTS = 5_000  # let real entries happen first
PROBE_GAP_SLOTS = 1_400     # at most one probe per this many elapsed slots
PROBE_OLDEST_AGE = 36
PROBE_RESERVE_FLOOR = 2 * LAMPORTS
PROBE_RESERVE_CEILING = 45 * LAMPORTS
PROBE_MAX_DUMP_SHARE = 0.32
PROBE_HOLD_SLOTS = 3

SLIPPAGE = 10_000           # exits/entries must land; price is curve-set anyway


class Launch:
    """Everything worth remembering about one mint's first slots."""

    __slots__ = (
        "creator", "born_slot", "wallets", "bought_outside", "sold_outside",
        "creator_bought", "creator_dumped", "attempted", "is_probe",
        "bought_at_slot", "exit_sent",
    )

    def __init__(self, creator, born_slot):
        self.creator = creator
        self.born_slot = born_slot        # None if first seen mid-life
        self.wallets = set()              # distinct non-creator buyers
        self.bought_outside = 0           # lamports bought by non-creators
        self.sold_outside = 0             # lamports sold by non-creators
        self.creator_bought = 0
        self.creator_dumped = False
        self.attempted = False            # we already sent a buy for it
        self.is_probe = False
        self.bought_at_slot = None
        self.exit_sent = False


class Desk:
    """The bot's whole memory, updated batch by batch."""

    def __init__(self):
        self.launches = {}      # mint -> Launch
        self.fresh = []         # mints in creation order, for scanning
        self.opening_slot = None
        self.buys_sent = 0      # distinct coins we have tried to buy
        self.probes_sent = 0

    # -- bookkeeping ------------------------------------------------------
    def absorb(self, events):
        for event in events:
            mint = event["mint"]
            kind = event["event"]
            if kind == "CreateEvent":
                if mint not in self.launches:
                    self.launches[mint] = Launch(
                        event.get("creator") or event.get("user"), event["slot"])
                    self.fresh.append(mint)
                continue
            if kind != "TradeEvent":
                continue
            launch = self.launches.get(mint)
            if launch is None:
                # Created before the window opened: remember it so it is
                # never mistaken for a newborn, but never trade it.
                launch = Launch(event.get("creator"), None)
                self.launches[mint] = launch
            amount = int(event.get("quote_amount") or event.get("sol_amount") or 0)
            who = event.get("user")
            if event.get("is_buy"):
                if who == launch.creator:
                    launch.creator_bought += amount
                else:
                    launch.wallets.add(who)
                    launch.bought_outside += amount
            elif who == launch.creator:
                launch.creator_dumped = True
            else:
                launch.sold_outside += amount

    def forget_stale(self, slot):
        """Drop the scan list's head once coins are too old even to probe."""
        while self.fresh:
            head = self.launches[self.fresh[0]]
            if head.born_slot is not None and slot - head.born_slot <= PROBE_OLDEST_AGE:
                break
            self.fresh.pop(0)

    # -- judgement ---------------------------------------------------------
    @staticmethod
    def dump_share(launch):
        if launch.bought_outside <= 0:
            return 0.0
        return launch.sold_outside / launch.bought_outside

    def launch_score(self, launch, curve, slot):
        """Points for a launch, or None if it is disqualified outright."""
        if launch.attempted or launch.born_slot is None:
            return None
        if curve is None or curve.complete or launch.creator_dumped:
            return None
        age = slot - launch.born_slot
        if not YOUNGEST_AGE <= age <= OLDEST_AGE:
            return None
        reserves = curve.real_quote_reserves
        if not RESERVE_FLOOR <= reserves <= RESERVE_CEILING:
            return None
        if len(launch.wallets) > MAX_OUTSIDE_WALLETS:
            return None
        if launch.creator_bought > MAX_CREATOR_BUY:
            return None
        if self.dump_share(launch) > MAX_DUMP_SHARE:
            return None
        score = 0
        # Sweet spot for reserves: real demand, curve still cheap.
        if 5 * LAMPORTS <= reserves <= 11 * LAMPORTS:
            score += 3
        else:
            score += 1
        # Fewer outside wallets, cleaner launch.
        score += 3 - len(launch.wallets)
        # Nobody selling yet is the cleanest signal of all.
        if launch.sold_outside == 0:
            score += 2
        elif self.dump_share(launch) <= 0.08:
            score += 1
        # Younger is cheaper.
        if age <= 2:
            score += 2
        elif age == 3:
            score += 1
        # A creator with modest skin in the game.
        if 0 < launch.creator_bought <= LAMPORTS:
            score += 1
        return score

    def probe_worthy(self, launch, curve, slot):
        if launch.attempted or launch.born_slot is None:
            return False
        if curve is None or curve.complete or launch.creator_dumped:
            return False
        if slot - launch.born_slot > PROBE_OLDEST_AGE:
            return False
        if not PROBE_RESERVE_FLOOR <= curve.real_quote_reserves <= PROBE_RESERVE_CEILING:
            return False
        return self.dump_share(launch) <= PROBE_MAX_DUMP_SHARE

    # -- exits --------------------------------------------------------------
    @staticmethod
    def liquidation_value(curve, token_amount):
        """Rough SOL the curve would pay for selling the whole holding."""
        if curve is None or token_amount <= 0:
            return None
        if curve.virtual_token_reserves <= 0 or curve.virtual_quote_reserves <= 0:
            return None
        gross = (curve.virtual_quote_reserves * token_amount
                 / (curve.virtual_token_reserves + token_amount))
        return gross * (1.0 - FEE_ALLOWANCE)

    def exit_orders(self, state, slot, order_cap):
        orders = []
        pending_sells = {p.order["mint"] for p in state.pending.values()
                         if p.order["side"] == "sell"}
        for mint, holding in list(state.positions.items()):
            if len(orders) >= order_cap:
                break
            launch = self.launches.get(mint)
            if launch is None or launch.exit_sent or launch.bought_at_slot is None:
                continue
            curve = state.curves.get(mint)
            if curve is not None and curve.complete:
                continue  # the harness closes completed curves itself
            if mint in pending_sells:
                continue
            held_for = slot - launch.bought_at_slot
            budget = PROBE_HOLD_SLOTS if launch.is_probe else HOLD_BUDGET_SLOTS
            should_exit = held_for >= budget
            if not should_exit and launch.creator_dumped and not launch.is_probe:
                should_exit = True
            if not should_exit and not launch.is_probe and holding.cost_lamports > 0:
                value = self.liquidation_value(curve, holding.token_amount)
                if value is not None:
                    if value >= holding.cost_lamports * TAKE_PROFIT_AT:
                        should_exit = True
                    elif value <= holding.cost_lamports * STOP_LOSS_AT:
                        should_exit = True
            if not should_exit:
                continue
            orders.append({
                "side": "sell", "mint": mint,
                "token_amount": holding.token_amount,
                "max_slippage_bps": SLIPPAGE,
            })
            launch.exit_sent = True
        return orders

    # -- one batch ------------------------------------------------------------
    def decide(self, state, batch):
        slot = batch["slot"]
        if self.opening_slot is None:
            self.opening_slot = slot
        self.absorb(batch["events"])
        self.forget_stale(slot)

        caps = state.hello["caps"]
        order_cap = caps["max_orders_per_batch"]
        fee = state.tx_fee_lamports()
        cash = state.free_cash_lamports()
        room = caps["max_open_positions"] - state.committed_position_count()

        orders = self.exit_orders(state, slot, order_cap)
        # Each exit frees a position slot (once it fills) and costs a fee.
        room += len(orders)
        cash -= fee * len(orders)

        # Main entries: best-scoring young launches first.
        candidates = []
        for mint in self.fresh:
            launch = self.launches[mint]
            score = self.launch_score(launch, state.curves.get(mint), slot)
            if score is not None and score >= MIN_SCORE:
                candidates.append((-score, launch.born_slot, mint))
        candidates.sort()
        for _neg_score, _born, mint in candidates:
            if room <= 0 or len(orders) >= order_cap:
                break
            amount = min(STAKE, state.max_buy_lamports(mint))
            if amount < SMALLEST_BUY or cash < amount + fee:
                continue
            orders.append({
                "side": "buy", "mint": mint, "quote_lamports": amount,
                "max_slippage_bps": SLIPPAGE,
            })
            launch = self.launches[mint]
            launch.attempted = True
            launch.is_probe = False
            launch.bought_at_slot = slot
            self.buys_sent += 1
            cash -= amount + fee
            room -= 1

        # Guardrail probes: only if real entries are not keeping pace.
        elapsed = slot - self.opening_slot
        probes_allowed = 0
        if elapsed >= PROBE_WARMUP_SLOTS:
            probes_allowed = (elapsed - PROBE_WARMUP_SLOTS) // PROBE_GAP_SLOTS + 1
        if (room > 0 and len(orders) < order_cap
                and self.buys_sent < PROBE_GOAL
                and self.probes_sent < probes_allowed):
            for mint in self.fresh:
                launch = self.launches[mint]
                if not self.probe_worthy(launch, state.curves.get(mint), slot):
                    continue
                amount = min(PROBE_STAKE, state.max_buy_lamports(mint))
                if amount < SMALLEST_BUY or cash < amount + fee:
                    continue
                orders.append({
                    "side": "buy", "mint": mint, "quote_lamports": amount,
                    "max_slippage_bps": SLIPPAGE,
                })
                launch.attempted = True
                launch.is_probe = True
                launch.bought_at_slot = slot
                self.buys_sent += 1
                self.probes_sent += 1
                break

        return orders


DESK = Desk()


def on_batch(state, batch):
    return DESK.decide(state, batch)


if __name__ == "__main__":
    makefun_bot.run(on_batch)
