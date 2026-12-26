"""Shared by the Hyperliquid market environment's tests: where the environment's code and the committed fixtures
are, the shipped env.yaml as a test's spec, and write_world, which writes a small made-up market world straight into
the pack layout with the shipped writer (hl_store.PackWriter).

Every row in a world written here or committed under tests/fixtures/market/ is made up: the coins are AAA and BBB
(and CCC, listed later), the accounts are A1, A2 and A3, and the days are 2026-06-23 (the look-back day) and
2026-06-24 (the span). The committed worlds, lake stores and by-time tables are built files: they were built once
from made-up source rows by the data builders, which are not part of this repository. The tests read them and never
write into them. Only tests/fixtures/market/live/replies.json holds replies of the live API (their shapes)."""
import json
import sys
from decimal import Decimal
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
MARKET = ROOT / "src" / "rgym_trading_preview" / "envs" / "hyperliquid-market"
GRADER = ROOT / "src" / "rgym_trading_preview" / "tasks" / "trading" / "grader"
FIXTURES = ROOT / "tests" / "fixtures" / "market"
if str(MARKET) not in sys.path:                 # the environment's modules import by bare name, as in its container
    sys.path.insert(0, str(MARKET))

D23, D24, D25 = 1782172800000, 1782259200000, 1782345600000      # 2026-06-23/24/25 00:00 UTC
H, M = 3_600_000, 60_000
A1, A2, A3 = "0x" + "a1" * 20, "0x" + "b2" * 20, "0x" + "c3" * 20       # the accounts of the world with accounts

# The committed worlds (span 2026-06-24, look-back day 2026-06-23). WORLD: trades, books, mids, contexts, 1m candles
# and the frozen API series of AAA and BBB. WORLD_ACCOUNTS: the same market with the marks stream, BBB delisted and
# settled at 12:00:08, HYPE/USDC spot (@107), and the fills, funding and ledger rows of A1, A2 and A3.
WORLD = FIXTURES / "world_two_coins"
WORLD_ACCOUNTS = FIXTURES / "world_two_coins_users"
# The committed lake stores, one folder each: two_catalogs (2026-05-28 to 06-02 in two catalogs, the first to 05-30;
# test_lakestore.py), four_days (2026-06-20 to 06-23; test_lake_api_v2.py), from_trades (every dataset, 2026-05-30 to
# 06-01; test_lake_wire.py).
LAKE_STORES = FIXTURES / "lake_store_tiny"
BY_TIME = FIXTURES / "by_time_tables"            # the by-time tables of the world test_by_time.py writes


def env_spec(**config) -> dict:
    """The shipped env.yaml as a test's spec, with `config` values set (data_dir, lake_dir and the like). The
    environment runtime these tests run on reads the keys `modes` and `labels` under their earlier names, so both
    are given under those too."""
    spec = yaml.safe_load((MARKET / "env.yaml").read_text())
    spec.setdefault("behaviour", spec["modes"])
    spec.setdefault("provenance", spec["labels"])
    spec["config"].update(config)
    return spec


def write_world(root: Path, *, books=(), trades=(), marks=None, funding=(), impact=None, fine=(), delistings=None,
                mids=False, dead=()) -> Path:
    """A market world written straight into the pack layout for the paper exchange's and the readers' tests:
    span 2026-06-24, coins AAA (szDecimals 2, maxLeverage 10) and BBB (szDecimals 1, maxLeverage 3).
    books: (coin, t, [(bid px, sz)...], [(ask px, sz)...]); trades: (coin, t, px, sz, side); marks(coin, minute) ->
    the mark (default "100"; oracle and mid the same; impact prices mark ∓ 0.5, or impact(coin, minute) -> pair or
    None); funding: (coin, t, rate); fine: (coin, t, oracle, mark) rows of a marks/ stream;
    delistings: {coin: {"settled_at", "settled_px"}}; mids: write the books' mids/ stream; dead: coins whose contexts are
    the source archive's rows of a coin delisted before the world (zeros where the API has null)."""
    import hl_store
    from collections import defaultdict
    from datetime import datetime, timezone

    def day(t):
        return datetime.fromtimestamp(t / 1000, tz=timezone.utc).strftime("%Y%m%d")

    def hh(t):
        return f"{(t % 86_400_000) // H:02d}"

    root.mkdir(parents=True, exist_ok=True)
    meta = {"universe": [{"szDecimals": 2, "name": "AAA", "maxLeverage": 10, "marginTableId": 10},
                         {"szDecimals": 1, "name": "BBB", "maxLeverage": 3, "marginTableId": 3}],
            "marginTables": [], "collateralToken": 0}
    (root / "meta.json").write_text(json.dumps(meta))
    (root / "coins.json").write_text(json.dumps({u["name"]: {"meta": u} for u in meta["universe"]}))
    (root / "build.json").write_text(json.dumps({"name": "hyperliquid-market-test-v1", "coins": ["AAA", "BBB"], "span": {
        "start": "2026-06-24T00:00:00Z", "end": "2026-06-25T00:00:00Z", "lookback_start": "2026-06-23T00:00:00Z"}}))
    packs: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for coin, t, bids, asks in books:
        packs[f"book/{day(t)}"][f"{coin}/{hh(t)}"].append(
            {"coin": coin, "time": t, "levels": [[{"px": p, "sz": z, "n": 1} for p, z in bids],
                                                 [{"px": p, "sz": z, "n": 1} for p, z in asks]]})
    for i, (coin, t, px, sz, side) in enumerate(trades):
        packs[f"trades/{day(t)}"][f"{coin}/{hh(t)}"].append(
            {"coin": coin, "side": side, "px": px, "sz": sz, "time": t, "hash": f"0x{i:064x}", "tid": i})
    for m in range(D24, D25, M):
        for coin in ("AAA", "BBB"):
            mk = (marks or (lambda c, mm: "100"))(coin, m)
            imp = impact(coin, m) if impact else [str(Decimal(mk) - Decimal("0.5")), str(Decimal(mk) + Decimal("0.5"))]
            row = {"time": m, "coin": coin, "funding": "0.0000125", "openInterest": "100", "prevDayPx": mk,
                   "dayNtlVlm": "1000", "premium": "0.0", "oraclePx": mk, "markPx": mk, "midPx": mk, "impactPxs": imp,
                   "dayBaseVlm": "10"}
            if coin in dead:
                row.update(funding="0", openInterest="0", dayNtlVlm="0", premium="0", midPx="0", impactPxs=["0", "0"])
            packs[f"ctx/{day(m)}"][hh(m)].append(row)
    for coin, t, rate in funding:
        packs["api/funding"][coin].append({"coin": coin, "fundingRate": rate, "premium": "0.0", "time": t})
    for coin, t, oracle, mark in fine:
        packs[f"marks/{day(t)}"][f"{coin}/{hh(t)}"].append({"time": t, "oracle": oracle, "mark": mark})
    if delistings is not None:
        (root / "delistings.json").write_text(json.dumps(delistings))
    mid_rows: dict[str, dict[str, dict]] = defaultdict(lambda: defaultdict(lambda: {"time": [], "mid": []}))
    for coin, t, bids, asks in sorted(books, key=lambda b: b[1]) if mids else ():
        e = mid_rows[f"mids/{day(t)}"][hh(t)]
        e.setdefault("rows", {}).setdefault(coin, {"coin": coin, "time": [], "mid": []})
        e["rows"][coin]["time"].append(t)
        e["rows"][coin]["mid"].append(str((Decimal(bids[0][0]) + Decimal(asks[0][0])) / 2))
    for stem, hours in mid_rows.items():
        with hl_store.PackWriter(root / stem) as w:
            for k in sorted(hours):
                rows = [hours[k]["rows"][c] for c in sorted(hours[k]["rows"])]
                w.add(k, rows, span=(min(r["time"][0] for r in rows), max(r["time"][-1] for r in rows)))
    for stem, keys in packs.items():
        with hl_store.PackWriter(root / stem) as w:
            for k in sorted(keys):
                rows = sorted(keys[k], key=lambda r: r["time"])
                w.add(k, rows, [r["time"] for r in rows])
    return root
