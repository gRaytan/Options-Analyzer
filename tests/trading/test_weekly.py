"""Weekly report after the week's last session."""
from datetime import date, datetime, timedelta, timezone

import pytest

from src.trading import run, weekly
from src.trading.calendars import MarketCalendar
from src.trading.config import TradingConfig
from src.trading.domain import (
    AccountSnapshot,
    Action,
    Fill,
    OptionContract,
    Right,
)
from src.trading.journal import Journal
from src.trading.spikes import SpikeWatch, stock_spikes
from src.trading import wings
from tests.trading.test_wings import QUOTES, SHORT, xsp

FRI = date(2026, 12, 4)
TS = datetime(2026, 12, 2, 16, 0, tzinfo=timezone.utc)
CALL = OptionContract("SPY", date(2027, 1, 15), 720, Right.CALL)


class Notes:
    def __init__(self):
        self.sent = []

    def notify(self, level, key, title, message):
        self.sent.append((level, key, title, message))

    async def anotify(self, *a):
        self.notify(*a)


def test_last_session_of_week():
    cal = MarketCalendar()
    assert weekly.last_session_of_week(FRI, cal)
    assert not weekly.last_session_of_week(FRI - timedelta(days=1), cal)
    # Good Friday 2027 (Mar 26): Thursday is the week's last session.
    assert weekly.last_session_of_week(date(2027, 3, 25), cal)


def journal(tmp_path):
    j = Journal(tmp_path / "j.db")
    j.append("fills", Fill("e1", "o1", CALL, Action.SELL, 2, 1.85, TS, 1.3))
    j.append("fills", Fill("e2", "o2", CALL, Action.BUY, 1, 0.40, TS, 0.65))
    old = TS - timedelta(days=10)  # last week: not counted this week
    j.append("fills", Fill("e0", "o0", CALL, Action.SELL, 1, 5.0, old, 0.65))
    j.append(
        "external_trades",
        {
            "action": "sell",
            "symbol": "META",
            "contracts": 6,
            "price": 5.0,
            "date": "2026-12-03",
            "trade_id": "x",
            "expiry": "2027-01-15",
            "strike": 700,
        },
    )
    for el in (48_000.0, 41_000.0, 52_000.0):
        j.append(
            "account_snapshot",
            AccountSnapshot("U1", TS, 357_000, el, 300_000, 310_000, 40_000),
        )
    [w] = wings.intents([wings.best_wing(SHORT, 10, QUOTES, [xsp(610)])], TS)
    j.append("intents", w, key=w.intent_id)
    SpikeWatch(j).new(stock_spikes("SPY", 612, 600, 10, True, False), TS)
    return j


def test_build_and_message(tmp_path):
    r = weekly.build(journal(tmp_path), FRI, goal=5000)
    # 2 x 1.85 x 100 - 1 x 0.40 x 100 - fees 1.95 + META 6 x 5.00 x 100
    assert r["week_income"] == pytest.approx(370 - 40 - 1.95 + 3000)
    assert (r["el_start"], r["el_end"], r["el_low"]) == (48_000, 52_000, 41_000)
    assert r["wings"] == 1 and r["wing_cost"] == pytest.approx(1800)
    assert r["spikes"] == 1
    text = weekly.message(r)
    assert "this week: $3,328" in text and "of the $5,000 goal" in text
    assert "$48,000 -> $52,000 (low $41,000)" in text and "wings): 1" in text


def test_engine_sends_it_once_on_the_last_session(tmp_path):
    j = journal(tmp_path)
    n = Notes()
    cfg = TradingConfig(income_goal_monthly=5000)
    assert (
        run._weekly_report(j, cfg, n, today=FRI - timedelta(days=1)) is None
    )  # Thursday
    assert run._weekly_report(j, cfg, n, today=FRI) is not None
    assert run._weekly_report(j, cfg, n, today=FRI) is None  # once
    [(level, _, title, _)] = n.sent
    assert level == "report" and title == "Weekly report, week of 2026-11-30"
