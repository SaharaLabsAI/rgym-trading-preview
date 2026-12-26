"""Made-up data for the stack tests, written with the environments' own writers, and a copy of the package's content
bound to it. Nothing written here is market data: the coins are K00 to K29, their prices are seeded random walks,
every channel post says it is made up, and those artifacts are named made-up-... The one exception is the GDELT
index, which holds the 17 real rows of GDELT's Article List committed as test fixtures (tests/fixtures/news/gdelt/;
source: the GDELT Project, https://www.gdeltproject.org/), and is named test-gdelt-v1.

    prices = Prices()                                      # one random walk per coin, a value every minute
    write_world(root, prices, first, last)                 # a market world (hl_store.PackWriter)
    write_lake(root, prices, first, last)                  # a lake store of per-minute contexts every five minutes
                                                           # (hl_lakestore.write_day)
    write_bwenews(root, posts)                             # the channel's file (channels.to_item)
    write_gdelt(root)                                      # a GDELT index of the committed fixture rows
                                                           # (gdelt.create_index, gdelt.add_rows)
    copy = stack_copy(dest)                                # the content bound to all four (below)
    copy = stack_copy(dest, market=False)                  # the news environment alone

    python tests/support/made_up_market.py DEST [--news-only]
                                                           # the same copy from a shell; prints the host variables

**The market.** A world of the three days 2026-04-12 to 2026-04-14 (Sunday to Tuesday) with books, trades,
contexts, mids, marks and 1-minute candles of the 30 coins, and the hourly funding of its API series; its span
starts on Monday 2026-04-13, with Sunday as the day to look back into. A lake store with the `contexts` dataset, one
row per coin every five minutes, from 2026-01-02 to 2026-04-13. Both are cut from the same walks, so the lake's
history runs into the world's present. The dates lie inside the public data's span. A book every minute, five
levels a side of about 20,000 USDC each around the minute's price, one trade a minute at that price.

**The copy** (`stack_copy`). rgym tags an environment's image and a task's images by the name of the folder, and a
folder of an installed package is named by the package's prefix. A copy elsewhere is named by the shape of its path,
so the copy takes the shape that gives the same names: the task at `tasks/trading/trading` (the task trading/trading)
and the environments at `worlds/trading/<name>` (trading/hyperliquid-market, trading/news). A stack test of the copy
then runs on the images `rgym build --task trading/trading --harness command` built for the installed package (each
environment's own, rgym-world-trading-hyperliquid-market and rgym-world-trading-news, the task's layer
rgym-agent-trading.trading-command and its grader rgym-grader-trading.trading), and on the copy's code, which is this
checkout's. In the copy:
- task.yaml names the two environments by their paths in the copy;
- each made-up artifact lies in `data/<name>/`, its manifest is written by rgym's own pack (rgym.driver.artifacts,
  what `rgym data pack` runs) into the copied environment's `artifacts/` folder, and the copied env.yaml names it;
- the market environment's span is the made-up data's, so rgym refuses a window outside it;
- `datasets/registry.yaml` registers the made-up artifacts with their digests, the real entries' layouts and no
  remote. rgym reads it when it runs in the copy's root folder (`./datasets` of the current folder).
`StackCopy.env` is the host variables that bind each data entry to its folder (RGYM_DATA_<ENV>_<NAME>).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import numpy as np
import yaml

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "src" / "rgym_trading_preview"
MARKET_DIR = PACKAGE / "envs" / "hyperliquid-market"
NEWS_DIR = PACKAGE / "envs" / "news"
GDELT_FIXTURES = ROOT / "tests" / "fixtures" / "news" / "gdelt"
PREFIX = "trading"                                   # the entry points' name: the copy takes it as its folders' group
MADE_UP = "made up for a test of rgym-trading-preview: not market data, not news"
GDELT_ROWS = ("the 17 rows of GDELT's Article List committed as test fixtures of rgym-trading-preview; source: the "
              "GDELT Project, https://www.gdeltproject.org/")
# data entry -> the artifact that stands for the real one in a copy, and what it holds
ARTIFACTS = {"world": ("made-up-market-v1", MADE_UP), "lake": ("made-up-lake-v1", MADE_UP),
             "channels": ("made-up-bwenews-v1", MADE_UP), "gdelt": ("test-gdelt-v1", GDELT_ROWS)}

COINS = 30
LAKE_FIRST, LAKE_LAST = date(2026, 1, 2), date(2026, 4, 13)
WORLD_FIRST, WORLD_LAST = date(2026, 4, 12), date(2026, 4, 14)      # the look-back day, then the span's two days
SEED = 7
MIN_MS, HOUR_MS, DAY_MS = 60_000, 3_600_000, 86_400_000
LAKE_STEP = 5                                        # minutes between two lake rows of a coin
LEVELS, LEVEL_USDC = 5, 20_000                       # a book's levels a side, and each level's size in USDC
SCALE = 4                                            # decimals of every made-up price
# The GDELT fixture files (tests/fixtures/news/gdelt/) and the generation number of each file's object in GDELT's
# public bucket, from which the shipped rule gives the file's first-seen time (gdelt.seen_ns_of_file)
GDELT_UPLOAD_US = {"20260601000100": 1780272188254479, "20260601001600": 1780273089348395,
                   "20260602003200": 1780360449753371}
# Made-up channel posts: (Telegram-like post id, time, text). Two fall between the GDELT bursts of 2026-06-01.
BWENEWS_POSTS = [
    (900001, "2026-04-12T21:30:00Z", "MADE UP FOR A TEST: K00 lists a new contract\nnot news"),
    (900002, "2026-04-13T08:15:00Z", "MADE UP FOR A TEST: K07 volume rises\nnot news"),
    (900003, "2026-06-01T00:10:30Z", "MADE UP FOR A TEST: K03 opens a vote\nnot news"),
    (900004, "2026-06-01T00:25:05Z", "MADE UP FOR A TEST: K12 pauses deposits\nnot news"),
    (900005, "2026-06-02T09:00:00Z", "MADE UP FOR A TEST: K21 posts an update\nnot news"),
]


def _env_import(folder: Path):
    """The environment's modules import by bare name, as in their container: put its folder on the import path. No
    bytecode cache is written beside the shipped files, which rgym mounts into the environment's container."""
    sys.dont_write_bytecode = True
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))


def _ms(d: date) -> int:
    return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp() * 1000)


def _days(first: date, last: date) -> list[date]:
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def _px(x: float) -> str:
    """A made-up price as the API writes numbers: a string with at least one decimal."""
    s = f"{x:.{SCALE}f}".rstrip("0")
    return s + "0" if s.endswith(".") else s


# ------------------------------------------------------------------------------------------------ the prices

class Prices:
    """One random walk per coin, a value every minute from `first` to `last` (both whole days, UTC): a common market
    move with a per-coin beta, the coin's own noise and a small per-coin drift (so the program's sleeves take
    sides); and a daily notional volume per coin, K00 trading the most. Deterministic for a seed."""

    def __init__(self, coins: int = COINS, first: date = LAKE_FIRST, last: date = WORLD_LAST, seed: int = SEED):
        rng = np.random.default_rng(seed)
        self.coins = [f"K{i:02d}" for i in range(coins)]
        self.first, self.last = first, last
        self.t0 = _ms(first)
        n = ((last - first).days + 1) * 1440
        mkt = rng.normal(0, 0.00054, n)
        beta = rng.uniform(0.5, 1.6, coins)
        drift = rng.normal(0, 0.000008, coins)
        r = mkt[:, None] * beta[None, :] + rng.normal(0, 0.0008, (n, coins)) + drift[None, :]
        start = rng.uniform(5, 500, coins)                 # each coin's first price
        self.px = np.round(start[None, :] * np.exp(np.cumsum(r, axis=0)), SCALE)
        level = 2e6 * (1 + np.arange(coins))[::-1]
        self.ntl = np.round(level[None, :] * np.exp(rng.normal(0, 0.3, (n // 1440, coins))))     # per day
        self.oi = np.round(1e6 / start * (1 + 0.1 * rng.random(coins)), 2)

    def minute(self, t: int) -> int:
        """The row of the minute that starts at t (ms)."""
        return (t - self.t0) // MIN_MS

    def at(self, t: int, k: int) -> float:
        return float(self.px[self.minute(t), k])

    def day_ntl(self, t: int, k: int) -> float:
        return float(self.ntl[(t - self.t0) // DAY_MS, k])


# ------------------------------------------------------------------------------------------------ the world

def write_world(root: Path, prices: Prices, first: date = WORLD_FIRST, last: date = WORLD_LAST,
                name: str = "made-up-market-v1") -> Path:
    """A market world of the days first..last into `root`, with the shipped writer (hl_store.PackWriter). Its span
    starts the day after `first`, which is the day the readers look back into."""
    _env_import(MARKET_DIR)
    import hl_store

    root.mkdir(parents=True, exist_ok=True)
    universe = [{"szDecimals": 2, "name": c, "maxLeverage": 10, "marginTableId": 10} for c in prices.coins]
    meta = {"universe": universe, "collateralToken": 0,
            "marginTables": [[10, {"description": "", "marginTiers": [{"lowerBound": "0.0", "maxLeverage": 10}]}]]}
    (root / "meta.json").write_text(json.dumps(meta))
    (root / "coins.json").write_text(json.dumps({u["name"]: {"meta": u} for u in universe}))
    span = {"start": f"{first + timedelta(days=1)}T00:00:00Z", "end": f"{last + timedelta(days=1)}T00:00:00Z",
            "lookback_start": f"{first}T00:00:00Z"}
    (root / "build.json").write_text(json.dumps({"name": name, "note": MADE_UP, "coins": prices.coins, "span": span,
                                                 "book_max_age_ms": 2 * HOUR_MS}, indent=1))
    (root / "README.txt").write_text(f"{name}: {MADE_UP}.\n")

    funding = {c: [] for c in prices.coins}
    for d in _days(first, last):
        day, d0 = d.strftime("%Y%m%d"), _ms(d)
        ctx: dict[str, list] = {}
        mids: dict[str, list] = {}
        books, trades, marks, candles = {}, {}, {}, {}
        for h in range(24):
            hh, h0 = f"{h:02d}", d0 + h * HOUR_MS
            for k, coin in enumerate(prices.coins):
                funding[coin].append({"coin": coin, "fundingRate": "0.0000125", "premium": "0.0", "time": h0})
                ts = [h0 + m * MIN_MS for m in range(60)]
                pxs = [prices.at(t, k) for t in ts]
                books[f"{coin}/{hh}"] = [_book(coin, t, p) for t, p in zip(ts, pxs)]
                mids.setdefault(hh, []).append({"coin": coin, "time": ts, "mid": [_px(p) for p in pxs]})
                marks[f"{coin}/{hh}"] = [{"time": t, "oracle": _px(p), "mark": _px(p)} for t, p in zip(ts, pxs)]
                trades[f"{coin}/{hh}"] = [
                    {"coin": coin, "side": "B" if m % 2 else "A", "px": _px(p), "sz": _sz(p, 1_000), "time": t + 30_000,
                     "hash": "0x" + hashlib.sha256(f"{coin}{t}".encode()).hexdigest(), "tid": (t // MIN_MS) * 100 + k}
                    for m, (t, p) in enumerate(zip(ts, pxs))]
                candles.setdefault(coin, []).extend(
                    {"t": t, "T": t + MIN_MS - 1, "s": coin, "i": "1m", "o": _px(p), "c": _px(p), "h": _px(p),
                     "l": _px(p), "v": _sz(p, 1_000), "n": 1} for t, p in zip(ts, pxs))
                for t, p in zip(ts, pxs):
                    ctx.setdefault(hh, []).append(_ctx(prices, coin, k, t, p))
        _packs(hl_store, root / "book" / day, books)
        _packs(hl_store, root / "trades" / day, trades)
        _packs(hl_store, root / "marks" / day, marks)
        _packs(hl_store, root / "candles_1m" / day, candles, time_key="t")
        _packs(hl_store, root / "ctx" / day, {hh: sorted(rows, key=lambda r: (r["time"], r["coin"]))
                                              for hh, rows in ctx.items()})
        with hl_store.PackWriter(root / "mids" / day) as w:
            for hh in sorted(mids):
                rows = sorted(mids[hh], key=lambda r: r["coin"])
                w.add(hh, rows, span=(rows[0]["time"][0], rows[0]["time"][-1]))
    _packs(hl_store, root / "api" / "funding", funding)
    return root


def _sz(px: float, usdc: float) -> str:
    return f"{max(round(usdc / px, 2), 0.01):.2f}"


def _book(coin: str, t: int, px: float) -> dict:
    tick = max(round(px * 1e-4, SCALE), 10 ** -SCALE)
    bids = [{"px": _px(px - tick * (i + 1)), "sz": _sz(px, LEVEL_USDC), "n": 1} for i in range(LEVELS)]
    asks = [{"px": _px(px + tick * (i + 1)), "sz": _sz(px, LEVEL_USDC), "n": 1} for i in range(LEVELS)]
    return {"coin": coin, "time": t, "levels": [bids, asks]}


def _ctx(prices: Prices, coin: str, k: int, t: int, px: float) -> dict:
    prev = prices.at(max(t - DAY_MS, prices.t0), k)
    imp = max(round(px * 2e-4, SCALE), 10 ** -SCALE)
    ntl = prices.day_ntl(t, k)
    return {"time": t, "coin": coin, "funding": "0.0000125", "openInterest": f"{prices.oi[k]:.2f}",
            "prevDayPx": _px(prev), "dayNtlVlm": f"{ntl:.1f}", "premium": "0.0", "oraclePx": _px(px), "markPx": _px(px),
            "midPx": _px(px), "impactPxs": [_px(px - imp), _px(px + imp)], "dayBaseVlm": f"{ntl / px:.2f}"}


def _packs(hl_store, stem: Path, keyed: dict[str, list], time_key: str = "time") -> None:
    with hl_store.PackWriter(stem) as w:
        for key in sorted(keyed):
            rows = keyed[key]
            w.add(key, rows, [r[time_key] for r in rows])


# ------------------------------------------------------------------------------------------------ the lake

def write_lake(root: Path, prices: Prices, first: date = LAKE_FIRST, last: date = LAKE_LAST,
               name: str = "made-up-lake-v1") -> Path:
    """A lake store of the days first..last into `root`, with the shipped writer (hl_lakestore.write_day): the
    `contexts` dataset, one row per coin every LAKE_STEP minutes, prices with SCALE decimals; one catalog."""
    _env_import(MARKET_DIR)
    import pyarrow as pa
    import hl_lakestore

    root.mkdir(parents=True, exist_ok=True)
    scales = {"funding": 7, "open_interest": 2, "prev_day_px": SCALE, "day_ntl_vlm": 0, "premium": 0,
              "oracle_px": SCALE, "mark_px": SCALE, "mid_px": SCALE, "impact_bid_px": SCALE, "impact_ask_px": SCALE}
    files, n_coins = {}, len(prices.coins)
    for d in _days(first, last):
        day = d.isoformat()
        rows = np.arange(prices.minute(_ms(d)), prices.minute(_ms(d) + DAY_MS), LAKE_STEP)
        per = len(rows)
        t = np.tile(prices.t0 + rows * MIN_MS, n_coins)                       # rows by coin, then time
        px = prices.px[rows].T.reshape(-1)
        prev = prices.px[np.maximum(rows - 1440, 0)].T.reshape(-1)
        ntl = np.repeat(prices.ntl[(_ms(d) - prices.t0) // DAY_MS], per)
        imp = np.maximum(np.round(px * 2e-4, SCALE), 10 ** -SCALE)

        def scaled(x, k):
            return pa.array(np.round(np.asarray(x) * 10 ** k).astype(np.int64), pa.int64())

        cols = {"time": pa.array(t, pa.int64()), "funding": scaled(np.full(t.shape, 0.0000125), 7),
                "open_interest": scaled(np.repeat(prices.oi, per), 2), "prev_day_px": scaled(prev, SCALE),
                "day_ntl_vlm": scaled(ntl, 0), "premium": scaled(np.zeros(t.shape), 0),
                "oracle_px": scaled(px, SCALE), "mark_px": scaled(px, SCALE), "mid_px": scaled(px, SCALE),
                "impact_bid_px": scaled(px - imp, SCALE), "impact_ask_px": scaled(px + imp, SCALE)}
        t_first, t_last = int(t[0]), int(t[per - 1])
        coins = {c: [per, t_first, t_last] for c in prices.coins}
        path = hl_lakestore.day_path(root, "contexts", day)
        size = hl_lakestore.write_day(path, "contexts", day, hl_lakestore.coin_column([(c, per) for c in prices.coins]),
                                      cols, scales, coins)
        files[day] = [size, hashlib.sha256(path.read_bytes()).hexdigest(), per * n_coins]
    (root / "store.json").write_text(json.dumps({"format": hl_lakestore.STORE_FORMAT, "name": name,
                                                 "datasets": {"contexts": hl_lakestore.SPECS["contexts"]}}, indent=1))
    end = (last + timedelta(days=1)).isoformat()
    (root / "catalogs").mkdir(exist_ok=True)
    (root / "catalogs" / f"{end}.json").write_text(json.dumps({
        "format": hl_lakestore.CATALOG_FORMAT, "store": name, "end": end, "previous": None, "valid_from": None,
        "datasets": {"contexts": {"coins": {c: [first.isoformat(), last.isoformat()] for c in prices.coins},
                                  "notes": [MADE_UP], "short_days": [], "gaps": [], "files": files}}}, indent=1))
    return root


# ------------------------------------------------------------------------------------------------ the news

def bwenews_rows(posts=BWENEWS_POSTS) -> list[dict]:
    """The channel file's rows of made-up posts, by the shipped item rule (channels.to_item): ITEM_KEYS and
    seen_ns, oldest first."""
    _env_import(NEWS_DIR)
    import channels

    rows = []
    for pid, when, text in posts:
        t_ms = int(datetime.strptime(when, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp() * 1000)
        post = {"id": pid, "t_ms": t_ms, "text": text, "url": f"https://made-up.invalid/bwenews/{pid}", "links": []}
        item, seen = channels.to_item("bwenews", post)
        rows.append({**item, "seen_ns": seen})
    return sorted(rows, key=lambda r: (r["seen_ns"], r["id"]))


def write_bwenews(root: Path, posts=BWENEWS_POSTS) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    with open(root / "bwenews.jsonl", "w", encoding="utf-8") as f:
        for r in bwenews_rows(posts):
            f.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")
    return root


def gdelt_files() -> dict[str, int]:
    """Each GDELT fixture file and its first-seen time (ns), by the shipped rule."""
    _env_import(NEWS_DIR)
    import gdelt
    return {n: gdelt.seen_ns_of_file(n, u) for n, u in GDELT_UPLOAD_US.items()}


def write_gdelt(root: Path) -> dict[str, int]:
    """An index at `root` of the English rows of the committed GDELT fixture files, each at its file's first-seen
    time, the files oldest first, with the shipped writer (gdelt.create_index, gdelt.add_rows). The index's files lie
    flat in `root`, as in the published artifact. Returns the writer's counts."""
    _env_import(NEWS_DIR)
    import gdelt

    index = gdelt.create_index(root)
    writer = index.writer(50_000_000, 1)
    seen: set[int] = set()
    counts: dict[str, int] = {}
    for name, seen_ns in sorted(gdelt_files().items(), key=lambda kv: kv[1]):
        lines = (GDELT_FIXTURES / f"{name}.gal.jsonl").read_text(encoding="utf-8").splitlines()
        rows = [{"seen_ns": seen_ns, **gdelt.gal_fields(r)} for r in map(json.loads, lines) if r.get("lang") == "en"]
        for k, v in gdelt.add_rows(writer, rows, seen).items():
            counts[k] = counts.get(k, 0) + v
    writer.commit()
    writer.wait_merging_threads()
    return counts


def news_in(lo_ns: int, hi_ns: int, sources=("gdelt", "bwenews"), root: Path | None = None) -> list[dict]:
    """The items of the made-up channel file and of the GDELT index at `root` (written by write_gdelt) first seen in
    (lo_ns, hi_ns], by the shipped sources, ordered by (seen_at, id) as the service orders them."""
    _env_import(NEWS_DIR)
    import channels
    import gdelt

    out = []
    if "bwenews" in sources:
        out += channels.ChannelSource("bwenews", bwenews_rows()).between(lo_ns, hi_ns)
    if "gdelt" in sources and root is not None:
        out += gdelt.GdeltIndex(root).between(lo_ns, hi_ns)
    return sorted(out, key=lambda it: (it["seen_at"], it["id"]))


# ------------------------------------------------------------------------------------------------ the copy

@dataclass
class StackCopy:
    """A copy of the content bound to made-up artifacts (the module docstring)."""
    root: Path
    env: dict[str, str] = field(default_factory=dict)      # host variable -> the artifact's folder
    artifacts: dict[str, Path] = field(default_factory=dict)       # <environment>.<entry> -> the artifact's folder

    @property
    def task(self) -> Path:
        return self.root / "tasks" / PREFIX / "trading"

    def env_dir(self, name: str) -> Path:
        return self.root / "worlds" / PREFIX / name


def stack_copy(dest: Path, market: bool = True, prices: Prices | None = None) -> StackCopy:
    """Copy the content into `dest` in the shape that keeps its names, write the made-up artifacts and bind them
    (the module docstring). market=False copies the news environment alone, with no task."""
    from rgym import manifest
    from rgym.driver import artifacts

    dest.mkdir(parents=True, exist_ok=True)
    copy = StackCopy(dest)
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "artifacts")
    names = ["news"] + (["hyperliquid-market"] if market else [])
    for name in names:
        shutil.copytree(PACKAGE / "envs" / name, copy.env_dir(name), ignore=ignore)
    if market:
        shutil.copytree(PACKAGE / "tasks" / "trading", copy.task, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        task_yaml = copy.task / "task.yaml"
        task = yaml.safe_load(task_yaml.read_text(encoding="utf-8"))
        for name in names:
            entry = task["world"]["environments"][name]
            assert entry["use"] == f"../../envs/{name}", entry          # the shipped task names them by path
            entry["use"] = f"../../../worlds/{PREFIX}/{name}"
        task_yaml.write_text(yaml.safe_dump(task, sort_keys=False), encoding="utf-8")

    real = {e["name"]: e for e in yaml.safe_load((PACKAGE / "datasets" / "registry.yaml").read_text(encoding="utf-8"))}
    if market and prices is None:
        prices = Prices()
    writers = {"world": lambda p: write_world(p, prices), "lake": lambda p: write_lake(p, prices),
               "channels": write_bwenews, "gdelt": write_gdelt}
    entries = []
    for name in names:
        env_dir = copy.env_dir(name)
        spec = yaml.safe_load((env_dir / "env.yaml").read_text(encoding="utf-8"))
        for entry in spec["data"]:
            artifact, holds = ARTIFACTS[entry["name"]]
            folder = dest / "data" / artifact
            writers[entry["name"]](folder)
            out = env_dir / "artifacts" / f"{artifact}{artifacts.MANIFEST_SUFFIX}"
            out.parent.mkdir(exist_ok=True)
            m = artifacts.pack_to(folder, out, note=holds)
            row = {"name": artifact, "digest": m["digest"], "bytes": m["bytes"], "files": m["count"],
                   "audience": "agent", "licence": holds, "note": holds,
                   "availability": "Test data: bound to its folder by its host variable."}
            if real[entry["artifact"]].get("layout"):
                row["layout"] = real[entry["artifact"]]["layout"]
            entries.append(row)
            entry["artifact"] = artifact
            copy.env[manifest.data_var(name, entry["name"])] = str(folder)
            copy.artifacts[f"{name}.{entry['name']}"] = folder
        if name == "hyperliquid-market":
            spec["span"] = {"start": f"{LAKE_FIRST}T00:00:00Z", "end": f"{WORLD_LAST + timedelta(days=1)}T00:00:00Z"}
        (env_dir / "env.yaml").write_text(yaml.safe_dump(spec, sort_keys=False), encoding="utf-8")
    (dest / "datasets").mkdir(exist_ok=True)
    (dest / "datasets" / "registry.yaml").write_text(yaml.safe_dump(entries, sort_keys=False), encoding="utf-8")
    return copy


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Write the stack tests' made-up copy of the content into DEST and print "
                                             "the host variables that bind its data (run rgym from DEST).")
    ap.add_argument("dest", type=Path)
    ap.add_argument("--news-only", action="store_true", help="the news environment alone, with no task and no market")
    args = ap.parse_args(argv)
    if args.dest.exists() and any(args.dest.iterdir()):
        ap.error(f"{args.dest} exists and is not empty")
    copy = stack_copy(args.dest.resolve(), market=not args.news_only)
    for var, folder in sorted(copy.env.items()):
        print(f"export {var}={folder}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
