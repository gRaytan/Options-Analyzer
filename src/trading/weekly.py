"""Weekly report: Friday after the close (the week's last session).

One message with:

* **Income**: net option premium this week (sold - bought back - fees, plus
  calls recorded at the other broker) and this month against the monthly
  goal (``income_goal_monthly``).
* **Margin**: Excess Liquidity at the start and end of the week and its low.
* **Wings**: protective puts bought this week and what they cost.
* **Spikes**: real-time triggers this week.
* **Premium timing**: hit rates of the graded sell / wait calls so far.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Optional

from src.trading import metrics, premium
from src.trading.domain import OptionContract

WEEK_DAYS = 7


def week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def last_session_of_week(day: date, calendar) -> bool:
    """True when no later session falls in the same ISO week."""
    d = day + timedelta(days=1)
    while d.isocalendar()[1] == day.isocalendar()[1]:
        if calendar.session(d) is not None:
            return False
        d += timedelta(days=1)
    return True


def _since(day: date) -> datetime:
    from src.trading.scheduler import ET  # pylint: disable=import-outside-toplevel

    return datetime.combine(day, time(0, 0), tzinfo=ET)


def option_cash(fills, external, start: date, end: date) -> float:
    """Net option premium in [start, end]: sells minus buys minus fees."""
    total = 0.0
    for f in fills:
        if not isinstance(f.contract, OptionContract):
            continue
        if not start <= f.ts.date() <= end:
            continue
        total += -f.action.sign * f.price * f.quantity * f.contract.multiplier
        total -= f.commission
    for r in external:
        d = str(r.get("date", ""))
        if not start.isoformat() <= d <= end.isoformat():
            continue
        if r.get("action") == "sell":
            total += float(r["price"]) * 100 * int(r.get("contracts", 0))
        elif r.get("action") == "buy":
            total -= float(r.get("price", 0)) * 100 * int(r.get("contracts", 0) or 0)
    return total


def build(journal, today: date, goal: float = 0.0) -> dict:
    start = week_start(today)
    fills = [r.data for r in journal.read("fills", since=_since(start))]
    external = [r.data for r in journal.read("external_trades")]
    week = option_cash(fills, external, start, today)
    m = metrics.compute(journal, today=today)
    month_key = today.strftime("%Y-%m")
    month = metrics.income_by_month(m.months, external).get(month_key, 0.0)
    snaps = [r.data for r in journal.read("account_snapshot", since=_since(start))]
    els = [s.excess_liquidity for s in snaps]
    wings = [
        r.data
        for r in journal.read("intents", since=_since(start))
        if getattr(r.data, "trigger", "") == "MARGIN_WING"
    ]
    spikes = [r.data for r in journal.read("spike_events", since=_since(start))]
    scans = [r.data for r in journal.read("scan_results")]
    timing = premium.summary(premium.outcomes(premium.daily_series(scans)))
    return {
        "week_of": start.isoformat(),
        "date": today.isoformat(),
        "week_income": week,
        "month_income": month,
        "goal": goal,
        "el_start": els[0] if els else None,
        "el_end": els[-1] if els else None,
        "el_low": min(els) if els else None,
        "wings": len(wings),
        "wing_cost": sum(float(w.details.get("cost", 0.0)) for w in wings),
        "spikes": len(spikes),
        "timing": timing,
    }


def _money(v: Optional[float]) -> str:
    return "n/a" if v is None else f"${v:,.0f}"


def message(r: dict) -> str:
    lines = [f"Option income this week: {_money(r['week_income'])}."]
    if r["goal"]:
        pct = r["month_income"] / r["goal"] if r["goal"] else 0
        lines.append(
            f"This month: {_money(r['month_income'])} of the {_money(r['goal'])} goal ({pct:.0%})."
        )
    else:
        lines.append(f"This month: {_money(r['month_income'])}.")
    lines.append(
        f"Excess Liquidity: {_money(r['el_start'])} -> {_money(r['el_end'])} "
        f"(low {_money(r['el_low'])})."
    )
    if r["wings"]:
        lines.append(
            f"Protective puts bought (wings): {r['wings']}, cost {_money(r['wing_cost'])}."
        )
    lines.append(f"Spikes caught: {r['spikes']}.")
    for d in ("sell", "wait"):
        t = r["timing"][d]
        if t["hit_rate"] is not None:
            lines.append(
                f"Timing, {d} calls: {t['hit_rate']:.0%} right ({t['right']} of {t['right'] + t['wrong']})."
            )
    return "\n".join(lines)
