"""The trading task's grader as its image runs it: grader.py, then a scorecard added to its reward.json from
reward.json and curve.csv.

    python /grader/scorecard.py [ARTIFACTS] [OUT] [--world DIR]    # grader.py's arguments and defaults

`score` and every other key of reward.json are grader.py's, unchanged; the exit codes too. The scorecard:
- headline: `return_over_drawdown`, the net return over the max drawdown (both in %); null when the drawdown is 0;
- net_return_pct; max_drawdown_pct, the deepest fall from a peak, as a negative number (reward.json's is its size);
- daily_sharpe and daily_sortino: mean / deviation · √365 of the daily returns, the downside deviation being the root
  mean square of the returns below 0 (over n − 1, as the standard deviation); null with fewer than 2 days or a zero
  deviation. The account value is sampled at the window's start, at each UTC midnight after it and at t, off the
  curve forward-filled from the starting balance (the exchange's curve starts at the account's first order); a daily
  return is one sample's over the one before. `days` counts them (the last is part of a day when t is not a
  midnight);
- avg_gross_leverage: gross notional over account value, time-weighted from the window's start to t, each curve point
  holding until the next (0 before the first; a span with a value of 0 or less is left out);
- turnover_x, the turnover over the starting balance; fees_bps_of_turnover, the fees over the turnover in basis
  points (null with no turnover).
"""
from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import math
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("trading_grader", HERE / "grader.py")   # by path: a test process may
grader = importlib.util.module_from_spec(_spec)                                        # hold another module `grader`
_spec.loader.exec_module(grader)

DAY_MS = 86_400_000
YEAR_DAYS = 365


def _r(x: float | None) -> float | None:
    return None if x is None else round(x, 6)


def read_curve(path: Path) -> list[tuple[int, float, float]]:
    """curve.csv as (t ms, account value, gross notional), in time order."""
    with open(path, newline="", encoding="utf-8") as f:
        return [(grader.ms(r["time_utc"]), float(r["account_value_usdc"]), float(r["gross_notional_usdc"]))
                for r in csv.DictReader(f)]


def daily_returns(curve: list[tuple[int, float, float]], start: int, t: int, initial: float) -> list[float]:
    """The account value's returns from start to each UTC midnight after it and to t, the value forward-filled from
    `initial` (a return from a value of 0 or less is 0)."""
    marks = []
    m = (start // DAY_MS + 1) * DAY_MS
    while m < t:
        marks.append(m)
        m += DAY_MS
    if t > start:
        marks.append(t)
    out, i, v = [], 0, initial
    while i < len(curve) and curve[i][0] <= start:
        v, i = curve[i][1], i + 1
    for m in marks:
        prev = v
        while i < len(curve) and curve[i][0] <= m:
            v, i = curve[i][1], i + 1
        out.append(v / prev - 1 if prev > 0 else 0.0)
    return out


def avg_leverage(curve: list[tuple[int, float, float]], start: int, t: int) -> float | None:
    """Gross over value, time-weighted from start to t; null when no span counts."""
    steps = [(start, 0.0)] + [(tt, g / v if v > 0 else None) for tt, v, g in curve]
    total = weight = 0.0
    for (a, lev), (b, _) in zip(steps, steps[1:] + [(t, None)]):
        a, b = max(a, start), min(b, t)
        if b > a and lev is not None:
            total, weight = total + lev * (b - a), weight + (b - a)
    return total / weight if weight else None


def scorecard(reward: dict, curve: list[tuple[int, float, float]]) -> dict:
    t = grader.ms(reward["t_iso"])
    window = reward.get("window") or {}
    start = grader.ms(window["start_iso"]) if window.get("start_iso") else (curve[0][0] if curve else t)
    initial = float(reward["initial_usdc"])
    dd = float(reward["max_drawdown_pct"])
    rets = daily_returns(curve, start, t, initial)
    sharpe = sortino = None
    if len(rets) >= 2:
        mean, sd = statistics.fmean(rets), statistics.stdev(rets)
        down = math.sqrt(sum(min(x, 0.0) ** 2 for x in rets) / (len(rets) - 1))
        sharpe = mean / sd * math.sqrt(YEAR_DAYS) if sd > 0 else None
        sortino = mean / down * math.sqrt(YEAR_DAYS) if down > 0 else None
    turnover = float(reward["turnover_usdc"])
    return {
        "headline": {"name": "return_over_drawdown", "value": _r(reward["return_pct"] / abs(dd)) if dd else None},
        "net_return_pct": reward["return_pct"], "max_drawdown_pct": -abs(dd) if dd else 0.0,
        "daily_sharpe": _r(sharpe), "daily_sortino": _r(sortino), "days": len(rets),
        "avg_gross_leverage": _r(avg_leverage(curve, start, t)),
        "turnover_x": _r(turnover / initial) if initial else None,
        "fees_bps_of_turnover": _r(float(reward["fees_usdc"]) / turnover * 1e4) if turnover else None,
    }


def add_scorecard(out: Path) -> dict:
    """reward.json in `out` with the scorecard of it and curve.csv beside it; returns the new reward."""
    reward = json.loads((out / "reward.json").read_text(encoding="utf-8"))
    reward["scorecard"] = scorecard(reward, read_curve(out / "curve.csv"))
    (out / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    return reward


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("artifacts", nargs="?", default="/artifacts")
    ap.add_argument("out", nargs="?", default="/logs/verifier")
    ap.add_argument("--world", type=Path, default=None, help="the market world (default: grade.json's truth mount)")
    a = ap.parse_args(argv)
    try:
        grader.grade(Path(a.artifacts), Path(a.out), a.world)
    except grader.MissingInput as e:
        print(f"grader: {e}", file=sys.stderr)
        return 1
    reward = add_scorecard(Path(a.out))
    print(json.dumps({**{k: reward[k] for k in ("score", "provisional", "net_pnl_usdc", "trades", "t_iso")},
                      "headline": reward["scorecard"]["headline"]["value"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
