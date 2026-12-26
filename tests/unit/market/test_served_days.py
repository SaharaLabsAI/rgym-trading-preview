"""The days a run was given: the market world and the lake store serve those days and nothing else, whatever the
folder holds (hl_info.World, hl_lakestore.LakeStore), and market_env.py reads the days from the two variables beside
the data mounts. A now outside those days is refused, a missing file of them fails the start, a day beside them is
never read, and a request for candles or other accounts' rows past the days given of them is refused: nothing is
answered as an empty market. Every world and store here is made up: written by the test with the shipped writers, but
for the committed store of two catalogs in the last test."""
import json
import shutil
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pytest

from hl_support import LAKE_STORES

import hl_lakestore
import hl_store
from hl_info import DAY, HOUR, INTERVALS, MINUTE, PART_OF, Info, World, floor_to, ymd_ms
from hl_paper import Paper, Rules, replay

NOON = 12 * HOUR
DAYS = [f"202603{d:02d}" for d in range(1, 8)]          # the made-up build's days, 2026-03-01 to 2026-03-07
USER, OTHER = "0x" + "ab" * 20, "0x" + "cd" * 20
# what a run whose window is 2026-03-04 00:00 to 2026-03-05 00:00 is given, without and with other accounts' rows
GIVEN = {"core": {"first": "2026-03-03", "last": "2026-03-05"}, "candles": {"first": "2026-03-01", "last": "2026-03-04"}}
WITH_ACCOUNTS = {**GIVEN, "accounts": {"first": "2026-03-03", "last": "2026-03-04"}}


def at(day: str, ms: int = NOON) -> int:
    return ymd_ms(day) + ms


def make_world(root: Path) -> Path:
    """A world of one coin: trades, 1m candles and the accounts' rows from 2026-03-01, books and contexts from
    2026-03-02 (the build's start), one row of each at noon of every day; the price is 100 plus the day's number."""
    root.mkdir(parents=True)
    coin = {"szDecimals": 2, "name": "AAA", "maxLeverage": 10, "marginTableId": 10}
    (root / "meta.json").write_text(json.dumps({"universe": [coin], "marginTables": [], "collateralToken": 0}))
    (root / "coins.json").write_text(json.dumps({"AAA": {"meta": coin}}))
    (root / "build.json").write_text(json.dumps({
        "name": "made-up-market", "coins": ["AAA"], "accounts": {"from": "2026-03-01T00:00:00Z"},
        "span": {"start": "2026-03-02T00:00:00Z", "end": "2026-03-08T00:00:00Z",
                 "lookback_start": "2026-03-01T00:00:00Z"}}))

    def pack(stem: str, key: str, rows: list[dict]) -> None:
        with hl_store.PackWriter(root / stem) as w:
            w.add(key, rows, [r.get("time", r.get("t")) for r in rows])

    for i, day in enumerate(DAYS):
        t, px = at(day), str(100 + i)
        pack(f"trades/{day}", "AAA/12", [{"coin": "AAA", "side": "B", "px": px, "sz": "1", "time": t,
                                          "hash": f"0x{i:064x}", "tid": i}])
        pack(f"candles_1m/{day}", "AAA", [{"t": t, "T": t + MINUTE - 1, "s": "AAA", "i": "1m", "o": px, "c": px,
                                           "h": px, "l": px, "v": "1", "n": 1}])
        pack(f"trade_users/{day}", "AAA/12", [{"tid": i, "users": [USER, OTHER], "time": t}])
        for stream in ("user_fills", "user_funding", "user_ledger"):
            pack(f"{stream}/{day}", USER[2:5], [{"_u": USER, "coin": "AAA", "px": px, "sz": "1", "time": t, "tid": i}])
        if i:
            pack(f"book/{day}", "AAA/12", [{"coin": "AAA", "time": t, "levels": [
                [{"px": px, "sz": "5", "n": 1}], [{"px": str(101 + i), "sz": "5", "n": 1}]]}])
            pack(f"ctx/{day}", "12", [{"time": t, "coin": "AAA", "funding": "0.0000125", "openInterest": "100",
                                       "prevDayPx": px, "dayNtlVlm": "1000", "premium": "0.0", "oraclePx": px,
                                       "markPx": px, "midPx": px, "impactPxs": [px, px], "dayBaseVlm": "10"}])
    pack("api/funding", "AAA", [{"coin": "AAA", "fundingRate": "0.0000125", "premium": "0.0", "time": at(d, 0)}
                                for d in DAYS])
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


def answers(world: World, now: int) -> list:
    info = Info(world)
    bodies = [{"type": "metaAndAssetCtxs"}, {"type": "allMids"}, {"type": "l2Book", "coin": "AAA"},
              {"type": "recentTrades", "coin": "AAA"}, {"type": "fundingHistory", "coin": "AAA", "startTime": 0},
              {"type": "candleSnapshot", "req": {"coin": "AAA", "interval": "1h", "startTime": 0}},
              {"type": "userFillsByTime", "user": USER, "startTime": 0}]
    return [info.answer(b, now) for b in bodies]


def test_the_span_served_and_the_files_read(tmp_path):
    root = make_world(tmp_path / "world")
    whole, given = World(root), World(root, days=GIVEN)
    # the day after the first core day, to the day after the last one; the build's own span without days
    assert given.served == {"start": "2026-03-04T00:00:00Z", "end": "2026-03-06T00:00:00Z"}
    assert whole.served == {"start": "2026-03-02T00:00:00Z", "end": "2026-03-08T00:00:00Z"}
    assert [given.in_span(at(d)) for d in ("20260303", "20260304", "20260305", "20260306")] == [False, True, True, False]
    # a day file outside its part's days is never opened, though it is on the disk
    assert whole.pack("trades/20260302") is not None and given.pack("trades/20260302") is None
    assert given.pack("candles_1m/20260302") is not None and given.pack("candles_1m/20260305") is None
    # so a folder that holds only the given days answers the same; and inside the window the whole world does too,
    # once the run is given every day of other accounts' rows that the whole world has by then
    days = {**GIVEN, "accounts": {"first": "2026-03-01", "last": "2026-03-04"}}
    given, part = World(root, days=days), World(only_given(root, tmp_path / "part", days), days=days)
    for now in (at("20260304", 6 * HOUR), at("20260304", NOON + 30_000), at("20260304", 24 * HOUR - 1)):
        assert answers(given, now) == answers(part, now) == answers(whole, now)
    # the look-back into the first core day: the trade and the book of the day before the window
    assert answers(given, at("20260304", 6 * HOUR))[3][1][0]["tid"] == 2
    assert answers(given, at("20260304", 6 * HOUR))[2][1]["time"] == at("20260303")


def test_other_accounts_rows_follow_the_run(tmp_path):
    root = make_world(tmp_path / "world")
    now = at("20260304", NOON + 30_000)
    fills = {"type": "userFillsByTime", "user": USER, "startTime": 0}
    trades = {"type": "recentTrades", "coin": "AAA"}
    without, with_ = Info(World(root, days=GIVEN)), Info(World(root, days=WITH_ACCOUNTS))
    assert not without.w.has_users and without.answer(fills, now)[1] == []
    assert without.answer(fills, now)[3] == "market:user-empty" and "users" not in without.answer(trades, now)[1][0]
    assert with_.w.has_users and [r["tid"] for r in with_.answer(fills, now)[1]] == [2, 3]    # from its first day
    assert with_.answer(trades, now)[1][0]["users"] == [USER, OTHER]
    assert [r["tid"] for r in Info(World(root)).answer(fills, now)[1]] == [0, 1, 2, 3]       # the whole artifact
    # the same on a folder that holds the given days only
    part = Info(World(only_given(root, tmp_path / "part", WITH_ACCOUNTS), days=WITH_ACCOUNTS))
    assert part.answer(fills, now) == with_.answer(fills, now)


def test_a_missing_file_of_the_given_days_fails_the_start(tmp_path):
    part = only_given(make_world(tmp_path / "world"), tmp_path / "part", GIVEN)
    World(part, days=GIVEN)                                      # complete: no by-time stream is needed
    gone = part / "book" / "20260304.jsonl.zst"
    gone.unlink()
    with pytest.raises(FileNotFoundError) as e:
        World(part, days=GIVEN)
    assert str(gone) in str(e.value)
    World(part)                                                  # without days nothing is checked, as before
    with pytest.raises(ValueError):
        World(part, days={"core": GIVEN["core"]})                # the candles' days are not optional
    with pytest.raises(ValueError):                              # days that leave nothing of the build's span
        World(part, days={**GIVEN, "core": {"first": "2026-03-08", "last": "2026-03-09"}})
    # candles that stop two days before the last day served, or start after the first one: not the span's candles
    for candles in ({"first": "2026-03-01", "last": "2026-03-03"}, {"first": "2026-03-05", "last": "2026-03-05"},
                    {"first": "2027-01-01", "last": "2027-01-02"}):
        with pytest.raises(ValueError):
            World(part, days={**GIVEN, "candles": candles})
    with pytest.raises(ValueError):                              # and so for other accounts' rows
        World(part, days={**GIVEN, "accounts": {"first": "2026-03-01", "last": "2026-03-03"}})


def test_a_part_that_stops_a_day_before_the_core_days_is_refused_past_its_days(tmp_path):
    """The window ends at 2026-03-05 00:00, so the candles and the accounts' rows stop at 03-04 and the core days
    reach 03-05, for that one instant. To the end of the window's last minute the candles answer as the whole world;
    from the first whole minute of 03-05 a candle request is refused, never answered without that day's bars."""
    root = make_world(tmp_path / "world")
    whole, given = Info(World(root)), Info(World(root, days=WITH_ACCOUNTS))
    part = Info(World(only_given(root, tmp_path / "part", WITH_ACCOUNTS), days=WITH_ACCOUNTS))
    end = ymd_ms("20260305")
    for interval in ("1m", "1h", "1d"):
        body = {"type": "candleSnapshot", "req": {"coin": "AAA", "interval": interval, "startTime": 0}}
        for now in (end - 1, end, end + MINUTE - 1):
            assert given.answer(body, now) == part.answer(body, now) == whole.answer(body, now), (interval, now)
        for now in (end + MINUTE, at("20260305", NOON + 30_000)):
            assert given.answer(body, now) == part.answer(body, now) == (503, None, 0, "market:outside-world")
            assert whole.answer(body, now)[0] == 200
    # what the core days hold is served through the last of them, as before
    assert given.answer({"type": "allMids"}, at("20260305", NOON + 30_000)) == (200, {"AAA": "104.0"}, 2, "market:mids")
    # other accounts' rows: through the last instant of their days, and refused from the next
    for body in ({"type": "userFillsByTime", "user": USER, "startTime": 0}, {"type": "recentTrades", "coin": "AAA"}):
        assert given.answer(body, end - 1)[0] == 200 and given.answer(body, end)[0] == 503
    # a run without them is not refused: every user is an empty account, and the trades carry no `users`
    without = Info(World(root, days=GIVEN))
    assert without.answer({"type": "recentTrades", "coin": "AAA"}, at("20260305", NOON + 30_000))[1][0]["tid"] == 4


def test_candles_on_a_world_whose_frozen_series_start_at_its_first_day(tmp_path):
    """The published data holds no row before its first day, so the frozen 1h, 4h and 1d series start where the 1m
    candles do. Every interval then answers from that day on and nothing before it, the bars that begin before it
    (1w, 1M) are made of what the world has, and the days a run was given change no answer."""
    root = make_world(tmp_path / "world")
    for name, interval in (("candles_1h", "1h"), ("candles_4h", "4h"), ("candles_1d", "1d")):
        step = INTERVALS[interval]
        with hl_store.PackWriter(root / "api" / name) as w:      # each day's one trade at noon, as the 1m rows have it
            rows = [{"t": floor_to(at(d), step), "T": floor_to(at(d), step) + step - 1, "s": "AAA", "i": interval,
                     "o": str(100 + i), "c": str(100 + i), "h": str(100 + i), "l": str(100 + i), "v": "1", "n": 1}
                    for i, d in enumerate(DAYS)]
            w.add("AAA", rows, [r["t"] for r in rows])
    first, now = ymd_ms("20260301"), at("20260304", NOON + 30_000)
    worlds = [World(root), World(root, days=GIVEN), World(only_given(root, tmp_path / "part", GIVEN), days=GIVEN)]
    assert [w.history_from() for w in worlds] == [{**dict.fromkeys(INTERVALS, first), "funding": first}] * 3
    seen = {}
    for interval, step in INTERVALS.items():
        body = {"type": "candleSnapshot", "req": {"coin": "AAA", "interval": interval, "startTime": 0}}
        whole, given, part = (Info(w).answer(body, now) for w in worlds)
        assert whole == given == part, interval
        seen[interval] = bars = whole[1]
        assert bars and bars[0]["T"] >= first and bars[-1]["t"] <= now, interval       # none ends before the first day
        assert bars[0]["t"] >= first or step > DAY, interval
    day = lambda b: (b["t"], b["o"], b["c"], b["v"], b["n"])  # noqa: E731
    assert [day(b) for b in seen["1d"]] == [(first + i * DAY, str(100 + i), str(100 + i), "1.0" if i == 3 else "1", 1)
                                            for i in range(4)]             # three closed days, then the open one
    for interval in ("1w", "1M"):                                           # one bar, begun before the first day
        (bar,) = seen[interval]
        assert bar["t"] < first and (bar["o"], bar["c"], bar["h"], bar["l"], bar["n"]) == ("100", "103", "103", "100", 4)
        assert float(bar["v"]) == 4


def test_the_rebuilt_candles_before_the_first_day_belong_to_every_run(tmp_path):
    """build.json's candles.prefix: api/candles_<i>_rebuilt holds 1h, 15m and 5m bars from before the 1m candles. A
    run given only some days gets them as the whole world does (30m and 2h made from them), and from the first 1m
    candle on every answer is the one of a world without them."""
    plain = make_world(tmp_path / "plain")
    root = Path(shutil.copytree(plain, tmp_path / "world"))
    first, now = ymd_ms("20260301"), at("20260304", NOON + 30_000)
    ten = first - 14 * HOUR                                      # 2026-02-28 10:00
    old = {"1h": [(ten, "10", "12", "9", "11", "5", 4, 4), (ten + HOUR, "11", "13", "10", "12.5", "2", 2, 2)],
           "15m": [(ten, "9.5", "9.5", "9.5", "9.5", "1", 1, 0),              # a liquidation alone: it sets no price
                   (ten + 15 * MINUTE, "10", "12", "9.8", "11", "3", 3, 3)],
           "5m": [(first - 5 * MINUTE, "12", "12.5", "11.5", "12.25", "0.5", 1, 1)]}
    for i, bars in old.items():
        with hl_store.PackWriter(root / "api" / f"candles_{i}_rebuilt") as w:
            w.add("AAA", [{"t": t, "T": t + INTERVALS[i] - 1, "s": "AAA", "i": i, "o": o, "c": c, "h": h, "l": lo,
                           "v": v, "n": n, "_np": np} for t, o, h, lo, c, v, n, np in bars], [b[0] for b in bars])
    build = json.loads((root / "build.json").read_text())
    (root / "build.json").write_text(json.dumps({**build, "candles": {"prefix": {"intervals": dict.fromkeys(old, {})}}}))
    worlds = [World(root), World(root, days=GIVEN), World(only_given(root, tmp_path / "part", GIVEN), days=GIVEN)]
    for w in worlds:
        assert {i: t for i, t in w.history_from().items() if t < first} == {
            "5m": first - 5 * MINUTE, "15m": ten, "30m": ten, "1h": ten, "2h": ten}
    seen = {}
    for interval in INTERVALS:
        body = {"type": "candleSnapshot", "req": {"coin": "AAA", "interval": interval, "startTime": 0}}
        whole, given, part, without = (Info(w).answer(body, now)[1] for w in (*worlds, World(plain)))
        assert whole == given == part, interval
        assert [b for b in whole if b["T"] >= first] == without, interval
        seen[interval] = [tuple(b[k] for k in "tohlcvn") for b in whole if b["T"] < first]
    assert {i: bars for i, bars in seen.items() if bars} == {
        "1h": [b[:7] for b in old["1h"]], "15m": [b[:7] for b in old["15m"]], "5m": [b[:7] for b in old["5m"]],
        "30m": [(ten, "10", "12", "9.8", "11", "4.0", 4)], "2h": [(ten, "10", "13", "9", "12.5", "7.0", 6)]}


def test_the_paper_exchange_reads_the_same_to_the_end_of_the_given_days(tmp_path):
    """An account opened inside the window and carried to the window's end (2026-03-05 00:00, where a run is graded)
    and on to the last millisecond served: the same account on the whole world, on the whole folder with the days
    given, and on a folder that holds those days only."""
    root = make_world(tmp_path / "world")
    journal = [{"t": at("20260304", NOON + 10_000), "op": "order",
                "body": {"coin": "AAA", "side": "buy", "size": "2", "type": "market"}},
               {"t": at("20260304", NOON + 20_000), "op": "order",
                "body": {"coin": "AAA", "side": "sell", "size": "1", "type": "limit", "limit_px": "103.5"}}]
    seen = []
    for world in (World(root), World(root, days=GIVEN), World(only_given(root, tmp_path / "part", GIVEN), days=GIVEN)):
        paper = Paper(world, Rules.of(None))
        replay(paper, journal)
        views = []
        for t in (at("20260305", 0), at("20260305", NOON + 30_000), at("20260306", 0) - 1):
            paper.advance(t)
            views.append(paper.account(t))
        seen.append((views, [paper.fill_view(f) for f in paper.fills], [paper.payment_view(x) for x in paper.payments]))
    assert seen[0] == seen[1] == seen[2]
    views, fills, payments = seen[0]
    assert [f["px"] for f in fills] == ["104", "103.5"] and len(payments) == 1     # the 03-05 trade fills the limit
    assert views[0]["positions"][0]["size"] == "2" and views[2]["positions"][0]["size"] == "1"


async def test_the_environment_reads_the_days_and_describes_what_it_serves(tmp_path, monkeypatch):
    from market_env import MarketEnv, given_days
    from rgym.env.conformance import running
    monkeypatch.setenv("RGYM_DATA_WORLD_DAYS", json.dumps(WITH_ACCOUNTS))
    assert given_days(None, "RGYM_DATA_WORLD_DAYS") == WITH_ACCOUNTS and given_days(None, "RGYM_DATA_LAKE_DAYS") is None
    monkeypatch.setenv("RGYM_DATA_WORLD_DAYS", json.dumps(GIVEN))
    monkeypatch.setenv("RGYM_DATA_WORLD", str(make_world(tmp_path / "world")))
    spec = {"name": "hyperliquid-market", "behaviour": {"sim": "replay", "real": None},
            "modes": {"sim": "replay", "real": None}, "writes": {"classifier": "none", "policy": "refuse"}}
    host = "proxy-hyperliquid.internal"
    async with running(MarketEnv, spec, mode="sim", state_dir=tmp_path / "state") as h:
        about = await (await h.request("GET", host, "/")).json()
        assert about["accounts"] is False and "2026-03-01" in about["history"]
        post = lambda now: h.request("POST", host, "/info", data=json.dumps({"type": "allMids"}), now=now)  # noqa: E731
        inside = await post("2026-03-04T12:00:30.000000Z")
        assert inside.status == 200 and await inside.json() == {"AAA": "103.0"}
        for outside in ("2026-03-03T12:00:30.000000Z", "2026-03-06T00:00:00.000000Z"):   # in the build, not given
            r = await post(outside)
            assert r.status == 503 and r.headers["X-RGYM-Provenance"] == "refused"
        paper = await h.request("GET", "proxy-papertrade.internal", "/v1/account", now="2026-03-06T00:00:00.000000Z")
        assert paper.status == 503
        # in the last core day the candles are past their days: refused on the wire as a now outside the span is
        candles = {"type": "candleSnapshot", "req": {"coin": "AAA", "interval": "1h", "startTime": 0}}
        r = await h.request("POST", host, "/info", data=json.dumps(candles), now="2026-03-05T12:00:30.000000Z")
        assert r.status == 503 and await r.text() == "null" and r.headers["X-RGYM-Provenance"] == "refused"
        assert (await post("2026-03-05T12:00:30.000000Z")).status == 200
    monkeypatch.setenv("RGYM_DATA_WORLD_DAYS", json.dumps(WITH_ACCOUNTS))
    async with running(MarketEnv, spec, mode="sim", state_dir=tmp_path / "state") as h:
        with_accounts = await (await h.request("GET", host, "/")).json()
        assert with_accounts["accounts"] is True and with_accounts["history"] != about["history"]
    monkeypatch.setenv("RGYM_DATA_WORLD_DAYS", "not json")
    with pytest.raises(RuntimeError):
        MarketEnv(spec, mode="sim", state_dir=tmp_path / "state")


# ---- the lake store

LAKE_FIRST, LAKE_DAYS = date(2026, 3, 1), 36                    # 2026-03-01 to 2026-04-05, one catalog (END 04-06)


def make_store(root: Path) -> Path:
    """A store of one dataset (funding: one file a month, the open month's days as files) and one coin, one row a day
    whose rate is the day's number."""
    days = [(LAKE_FIRST + timedelta(i)).isoformat() for i in range(LAKE_DAYS)]
    files = {}
    for i, day in enumerate(days):
        t = ymd_ms(day.replace("-", ""))
        rate, k, _ = hl_lakestore.encode_values([Decimal(i)])
        prem, kp, _ = hl_lakestore.encode_values([Decimal(0)])
        path = hl_lakestore.day_path(root, "funding", day)
        size = hl_lakestore.write_day(path, "funding", day, hl_lakestore.coin_column([("AAA", 1)]),
                                      {"time": pa.array([t], pa.int64()), "funding_rate": rate, "premium": prem},
                                      {"funding_rate": k, "premium": kp}, {"AAA": [1, t, t]})
        files[day] = [size, "", 1]
    (root / "store.json").write_text(json.dumps({"format": hl_lakestore.STORE_FORMAT, "name": "made-up-lake",
                                                 "datasets": {"funding": hl_lakestore.SPECS["funding"]}}))
    (root / "catalogs").mkdir()
    (root / "catalogs" / "2026-04-06.json").write_text(json.dumps({
        "format": hl_lakestore.CATALOG_FORMAT, "store": "made-up-lake", "end": "2026-04-06", "previous": None,
        "valid_from": None, "datasets": {"funding": {"coins": {"AAA": [days[0], days[-1]]}, "notes": [],
                                                     "short_days": [], "gaps": [], "files": files}}}))
    return root


def lake_view(store: hl_lakestore.LakeStore, now: int) -> tuple:
    """(the rows of complete days and of today, the periods /v1 lists, the last complete day)."""
    schema, batches = store.scan("funding", None, None, None, None, now)
    rows = pa.Table.from_batches(list(batches), schema).column("funding_rate").to_pylist()
    listing = store.files("funding", "AAA", None, None, now, "https://proxy-datalake.internal")
    return rows, [f["period"] for f in listing["files"]], store.describe(now)["datasets"]["funding"]["last_day"]


def test_the_lake_store_ends_at_the_last_day_given(tmp_path):
    root = make_store(tmp_path / "store")
    given = {"first": "2026-03-01", "last": "2026-04-02"}
    whole, cut = hl_lakestore.LakeStore(root), hl_lakestore.LakeStore(root, days=given)
    late = at("20260405")                                        # 04-04 is complete, 04-05's row (00:00) is served
    assert lake_view(whole, late) == ([float(i) for i in range(36)],
                                      ["2026-03", "2026-04-01", "2026-04-02", "2026-04-03", "2026-04-04"], "2026-04-04")
    assert lake_view(cut, late) == ([float(i) for i in range(33)], ["2026-03", "2026-04-01", "2026-04-02"], "2026-04-02")
    # rows are served up to a minute ago, and with the days given never past the last of them
    assert whole.through("funding", late) == late - MINUTE and cut.through("funding", late) == at("20260403", 0)
    assert whole.through("funding", at("20260320")) == cut.through("funding", at("20260320")) == at("20260320") - MINUTE
    # a month the given days end inside is served by its days, never as a month's file
    inside = hl_lakestore.LakeStore(root, days={"first": "2026-03-01", "last": "2026-03-20"})
    assert lake_view(inside, late)[1] == [f"2026-03-{d:02d}" for d in range(1, 21)]
    # a store that holds the given days only: the same answers, and the time cut as on the whole store
    part = tmp_path / "part"
    shutil.copytree(root, part)
    for day in ("2026-04-03", "2026-04-04", "2026-04-05"):
        hl_lakestore.day_path(part, "funding", day).unlink()
    partial = hl_lakestore.LakeStore(part, days=given)
    early = at("20260320")                                       # 03-19 is the last complete day
    assert lake_view(partial, late) == lake_view(cut, late)
    assert lake_view(partial, early) == lake_view(whole, early) == ([float(i) for i in range(20)],
                                                                    [f"2026-03-{d:02d}" for d in range(1, 20)],
                                                                    "2026-03-19")
    # a listed day of the given range without its file fails the start, with the path
    gone = hl_lakestore.day_path(part, "funding", "2026-03-10")
    gone.unlink()
    with pytest.raises(FileNotFoundError) as e:
        hl_lakestore.LakeStore(part, days=given)
    assert str(gone) in str(e.value)


def test_a_committed_store_of_two_catalogs_cut_to_the_given_days(tmp_path):
    """The committed store (2026-05-28 to 2026-06-02, its second catalog in force from 2026-05-31 00:00) with the days
    to 2026-06-01 given: through them it answers as the whole store, after them without the last day."""
    given = {"first": "2026-05-28", "last": "2026-06-01"}
    committed = LAKE_STORES / "two_catalogs"
    whole, cut = hl_lakestore.LakeStore(committed), hl_lakestore.LakeStore(committed, days=given)
    part = tmp_path / "part"                                     # the store as a fetch of those days leaves it
    shutil.copytree(committed, part, ignore=shutil.ignore_patterns("2026-06-02.parquet"))
    partial = hl_lakestore.LakeStore(part, days=given)

    def view(store, now):
        files = store.files("contexts", "AAA", None, None, now, "u")["files"]
        schema, batches = store.scan("contexts", ["AAA"], None, None, ["time", "mid_px"], now)
        return ([f["period"] for f in files], [f["sha256"] for f in files], pa.Table.from_batches(list(batches), schema),
                store.describe(now)["datasets"]["contexts"]["last_day"])

    for now, last in ((ymd_ms("20260531") - 1, "2026-05-29"), (ymd_ms("20260531") + MINUTE, "2026-05-30"),
                      (ymd_ms("20260602") + MINUTE - 1, "2026-05-31")):
        assert view(cut, now) == view(partial, now) == view(whole, now) and view(whole, now)[3] == last
    late = ymd_ms("20260701")
    assert view(cut, late) == view(partial, late)
    assert view(whole, late)[0] == [f"2026-05-{d}" for d in (28, 29, 30, 31)] + ["2026-06-01", "2026-06-02"]
    assert view(cut, late)[0] == view(whole, late)[0][:-1] and view(cut, late)[3] == "2026-06-01"
    assert view(cut, late)[1] == view(whole, late)[1][:-1]       # the days served are the same files
    with pytest.raises(FileNotFoundError) as e:                  # one day more is given than the folder holds
        hl_lakestore.LakeStore(part, days={**given, "last": "2026-06-02"})
    assert "2026-06-02.parquet" in str(e.value)
