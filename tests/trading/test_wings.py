"""Wings: protective puts under naked short puts free margin without buy-backs."""
from datetime import datetime, timezone

import asyncio

import pytest

from src.trading import wings
from src.trading.domain import (
    Action,
    ExerciseStyle,
    Greeks,
    IntentKind,
    OptionContract,
    OrderLeg,
    Position,
    Quote,
    Right,
    TradeIntent,
)
from src.trading.risk.sanity import OrderContext, check_reduces_position
from src.trading import run, spreads
from src.trading.broker.base import OptionChain
from src.trading.broker.fake import FakeAdapter
from src.trading.journal import Journal
from src.trading.rolls import RollPlan
from src.trading.risk.sanity import check_reduces_position as reduces

NOW = datetime(2026, 11, 23, 16, 0, tzinfo=timezone.utc)
EXP = datetime(2026, 12, 31).date()


def xsp(k):
    return OptionContract(
        "XSP", EXP, float(k), Right.PUT, style=ExerciseStyle.EUROPEAN, cash_settled=True
    )


def q(c, bid, ask, und=660.0, delta=-0.15):
    return Quote(c, bid, ask, NOW, underlying_price=und, greeks=Greeks(delta))


SHORT = Position(xsp(620), -10, 3.0, 3.0)
QUOTES = {xsp(620).key: q(xsp(620), 2.9, 3.1)}
for k, ask in ((615, 2.3), (610, 1.8), (600, 1.1), (580, 0.5)):
    QUOTES[xsp(k).key] = q(xsp(k), ask - 0.1, ask, delta=-0.1)
CANDS = [xsp(k) for k in (580, 600, 610, 615)]


def test_best_wing_frees_the_most_net_margin():
    # Naked: max(15% x 660 - 40, 62) + 3 = 65/share -> $65k for 10. A $10 wide
    # spread needs $10k: frees $55k for $1.8k.
    cands = [
        c
        for c in CANDS
        if c.strike in wings.wing_strikes(xsp(620), 660.0, [580, 600, 610, 615])
    ]
    w = wings.best_wing(SHORT, 10, QUOTES, cands)
    assert w.long.strike == 610 and round(w.freed) == 55_000
    assert w.cost == pytest.approx(1800)
    assert w.net > 0 and w.efficiency > 20


def test_naked_puts_skips_shorts_with_a_wing():
    winged = [SHORT, Position(xsp(610), 10, 1.8, 1.8)]
    assert wings.naked_puts(winged, QUOTES) == []
    assert [(p.contract.key, n) for p, n in wings.naked_puts([SHORT], QUOTES)] == [
        (xsp(620).key, 10)
    ]


def test_choose_respects_budget_and_need():
    w = wings.best_wing(SHORT, 10, QUOTES, CANDS)
    assert wings.choose([w], need=10_000, budget=5_000) == [w]
    assert wings.choose([w], need=10_000, budget=1_000) == []  # too expensive today
    assert wings.choose([w], need=0, budget=5_000) == []


def test_wing_strikes_window():
    ks = wings.wing_strikes(xsp(620), 660.0, [500, 560, 580, 600, 615, 620, 625])
    # Within 15% below the price, and at least 1% of it under the short.
    assert ks == [580, 600]
    assert wings.wing_strikes(xsp(620), 660.0, [610, 613, 614]) == [610, 613]


def ctx(held):
    return OrderContext(now=NOW, quotes={}, positions=held)


def wing_intent(long_k=615, qty=10, short_key=None, action=Action.BUY):
    return TradeIntent(
        "w",
        wings.STRATEGY,
        IntentKind.HEDGE,
        (OrderLeg(xsp(long_k), action, qty),),
        "MARGIN_WING",
        NOW,
        risk_reducing=True,
        details={"wing_for": short_key or xsp(620).key},
    )


def test_gate_verifies_a_wing():
    held = {xsp(620).key: -10.0}
    assert check_reduces_position(wing_intent(), ctx(held)).passed
    bad = [
        wing_intent(qty=11),  # more than held short
        wing_intent(long_k=625),  # above the short: not a wing
        wing_intent(action=Action.SELL),  # selling puts is new risk
        wing_intent(short_key="XSP 2027-01-29 P 620"),  # nothing held there
    ]
    for i in bad:
        assert not check_reduces_position(i, ctx(held)).passed, i
    assert not check_reduces_position(wing_intent(), ctx({})).passed


# -- winged spreads stay together -------------------------------------------------

JAN = datetime(2027, 1, 29).date()


def xsp_at(k, exp):
    return OptionContract(
        "XSP", exp, float(k), Right.PUT, style=ExerciseStyle.EUROPEAN, cash_settled=True
    )


def journal_with_wing(tmp_path, long_key_strike=610):
    j = Journal(tmp_path / "j.db")
    [i] = wings.intents([wings.best_wing(SHORT, 10, QUOTES, [xsp(610)])], NOW)
    j.append("intents", i, key=i.intent_id)
    return j


def test_wing_pairs_use_only_the_bots_wings(tmp_path):
    j = journal_with_wing(tmp_path)
    wing = Position(xsp(610), 10, 1.8, 1.8)
    owner_hedge = Position(xsp(600), 10, 1.1, 1.1)
    pairs = wings.wing_pairs([SHORT, wing, owner_hedge], j)
    assert pairs == {xsp(620).key: wing}
    assert wings.wing_pairs([SHORT, owner_hedge], j) == {}  # hedge never paired


def roll_intent():
    return TradeIntent(
        "r",
        "assignment_guard",
        IntentKind.ROLL,
        (
            OrderLeg(xsp(620), Action.BUY, 10),
            OrderLeg(xsp_at(600, JAN), Action.SELL, 10),
        ),
        "DELTA",
        NOW,
        False,
        "chain",
        {"worst_price": -0.05},
    )


def test_roll_with_wing_moves_the_wing():
    wing = Position(xsp(610), 10, 1.8, 1.8)
    new_long = wings.new_wing(
        xsp(620), xsp(610), xsp_at(600, JAN), [580, 585, 590, 595]
    )
    assert new_long.key == xsp_at(590, JAN).key  # same $10 width below the new short
    old_q = q(xsp(610), 1.0, 1.1)
    new_q = q(xsp_at(590, JAN), 2.4, 2.5)
    i = wings.roll_with_wing(roll_intent(), wing, new_long, old_q, new_q)
    assert [(leg.action, leg.contract.key) for leg in i.legs] == [
        (Action.BUY, xsp(620).key),
        (Action.SELL, xsp_at(600, JAN).key),
        (Action.SELL, xsp(610).key),
        (Action.BUY, xsp_at(590, JAN).key),
    ]
    assert i.details["worst_price"] == pytest.approx(-0.05 + 1.5)  # 2.5 ask - 1.0 bid
    assert "wing_for" not in i.details  # not a wing purchase: normal roll checks
    dropped = wings.roll_with_wing(roll_intent(), wing, None, old_q, None)
    assert len(dropped.legs) == 3 and dropped.details["wing_dropped"]
    assert dropped.details["worst_price"] == pytest.approx(-1.05)


def test_engine_rolls_and_closes_a_winged_short_together():
    wing = Position(xsp(610), 10, 1.8, 1.8)
    b = FakeAdapter(account_id="DU1")
    asyncio.run(b.connect())
    b.set_chain(
        "XSP",
        [
            OptionChain(
                "XSP", "XSP", 100, (EXP, JAN), (580.0, 590.0, 600.0, 610.0, 620.0)
            )
        ],
    )
    b.set_quote(q(xsp(610), 1.0, 1.1))
    b.set_quote(q(xsp_at(590, JAN), 2.4, 2.5))
    plan = RollPlan("roll", "roll to XSP Jan 600", roll_intent())
    out = asyncio.run(run._keep_wing(b, plan, wing))  # pylint: disable=protected-access
    assert len(out.intent.legs) == 4 and "wing moved to" in out.reason
    close = RollPlan(
        "close",
        "no roll",
        TradeIntent(
            "c",
            "assignment_guard",
            IntentKind.CLOSE,
            (OrderLeg(xsp(620), Action.BUY, 10),),
            "GUARD_CLOSE",
            NOW,
            True,
        ),
    )
    out = asyncio.run(
        run._keep_wing(b, close, wing)
    )  # pylint: disable=protected-access
    assert [leg.action for leg in out.intent.legs] == [Action.BUY, Action.SELL]
    held = {xsp(620).key: -10.0, xsp(610).key: 10.0}
    assert reduces(out.intent, ctx(held)).passed  # the gate accepts the combo close


def test_restoration_close_takes_the_wing_along():
    wing = Position(xsp(610), 10, 1.8, 1.8)
    buy = TradeIntent(
        "m",
        "margin_restoration",
        IntentKind.CLOSE,
        (OrderLeg(xsp(620), Action.BUY, 10),),
        "MARGIN",
        NOW,
        True,
    )
    widened = spreads.as_spread_close(buy, {xsp(620).key: wing})
    assert [(leg.action, leg.contract.key) for leg in widened.legs] == [
        (Action.BUY, xsp(620).key),
        (Action.SELL, xsp(610).key),
    ]
