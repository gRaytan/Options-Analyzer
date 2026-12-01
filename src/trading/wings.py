"""Wings: free margin without buying options back (the owner's rule).

Under Reg-T a naked short put needs ``max(20% x S - OTM, 10% x K) + premium``
per share; a put credit spread (the same short with a long put below it, same
expiry) needs only the **width**. Buying a cheap put a few strikes under a
naked short ("a wing") therefore frees most of its margin for a fraction of
what buying the short back would cost, and it caps the crash loss too.

For each naked short put the best wing is the long strike with the most
**net Excess Liquidity gained** (margin freed - cost), among strikes 1-15% of
the underlying below the short. Wings are bought greediest first (the most
EL per dollar) until the gap to the restore target is covered or the day's
budget (``margin_floor.wing_budget_pct_nlv`` of NLV) is spent.

The engine buys wings on its own when margin is below the floor and
automatic buy-backs are off (``margin_floor.auto: false``); in an emergency
it still closes positions (faster and certain). Every wing goes through the
risk gate and the order ladder like any order.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Dict, List, Optional, Sequence

from src.trading.domain import (
    Action,
    IntentKind,
    OptionContract,
    OrderLeg,
    Position,
    Quote,
    TradeIntent,
)
from src.trading.risk.limits import exposures_from, pair_put_spreads
from src.trading.risk.margin_type import reg_t_short_option_margin

STRATEGY = "margin_restoration"
MIN_BELOW, MAX_BELOW = 0.01, 0.15  # wing strike: 1-15% of the underlying below
MIN_EFFICIENCY = 2.0  # at least $2 of margin freed per $1 spent


@dataclass(frozen=True)
class Wing:
    short: Position
    long: OptionContract
    quote: Quote
    contracts: int
    cost: float  # $ for all contracts, at the ask
    freed: float  # $ of margin requirement freed

    @property
    def net(self) -> float:
        return self.freed - self.cost

    @property
    def efficiency(self) -> float:
        return self.freed / self.cost if self.cost > 0 else float("inf")

    def to_dict(self) -> dict:
        return {
            "short": self.short.contract.key,
            "long": self.long.key,
            "contracts": self.contracts,
            "ask": self.quote.ask,
            "cost": self.cost,
            "freed": self.freed,
            "net": self.net,
        }


def naked_puts(positions: Sequence[Position], quotes: Dict[str, Quote]) -> List[tuple]:
    """(position, uncovered contracts) for each short put without a wing."""
    pos_by_key = {p.contract.key: p for p in positions}
    out = []
    for e, _pairs, left in pair_put_spreads(exposures_from(positions, quotes)):
        n = int(left + 1e-9)
        if n > 0:
            out.append((pos_by_key[e.contract.key], n))
    return out


def wing_strikes(short: OptionContract, underlying: float, strikes: Sequence[float]):
    lo = underlying * (1 - MAX_BELOW)
    hi = min(short.strike, underlying) - underlying * MIN_BELOW
    hi = min(hi, short.strike - 1e-9)
    return [k for k in strikes if lo <= k <= hi]


def best_wing(
    short: Position, contracts: int, quotes: Dict[str, Quote], candidates
) -> Optional[Wing]:
    """The wing (from quoted ``candidates`` contracts) that gains the most EL."""
    c = short.contract
    sq = quotes.get(c.key)
    if sq is None or sq.underlying_price is None:
        return None
    und = sq.underlying_price
    premium = sq.mid if sq.mid is not None else (short.market_price or 0.0)
    naked = reg_t_short_option_margin(c, und, premium) * contracts
    best = None
    for lc in candidates:
        q = quotes.get(lc.key)
        if q is None or not q.ask or q.ask <= 0:
            continue
        width = (c.strike - lc.strike) * c.multiplier * contracts
        freed = naked - width
        cost = q.ask * lc.multiplier * contracts
        if freed <= cost or freed / cost < MIN_EFFICIENCY:
            continue
        w = Wing(short, lc, q, contracts, cost, freed)
        if best is None or w.net > best.net:
            best = w
    return best


def choose(wings: Sequence[Wing], need: float, budget: float) -> List[Wing]:
    """Most EL per dollar first, until ``need`` is covered or ``budget`` is spent."""
    out, gained, spent = [], 0.0, 0.0
    for w in sorted(wings, key=lambda w: -w.efficiency):
        if gained >= need:
            break
        if spent + w.cost > budget:
            continue
        out.append(w)
        gained += w.net
        spent += w.cost
    return out


def intents(wings: Sequence[Wing], now: datetime) -> List[TradeIntent]:
    out = []
    for w in wings:
        iid = f"wing-{w.long.key}-{now:%Y%m%d}".replace(" ", "_")
        out.append(
            TradeIntent(
                iid,
                STRATEGY,
                IntentKind.HEDGE,
                (OrderLeg(w.long, Action.BUY, w.contracts),),
                "MARGIN_WING",
                now,
                risk_reducing=True,
                details={"wing_for": w.short.contract.key, **w.to_dict()},
            )
        )
    return out


def put_contract(short: OptionContract, strike: float) -> OptionContract:
    """A put like ``short`` (same root, expiry, class) at another strike."""
    return replace(short, strike=float(strike))


# -- managing winged spreads ------------------------------------------------------


def wing_longs(journal) -> set:
    """Keys of the long puts the bot bought as wings (from its own intents)."""
    out = set()
    for r in journal.read("intents"):
        i = r.data
        if getattr(i, "trigger", "") == "MARGIN_WING":
            out.update(leg.contract.key for leg in i.legs if leg.action is Action.BUY)
    return out


def wing_pairs(positions: Sequence[Position], journal) -> Dict[str, Position]:
    """short-put key -> its wing (a long put the bot bought under it).

    Any short put can have a wing (most are the owner's older positions); only
    longs the bot bought as wings are paired, never the owner's own puts.
    """
    from src.trading.spreads import (  # pylint: disable=import-outside-toplevel
        pair_spreads,
    )

    mine = wing_longs(journal)
    if not mine:
        return {}
    pool = [
        p
        for p in positions
        if isinstance(p.contract, OptionContract)
        and (p.quantity < 0 or p.contract.key in mine)
    ]
    return pair_spreads(pool)


def new_wing(
    old_short: OptionContract,
    wing: OptionContract,
    new_short: OptionContract,
    strikes: Sequence[float],
) -> Optional[OptionContract]:
    """The wing for the rolled short: same width below it, at a listed strike."""
    target = new_short.strike - (old_short.strike - wing.strike)
    below = [k for k in strikes if k <= target + 1e-9]
    if not below:
        return None
    return replace(new_short, strike=float(max(below)))


def roll_with_wing(
    intent: TradeIntent,
    wing: Position,
    new_long: Optional[OptionContract],
    old_wing_quote: Optional[Quote],
    new_wing_quote: Optional[Quote],
) -> TradeIntent:
    """Widen a short-put roll (buy old, sell new) so the wing moves with it.

    With the new wing quoted: one 4-leg combo (also sell the old wing, buy
    the new one), so the rolled short is never naked. Its worst price allows
    the wing's cost difference on top of the roll's minimum credit. Without
    a quote for the new wing, the old wing is sold in the same combo (nothing
    left orphaned) and ``details["wing_dropped"]`` says so.
    """
    qty = intent.legs[0].quantity
    legs = list(intent.legs) + [OrderLeg(wing.contract, Action.SELL, qty)]
    details = {**intent.details, "wing_old": wing.contract.key}
    worst = details.get("worst_price")
    old_bid = (old_wing_quote.bid or 0.0) if old_wing_quote else 0.0
    if new_long is not None and new_wing_quote is not None and new_wing_quote.ask:
        legs.append(OrderLeg(new_long, Action.BUY, qty))
        details["wing_new"] = new_long.key
        if worst is not None:
            details["worst_price"] = worst + max(0.0, new_wing_quote.ask - old_bid)
    else:
        details["wing_dropped"] = True
        if worst is not None:
            details["worst_price"] = worst - old_bid  # selling the wing adds credit
    return replace(intent, legs=tuple(legs), details=details)
