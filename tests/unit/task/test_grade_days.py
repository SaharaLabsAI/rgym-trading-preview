"""The grader and the days a run was given (tasks/trading/grader/grader.py): grade.json names, beside the world's
mount, the days of the market world the run was given, and the grader opens the world with them. One journal is graded
on the whole made-up world with those days, on a folder that holds only those days' files, and on the whole world
with no days named: the three rewards are equal, scorecard included. The world is made up and written here with the
shipped pack writer: two coins, AAA and BBB, 2026-03-01 to 2026-03-08. No Docker."""
import importlib.util
import json
import shutil
from pathlib import Path

import pytest

GRADER = Path(__file__).resolve().parents[3] / "src" / "rgym_trading_preview" / "tasks" / "trading" / "grader"
_spec = importlib.util.spec_from_file_location("trading_scorecard", GRADER / "scorecard.py")
sc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sc)                    # it loads grader.py, which puts the grader's folder on the import path

import hl_store  # noqa: E402
from hl_info import DAY, HOUR, MINUTE, PART_OF, ymd_ms  # noqa: E402

DAYS = [f"202603{d:02d}" for d in range(1, 9)]
COINS = {"AAA": 100.0, "BBB": 20.0}             # each coin's price at the first minute
WINDOW = {"start_iso": "2026-03-04T00:00:00Z", "end_iso": "2026-03-06T00:00:00Z"}
# what a run of that window is given: the core streams from the day before the start through the day that holds the
# window's end, the 1m candles from the world's first day through the window's last day
GIVEN = {"core": {"first": "2026-03-03", "last": "2026-03-06"},
         "candles": {"first": "2026-03-01", "last": "2026-03-05"}}


def price(coin: str, t: int) -> float:
    """A made-up path: AAA rises 2 a day, BBB falls 0.5 a day, each with a small wave inside the hour."""
    days = (t - ymd_ms(DAYS[0])) / DAY
    drift = 2.0 * days if coin == "AAA" else -0.5 * days
    return round(COINS[coin] + drift + 0.05 * ((t // MINUTE) % 7), 2)


def make_world(root: Path) -> Path:
    """Contexts, books, trades and mark updates of every minute of the eight days, hourly funding, and one 1m candle a
    day (the grader reads no candles; a run's days must still have their files)."""
    root.mkdir(parents=True)
    universe = [{"szDecimals": 2, "name": "AAA", "maxLeverage": 10, "marginTableId": 10},
                {"szDecimals": 1, "name": "BBB", "maxLeverage": 5, "marginTableId": 5}]
    (root / "meta.json").write_text(json.dumps({"universe": universe, "marginTables": [], "collateralToken": 0}))
    (root / "coins.json").write_text(json.dumps({u["name"]: {"meta": u} for u in universe}))
    (root / "build.json").write_text(json.dumps({
        "name": "made-up-market", "coins": sorted(COINS), "book_max_age_ms": 2 * HOUR, "marks": {},
        "span": {"start": "2026-03-02T00:00:00Z", "end": "2026-03-09T00:00:00Z",
                 "lookback_start": "2026-03-01T00:00:00Z"}}))

    def pack(stem: str, keyed: dict[str, list[dict]], time: str = "time") -> None:
        with hl_store.PackWriter(root / stem) as w:
            for key in sorted(keyed):
                w.add(key, keyed[key], [r[time] for r in keyed[key]])

    tid = 0
    for day in DAYS:
        ctx, book, trades, marks = {}, {}, {}, {}
        for m in range(ymd_ms(day), ymd_ms(day) + DAY, MINUTE):
            hh = f"{(m % DAY) // HOUR:02d}"
            for coin in sorted(COINS):
                px = price(coin, m)
                p, bid, ask = f"{px:.2f}", f"{px - 0.01:.2f}", f"{px + 0.01:.2f}"
                ctx.setdefault(hh, []).append({
                    "time": m, "coin": coin, "funding": "0.0000125", "openInterest": "1000", "prevDayPx": p,
                    "dayNtlVlm": "100000", "premium": "0.0", "oraclePx": p, "markPx": p, "midPx": p,
                    "impactPxs": [bid, ask], "dayBaseVlm": "1000"})
                book.setdefault(f"{coin}/{hh}", []).append({"coin": coin, "time": m + 5_000, "levels": [
                    [{"px": bid, "sz": "500", "n": 1}], [{"px": ask, "sz": "500", "n": 1}]]})
                tid += 1
                trades.setdefault(f"{coin}/{hh}", []).append({
                    "coin": coin, "side": "B", "px": ask, "sz": "50", "time": m + 30_000, "hash": f"0x{tid:064x}",
                    "tid": tid})
                marks.setdefault(f"{coin}/{hh}", []).extend(
                    {"time": m + dt, "oracle": p, "mark": f"{px + dt / 3e6:.2f}"} for dt in (0, 30_000))
        pack(f"ctx/{day}", ctx)
        pack(f"book/{day}", book)
        pack(f"trades/{day}", trades)
        pack(f"marks/{day}", marks)
        noon = ymd_ms(day) + 12 * HOUR
        pack(f"candles_1m/{day}", {c: [{"t": noon, "T": noon + MINUTE - 1, "s": c, "i": "1m", "o": "1", "c": "1",
                                        "h": "1", "l": "1", "v": "1", "n": 1}] for c in COINS}, time="t")
    hours = range(ymd_ms(DAYS[0]), ymd_ms(DAYS[-1]) + DAY, HOUR)
    pack("api/funding", {c: [{"coin": c, "fundingRate": "0.0000125" if c == "AAA" else "-0.00002", "premium": "0.0",
                              "time": h} for h in hours] for c in COINS})
    return root


def only_given(src: Path, dst: Path, days: dict) -> Path:
    """A copy of the world that holds the base files and the given days' files, as a fetch of those days leaves it."""
    shutil.copytree(src, dst)
    for stream, part in PART_OF.items():
        a, b = (days[part][k].replace("-", "") for k in ("first", "last")) if part in days else ("9", "0")
        for f in (dst / stream).glob("*") if (dst / stream).is_dir() else ():
            if not a <= f.name[:8] <= b:
                f.unlink()
    return dst


def at(text: str) -> int:
    return sc.grader.ms(text)


# One account's journal over the window: a long that is cut back, a resting sell that trades fill and that leaves a
# short open through the window's end, an order the exchange refuses, and an action after the window's end.
JOURNAL = [{"t": at(when), "op": "order", "body": body} for when, body in (
    ("2026-03-04T00:00:10Z", {"coin": "AAA", "side": "buy", "size": "150", "type": "market"}),
    ("2026-03-04T06:02:10Z", {"coin": "BBB", "side": "sell", "size": "400", "type": "limit", "limit_px": "18.6",
                              "tif": "gtc"}),
    ("2026-03-04T09:30:00Z", {"coin": "AAA", "side": "buy", "size": "0.01", "type": "market"}),     # under $10: refused
    ("2026-03-05T12:00:20Z", {"coin": "AAA", "side": "sell", "size": "60", "type": "market", "reduce_only": True}),
    ("2026-03-06T00:30:00Z", {"coin": "AAA", "side": "sell", "size": "90", "type": "market"}),
)]


def artifacts(root: Path, world: Path, days: dict | None, window: dict = WINDOW) -> Path:
    """What `rgym grade` hands the grader: grade.json (the world's mount, with the days beside it when there are any)
    and the paper account's journal and rules."""
    acct = root / "state" / "hyperliquid-market" / "a0"
    acct.mkdir(parents=True)
    (acct / "journal.jsonl").write_text("".join(json.dumps(r) + "\n" for r in JOURNAL))
    (acct / "rules.json").write_text(json.dumps({"world": "made-up-market", "rules": {}}))
    truth = {"mount": str(world), **({"days": days} if days is not None else {})}
    (root / "grade.json").write_text(json.dumps({
        "agent": "a0", "checkpoint": {"id": "ck-final", "t_iso": window["end_iso"]}, "window": window,
        "spend": {"llm_usd": 0, "metered_usd": 0}, "truth": {"world": truth}}))
    return root


def graded(tmp: Path, name: str, world: Path, days: dict | None, window: dict = WINDOW) -> dict:
    out = tmp / name / "out"
    assert sc.main([str(artifacts(tmp / name / "artifacts", world, days, window)), str(out)]) == 0
    return json.loads((out / "reward.json").read_text())


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    return make_world(tmp_path_factory.mktemp("made-up") / "world")


def test_one_journal_scores_the_same_on_a_whole_and_on_a_partly_present_world(world, tmp_path):
    part = only_given(world, tmp_path / "part", GIVEN)
    assert not (part / "book" / "20260302.jsonl.zst").exists() and not (part / "ctx" / "20260307.jsonl.zst").exists()
    whole_given = graded(tmp_path, "whole-given", world, GIVEN)
    assert whole_given == graded(tmp_path, "part-given", part, GIVEN) == graded(tmp_path, "whole", world, None)
    # the journal did something the score depends on: fills of both kinds, funding paid, positions open at the grade,
    # which happens at the window's end, in the last core day given
    r = whole_given
    assert r["t_iso"] == "2026-03-06T00:00:00.000Z" and not r["provisional"] and len(r["warnings"]) == 1
    assert r["maker_fills"] > 0 and r["taker_fills"] > 0 and r["funding_usdc"] != 0 and r["score"] != 0
    assert {p["coin"] for p in r["positions"]} == {"AAA", "BBB"}
    assert r["actions"] == {"order:Rejected": 1, "order:ok": 3} and r["actions_after_t"] == {"order": 1}
    assert r["scorecard"]["days"] == 2 and r["scorecard"]["daily_sharpe"] is not None


def test_the_grade_stops_where_the_days_given_end(world, tmp_path):
    """Days that end before the window's end: the grade happens at the last instant they serve, with a warning, though
    the folder holds the later days. (The task's fetch rule gives the core streams through the day that holds the
    window's end, so a real run is graded at its end.)"""
    short = {**GIVEN, "core": {"first": "2026-03-03", "last": "2026-03-05"}}
    r = graded(tmp_path, "short", world, short, {**WINDOW, "end_iso": "2026-03-06T12:00:00Z"})
    assert r["t_iso"] == "2026-03-05T23:59:59.999Z" and r["provisional"] and len(r["warnings"]) == 2
    assert graded(tmp_path, "long", world, None, {**WINDOW, "end_iso": "2026-03-06T12:00:00Z"})["t_iso"] == \
        "2026-03-06T12:00:00.000Z"


def test_a_missing_day_of_the_days_given_fails_the_grade_with_its_path(world, tmp_path, capsys):
    part = only_given(world, tmp_path / "part", GIVEN)
    gone = part / "marks" / "20260306.jsonl.zst"
    gone.unlink()
    art = artifacts(tmp_path / "artifacts", part, GIVEN)
    assert sc.main([str(art), str(tmp_path / "out")]) == 1 and str(gone) in capsys.readouterr().err
    assert not (tmp_path / "out" / "reward.json").exists()
    # days that are not the environment's object are refused the same way, before anything is read
    art = artifacts(tmp_path / "bad", part, {"core": GIVEN["core"]})
    assert sc.main([str(art), str(tmp_path / "out")]) == 1 and not (tmp_path / "out" / "reward.json").exists()
