"""The trading grader's scorecard (tasks/trading/grader/scorecard.py): its numbers on a hand-made reward.json and
curve.csv, and the image's entry on an account that never traded, over a made-up two-coin world
(tests/support/hl_support.py), with grader.py's reward left as it was. No Docker."""
import csv
import importlib.util
import json
import math
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
GRADER = ROOT / "src" / "rgym_trading_preview" / "tasks" / "trading" / "grader"


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def sc():
    return load("trading_scorecard", GRADER / "scorecard.py")


def write_curve(out: Path, rows) -> None:
    with open(out / "curve.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["time_utc", "account_value_usdc", "gross_notional_usdc"])
        w.writerows(rows)


def test_the_scorecard_of_three_days(sc, tmp_path):
    # flat to 12:00, then 2x to midnight (1,000 to 1,100); flat to 06-03 06:00, then 2x to the end (1,100 to 1,045)
    write_curve(tmp_path, [("2026-06-01T12:00:00.000Z", "1000", "2000"), ("2026-06-02T00:00:00.000Z", "1100", "0"),
                           ("2026-06-03T06:00:00.000Z", "990", "1980"), ("2026-06-04T00:00:00.000Z", "1045", "0")])
    reward = {"score": 0.045, "return_pct": 4.5, "max_drawdown_pct": 10.0, "initial_usdc": 1000.0,
              "turnover_usdc": 8000.0, "fees_usdc": 3.6, "t_iso": "2026-06-04T00:00:00.000Z",
              "window": {"start_iso": "2026-06-01T00:00:00Z", "end_iso": "2026-06-04T00:00:00Z"}}
    (tmp_path / "reward.json").write_text(json.dumps(reward))
    card = sc.add_scorecard(tmp_path)["scorecard"]
    assert json.loads((tmp_path / "reward.json").read_text()) == {**reward, "scorecard": card}
    r = [0.1, 0.0, -0.05]                       # at 06-02 and 06-03 midnight (forward-filled) and at t
    mean = sum(r) / 3
    sd = math.sqrt(sum((x - mean) ** 2 for x in r) / 2)
    assert card["headline"] == {"name": "return_over_drawdown", "value": pytest.approx(0.45)}
    assert (card["net_return_pct"], card["max_drawdown_pct"], card["days"]) == (4.5, -10.0, 3)
    assert card["daily_sharpe"] == pytest.approx(mean / sd * math.sqrt(365), abs=1e-5)
    assert card["daily_sortino"] == pytest.approx(mean / math.sqrt(0.05 ** 2 / 2) * math.sqrt(365), abs=1e-5)
    assert card["avg_gross_leverage"] == pytest.approx((2 * 12 + 2 * 18) / 72, abs=1e-6)
    assert (card["turnover_x"], card["fees_bps_of_turnover"]) == (8.0, pytest.approx(4.5))


def test_the_image_entry_adds_a_scorecard_to_an_account_that_never_traded(sc, tmp_path):
    support = load("trading_hl_support", ROOT / "tests" / "support" / "hl_support.py")
    world = support.write_world(tmp_path / "world")
    art, out = tmp_path / "artifacts", tmp_path / "out"
    art.mkdir()
    (art / "grade.json").write_text(json.dumps({
        "agent": "a0", "checkpoint": {"id": "ck-final", "t_iso": "2026-06-24T12:00:00Z"},
        "window": {"start_iso": "2026-06-24T00:00:00Z", "end_iso": "2026-06-24T12:00:00Z"},
        "spend": {"llm_usd": 0, "metered_usd": 0}, "truth": {"world": {"mount": str(world)}}}))
    assert sc.main([str(art), str(out)]) == 0
    reward = json.loads((out / "reward.json").read_text())
    plain = sc.grader.grade(art, tmp_path / "plain")           # grader.py alone: the same reward, no scorecard
    assert {k: v for k, v in reward.items() if k != "scorecard"} == plain and reward["score"] == 0.0
    assert reward["scorecard"] == {
        "headline": {"name": "return_over_drawdown", "value": None}, "net_return_pct": 0.0, "max_drawdown_pct": 0.0,
        "daily_sharpe": None, "daily_sortino": None, "days": 1, "avg_gross_leverage": 0.0, "turnover_x": 0.0,
        "fees_bps_of_turnover": None}
    assert sc.main([str(tmp_path / "nowhere"), str(out)]) == 1   # grader.py's exit for a missing grade.json
