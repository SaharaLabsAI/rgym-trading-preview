"""The data lake of the Hyperliquid market world: bulk market data, served at `proxy-datalake.internal` by
market_env.py. The service reads the lake store (hl_lakestore.py) and takes from this module the dataset descriptions
(DATASETS), the time cut (visible_from, last_visible_day) and LakeError. The rest of the module is the lake's first
file format, with its writers and its reader (Lake): a lake store is converted from it, and the published data holds
no file of it. Standard library only.

The first format's artifact:

    lake.json                       the catalog: per dataset its coins (first and last day), notes and short days; the
                                    span, the eras of the trade sources, the build's sources and checks
    <dataset>/<COIN>.bin, .idx.json a bundle: the coin's files, each a complete csv.gz, end to end; the index
                                    {"format": "ow-hl-bundle-1", "files": {period: [offset, length, sha256, rows,
                                    t_first, t_last]}} (times ms; null for a file without rows)
    <dataset>/<COIN>/<YYYY-MM>.bin  a daily dataset's bundle split by month (MonthWriter): a complete month's part is
                                    the same bytes in every later build, so stored once (content-addressed storage);
                                    read as one bundle
    universe/all.bin, .idx.json     the coins of each day, one file per day

A period is "YYYY-MM-DD" (a day's file) or "YYYY-MM" (a month's). The time cut: a row can be read DELAY (a minute)
after it closes, so day D's file is visible from D+1 00:01 UTC, a minute after its last row can close; a month's file
from 00:01 UTC on the first day of the next month, the instant its last day's would be.
A monthly dataset lists the days of a month that is not yet complete as daily files (the builder writes them for the
months a window's nows can fall in).

An extended lake (a lake grows by the rule "add, never change") is the previous lake's files, every one byte for
byte, plus one folder per extension, named after its frontier F (the previous lake's exclusive end day, the first day
the extension adds):

    ext/<F>/lake.json               the catalog from F+1 00:01 UTC on ("valid_from": visible_from(F), the first
                                    moment any of the extension's files is visible): the previous catalog with the
                                    new days, coins, short days and gaps added. lake.json (the base's) answers every
                                    now before the first extension's valid_from; each ext/<F>/lake.json every now from
                                    its valid_from to the next one's. So every now before an extension's first new
                                    file, the end instant F included, is answered by the catalog that answered it
                                    before
    ext/<F>/<dataset>.bin, .idx.json  a pack: one dataset's new files for every coin, end to end; the index
                                    {"format": "ow-hl-pack-1", "dataset", "frontier": "<F>T00:00:00Z",
                                     "coins": {COIN: {period: [offset, length, sha256, rows, t_first, t_last]}}}
                                    (universe: the one coin "all"). Periods are the new days (every dataset) and,
                                    for a monthly dataset, each month that becomes complete in the extension: that
                                    month's file is the rows of its daily files, base days and new days, in order

One pack per dataset and extension, keyed by coin, not one part per coin: a weekly extension adds 23 files (11
packs of two files and a catalog), where a part per coin and dataset would add about 3,800 at October 2026's coins
(234 with contexts, 178 with trades; ten per-coin datasets; two files a part), about 200,000 a year on top of the
base's 38,085, each one an object in the store, a manifest line and a read for the extension check. The cost is
one index per pack holding every coin (a week of contexts: about 1,600 entries), read once and kept.

A coin's files are the base's (a bundle, or month parts read as one) and the entries of every pack that has the coin,
in frontier order (View). A pack's entry never reaches back (new_period): a pack with frontier F holds only days from
F on and months that end after F (the month that holds F, and later ones), never a day or a whole month the previous
lake already covers, though such an entry would only become visible after F (day F-1 and a month ending at F, both at
F 00:01). PackWriter refuses to write one, View never serves one, and Lake refuses a pack whose index names another
frontier or dataset than its folder and name. The one period a pack
may hold that an earlier file also has is the month that holds F, partial in the previous lake: the base writes the
current month's file too, visible only when the month is complete, which is after the frontier; the pack's complete
month replaces it. When the packs grow many, a new build of the whole lake packs everything again.

    w = BundleWriter(stem); w.add(period, csv_bytes, rows, t_first, t_last); w.close()   (MonthWriter: the same calls)
    w = PackWriter(stem, dataset, frontier_day); w.add_gz(coin, period, gz_bytes, rows, t_first, t_last); w.close()
    lake = Lake(root); lake.datasets(now); lake.coins(ds, now); lake.files(ds, coin, start, end, now, base)
    lake.read(ds, coin, period, now) -> (bytes, sha256) | None
    lake.catalog_at(now) -> the catalog that answers at now; lake.view(ds, coin) -> every file, unfiltered (builders)
    lake.frontiers -> the extensions' frontiers (ms), oldest first; lake.end -> the exclusive end day of the newest

File descriptors: none is held between reads. Every read of a bundle, a month part or a pack opens the file, reads
its range (os.pread) and closes it, so the open descriptors stay bounded whatever the coins, parts and extensions
(the service process also serves the info API and the paper exchange: tests/unit/market/
test_lake_handles.py reads a lake of many coins and parts under a low RLIMIT_NOFILE). Indexes and catalogs are read
whole and kept in memory.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

__all__ = ["BUNDLE_FORMAT", "LAKE_FORMAT", "PACK_FORMAT", "EXT", "DATASETS", "BundleWriter", "MonthWriter",
           "PackWriter", "Bundle", "Parts", "Pack", "View", "open_bundle", "Lake", "LakeError", "DELAY", "visible_from",
           "last_visible_day", "new_period", "day_ms", "iso_ms", "ms_iso"]

BUNDLE_FORMAT = "ow-hl-bundle-1"
LAKE_FORMAT = "ow-hl-lake-1"
PACK_FORMAT = "ow-hl-pack-1"
EXT = "ext"                                   # ext/<frontier day>/: one extension's files
GZIP_LEVEL = 6
DAY = 86_400_000
DELAY = 60_000                                # a row can be read this long after it closes, a day's file after the day
FILES_TIME_CUT = ("day D's files appear about a minute after midnight UTC on day D+1, when day D is complete; a month's "
                  "file when its last day's would; the current month's days come as daily files")   # /v1/datasets'
RE_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
RE_MONTH = re.compile(r"^\d{4}-\d{2}$")

_PX, _SZ = "USDC", "coin"
_KLINE = [
    ("open_time", "ms", "the bar's start (UTC)"),
    ("open", _PX, "the first trade's price; liquidations count in volume but do not set open, high, low or close. A "
                  "bar without trades opens, closes and spans at the previous close, with zero volume"),
    ("high", _PX, ""), ("low", _PX, ""), ("close", _PX, ""),
    ("volume", _SZ, "size traded"),
    ("quote_volume", _PX, "the sum of price times size"),
    ("trades", "count", ""),
    ("taker_buy_volume", _SZ, "size bought by takers"),
    ("taker_buy_quote_volume", _PX, ""),
    ("liq_long_volume", _SZ, "size of liquidated long positions"),
    ("liq_short_volume", _SZ, "size of liquidated short positions"),
]
_KLINE_ABOUT = ("{iv} candles of a main-dex perpetual, built from every trade (see trades), from the coin's first "
                "trade in the lake on; a delisted coin's end with the day of its last trade")
# Dataset -> its description. `cadence`: daily files, or monthly files (with daily ones for a month not yet complete);
# `per_coin`: one file per coin and period, else one per period. The words are served to agents (GET /v1/datasets and
# /v2/datasets), and a lake store carries a copy of them in its store.json, made when it is converted: they must hold
# for a lake that starts on any day.
DATASETS: dict[str, dict[str, Any]] = {
    "universe": {
        "cadence": "daily", "per_coin": False,
        "about": "every main-dex perpetual with data in the lake up to the day, delisted ones included: the coin list "
                 "as of each day",
        "fields": [("coin", "", ""), ("first_day", "date", "the first day the lake has data for the coin"),
                   ("last_trade_day", "date", "the last day up to this one with a trade; empty before trades start"),
                   ("delisted_at", "ms", "when the coin was delisted, if on or before this day: the settlement's "
                                         "time, or the end of its last active day (delisted_by)"),
                   ("delisted_by", "", "settlement | last_activity"),
                   ("sz_decimals", "", "as in today's meta (POST /info {\"type\": \"meta\"})"),
                   ("max_leverage", "", "as in today's meta")],
    },
    "contexts": {
        "cadence": "daily", "per_coin": True,
        "about": "per-minute market state of a perpetual, as Hyperliquid publishes it; a missing minute is a missing "
                 "row (see short_days)",
        "fields": [("time", "ms", "the minute; the values are the state just before it"),
                   ("funding", "rate", "the hourly funding rate the market implies at the time"),
                   ("open_interest", _SZ, "as Hyperliquid reports it"),
                   ("prev_day_px", _PX, "the price about 24 h earlier"),
                   ("day_ntl_vlm", _PX, "notional volume of the last 24 h"),
                   ("premium", "rate", ""), ("oracle_px", _PX, ""), ("mark_px", _PX, ""), ("mid_px", _PX, ""),
                   ("impact_bid_px", _PX, ""), ("impact_ask_px", _PX, "")],
    },
    "funding": {
        "cadence": "monthly", "per_coin": True,
        "about": "hourly funding settlements of a perpetual, from the lake's first day, or the coin's listing if later",
        "fields": [("time", "ms", "the settlement"), ("funding_rate", "rate", "paid by longs to shorts when positive"),
                   ("premium", "rate", "")],
    },
    **{f"klines_{iv}": {"cadence": "daily" if iv in ("1m", "5m") else "monthly", "per_coin": True,
                        "about": _KLINE_ABOUT.format(iv=iv), "fields": _KLINE}
       for iv in ("1m", "5m", "15m", "1h", "4h", "1d")},
    "trades": {
        "cadence": "daily", "per_coin": True,
        "about": "every trade of a perpetual, without addresses, in the exchange's order",
        "fields": [("time", "ms", ""), ("px", _PX, ""), ("sz", _SZ, ""),
                   ("side", "", "B: the taker bought; A: the taker sold"),
                   ("tid", "", "Hyperliquid's trade id; empty where the source has none"),
                   ("liquidation", "", "0, or the liquidation's method (market, backstop); empty where unknown"),
                   ("twap", "", "1 if the taker order was a TWAP slice, else 0; empty where unknown"),
                   ("builder", "", "1 if the taker order carried a builder code, else 0; empty where unknown")],
    },
    "positioning": {
        "cadence": "monthly", "per_coin": True,
        "about": "who holds a perpetual, hourly, from the positions each funding settlement pays: aggregates only",
        "fields": [("time", "ms", "the hour of the settlement"), ("long_oi", _SZ, "sum of long positions"),
                   ("short_oi", _SZ, "sum of short positions"), ("long_accounts", "count", ""),
                   ("short_accounts", "count", ""),
                   ("top10_share", "", "share of long plus short size held by the 10 largest accounts"),
                   ("top100_share", "", "the same for the 100 largest"),
                   ("hhi", "", "Herfindahl index of the accounts' shares of long plus short size, 0 to 1"),
                   ("hlp_net", _SZ, "net position of the Hyperliquidity Provider vault and its sub-vaults")],
    },
}


def header(dataset: str) -> bytes:
    return (",".join(f[0] for f in DATASETS[dataset]["fields"]) + "\n").encode()


def gz(data: bytes) -> bytes:
    """A csv.gz file's bytes: deterministic (no name, mtime 0, one level)."""
    return gzip.compress(data, compresslevel=GZIP_LEVEL, mtime=0)


def day_ms(d: date) -> int:
    return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp() * 1000)


def _period_end(period: str) -> date:
    """The day after the period's last day."""
    if RE_DAY.fullmatch(period):
        return date.fromisoformat(period) + timedelta(1)
    y, m = int(period[:4]), int(period[5:7])
    return date(y + (m == 12), m % 12 + 1, 1)


def visible_from(period: str) -> int:
    """ms: when a period's file appears (the module docstring's time cut)."""
    return day_ms(_period_end(period)) + DELAY


def new_period(period: str, frontier: int) -> bool:
    """Whether an extension with this frontier (ms, a day's 00:00 UTC) may hold the period: a day from the frontier
    on, or a month that ends after it (the month that holds the frontier, or a later one). A day or a whole month
    before the frontier is the previous lake's, even where its file would only become visible after the frontier."""
    return bool(RE_DAY.fullmatch(period) or RE_MONTH.fullmatch(period)) and day_ms(_period_end(period)) > frontier


def last_visible_day(now: int) -> date:
    """The last day whose files are visible at now."""
    return datetime.fromtimestamp((now - DAY - DELAY) // 1000, tz=timezone.utc).date()


def iso_ms(s: str) -> int:
    """'2026-10-27T00:00:00Z' -> ms."""
    return int(datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp() * 1000)


def ms_iso(t: int) -> str:
    return datetime.fromtimestamp(t / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class LakeError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


# ---------------------------------------------------------------------------------------------- bundles

class BundleWriter:
    """Writes one bundle; periods strictly ascending. `add` gzips CSV bytes (a header line, then rows); `add_gz` takes
    a csv.gz file already made (a copy between bundles)."""

    def __init__(self, stem: str | os.PathLike):
        self.bin, self.idx = Path(str(stem) + ".bin"), Path(str(stem) + ".idx.json")
        self.bin.parent.mkdir(parents=True, exist_ok=True)
        self._tmp = self.bin.with_name(self.bin.name + ".part")
        self._f = open(self._tmp, "wb")
        self._files: dict[str, list] = {}
        self._last: str | None = None
        self._off = 0

    def add(self, period: str, csv: bytes, rows: int, t_first: int | None, t_last: int | None) -> None:
        self.add_gz(period, gz(csv), rows, t_first, t_last)

    def add_gz(self, period: str, data: bytes, rows: int, t_first: int | None, t_last: int | None,
               sha: str | None = None) -> None:
        if self._last is not None and period <= self._last:
            raise ValueError(f"bundle periods must be strictly ascending: {period!r} after {self._last!r}")
        self._f.write(data)
        self._files[period] = [self._off, len(data), sha or hashlib.sha256(data).hexdigest(), rows, t_first, t_last]
        self._off += len(data)
        self._last = period

    def close(self) -> dict:
        self._f.close()
        tmp = self.idx.with_name(self.idx.name + ".part")
        tmp.write_text(json.dumps({"format": BUNDLE_FORMAT, "files": self._files}, separators=(",", ":"),
                                  sort_keys=True) + "\n")
        os.replace(self._tmp, self.bin)
        os.replace(tmp, self.idx)
        return self._files

    def __enter__(self) -> "BundleWriter":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is None:
            self.close()
        else:
            self._f.close()
            self._tmp.unlink(missing_ok=True)


class MonthWriter:
    """Writes a coin's daily files as one bundle per month, <stem>/<YYYY-MM>.bin and .idx.json; periods ascending."""

    def __init__(self, stem: str | os.PathLike):
        self.dir = Path(stem)
        self._w: BundleWriter | None = None
        self._month: str | None = None

    def add(self, period: str, csv: bytes, rows: int, t_first: int | None, t_last: int | None) -> None:
        self.add_gz(period, gz(csv), rows, t_first, t_last)

    def add_gz(self, period: str, data: bytes, rows: int, t_first: int | None, t_last: int | None,
               sha: str | None = None) -> None:
        if period[:7] != self._month:
            if self._month is not None and period[:7] < self._month:
                raise ValueError(f"bundle periods must be ascending: {period!r} after the month {self._month!r}")
            self.close()
            self._w, self._month = BundleWriter(self.dir / period[:7]), period[:7]
        assert self._w is not None
        self._w.add_gz(period, data, rows, t_first, t_last, sha)

    def close(self) -> dict:
        if self._w is not None:
            self._w.close()
            self._w = None
        return {}

    def __enter__(self) -> "MonthWriter":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._w is not None:
            self._w.__exit__(exc_type, exc, tb)
            self._w = None


def _pread(path: Path, length: int, off: int) -> bytes:
    """`length` bytes of `path` at `off`, the file open only for this read. No reader of the lake keeps a file open
    between reads: the lake, the info API and the paper exchange share one process (market_env.py), and a bundle
    held open per month part of every cached coin ran that process out of descriptors ("Too many open files" after a
    few thousand lake reads, every later request a 500). An open and a close cost microseconds
    beside the file's transfer."""
    fd = os.open(path, os.O_RDONLY)
    try:
        data = os.pread(fd, length, off)
    finally:
        os.close(fd)
    if len(data) != length:
        raise OSError(f"{path}: short read of {length} bytes at {off}")
    return data


class Bundle:
    """One bundle's index; read() opens the file for that read only (_pread), so a bundle holds no descriptor."""

    def __init__(self, stem: str | os.PathLike):
        self.bin = Path(str(stem) + ".bin")
        idx = json.loads(Path(str(stem) + ".idx.json").read_bytes())
        if idx.get("format") != BUNDLE_FORMAT:
            raise ValueError(f"{stem}: format {idx.get('format')!r}, expected {BUNDLE_FORMAT!r}")
        self.files: dict[str, list] = idx["files"]
        self.periods = sorted(self.files)

    def read(self, period: str) -> bytes:
        off, length = self.files[period][:2]
        return _pread(self.bin, length, off)

    def close(self) -> None:
        """Nothing to close (kept for callers that close what they open)."""


class Parts:
    """A bundle split by month (MonthWriter's): the parts' indexes as one."""

    def __init__(self, folder: str | os.PathLike):
        self._parts = [Bundle(Path(str(i)[: -len(".idx.json")])) for i in sorted(Path(folder).glob("*.idx.json"))]
        self._of: dict[str, Bundle] = {p: b for b in self._parts for p in b.files}
        self.files: dict[str, list] = {p: b.files[p] for p, b in self._of.items()}
        self.periods = sorted(self.files)

    def read(self, period: str) -> bytes:
        return self._of[period].read(period)

    def close(self) -> None:
        for b in self._parts:
            b.close()


def open_bundle(stem: str | os.PathLike) -> Bundle | Parts | None:
    """The bundle at <stem>.bin, or the month parts in <stem>/, or None."""
    if Path(str(stem) + ".idx.json").is_file():
        return Bundle(stem)
    if Path(stem).is_dir():
        return Parts(stem)
    return None


# ---------------------------------------------------------------------------------------------- packs (extensions)

class PackWriter:
    """Writes one extension's pack of a dataset, ext/<F>/<dataset>.bin and .idx.json: coins ascending, and within a
    coin periods strictly ascending, each a new period of the frontier (new_period: a pack never reaches back)."""

    def __init__(self, stem: str | os.PathLike, dataset: str, frontier: str):
        if dataset not in DATASETS or not RE_DAY.fullmatch(frontier):
            raise ValueError(f"a pack of a known dataset and a frontier day: {dataset!r}, {frontier!r}")
        self.bin, self.idx = Path(str(stem) + ".bin"), Path(str(stem) + ".idx.json")
        self.bin.parent.mkdir(parents=True, exist_ok=True)
        self.dataset, self.frontier = dataset, frontier + "T00:00:00Z"
        self._f_ms = iso_ms(self.frontier)
        self._tmp = self.bin.with_name(self.bin.name + ".part")
        self._f = open(self._tmp, "wb")
        self._coins: dict[str, dict[str, list]] = {}
        self._last: tuple[str, str] | None = None
        self._off = 0

    def add_gz(self, coin: str, period: str, data: bytes, rows: int, t_first: int | None, t_last: int | None,
               sha: str | None = None) -> None:
        if not new_period(period, self._f_ms):
            raise ValueError(f"{self.dataset}/{coin}: period {period!r} is not after the frontier {self.frontier}")
        if self._last is not None and (coin, period) <= self._last:
            raise ValueError(f"pack entries must ascend by coin, then period: {(coin, period)} after {self._last}")
        self._f.write(data)
        self._coins.setdefault(coin, {})[period] = [self._off, len(data), sha or hashlib.sha256(data).hexdigest(),
                                                    rows, t_first, t_last]
        self._off += len(data)
        self._last = (coin, period)

    def add(self, coin: str, period: str, csv: bytes, rows: int, t_first: int | None, t_last: int | None) -> None:
        self.add_gz(coin, period, gz(csv), rows, t_first, t_last)

    def close(self) -> int:
        """Writes the index; returns the entries."""
        self._f.close()
        tmp = self.idx.with_name(self.idx.name + ".part")
        tmp.write_text(json.dumps({"format": PACK_FORMAT, "dataset": self.dataset, "frontier": self.frontier,
                                   "coins": self._coins}, separators=(",", ":"), sort_keys=True) + "\n")
        os.replace(self._tmp, self.bin)
        os.replace(tmp, self.idx)
        return sum(len(v) for v in self._coins.values())

    def __enter__(self) -> "PackWriter":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is None:
            self.close()
        else:
            self._f.close()
            self._tmp.unlink(missing_ok=True)


class Pack:
    """One extension's pack of a dataset (PackWriter's). Reads open and close the file (_pread), as a Bundle's do."""

    def __init__(self, stem: str | os.PathLike):
        self.bin = Path(str(stem) + ".bin")
        idx = json.loads(Path(str(stem) + ".idx.json").read_bytes())
        if idx.get("format") != PACK_FORMAT:
            raise ValueError(f"{stem}: format {idx.get('format')!r}, expected {PACK_FORMAT!r}")
        self.dataset: str = idx["dataset"]
        self.frontier: int = iso_ms(idx["frontier"])
        self.coins: dict[str, dict[str, list]] = idx["coins"]

    def read(self, coin: str, period: str) -> bytes:
        off, length = self.coins[coin][period][:2]
        return _pread(self.bin, length, off)


class View:
    """A coin's files over the base (a Bundle, Parts, or nothing) and the packs that have the coin, oldest first: a
    pack's entry counts only for a new period of its frontier (new_period); an entry that would reach back is never
    served (so nothing the previous lake holds can change). A later pack's entry wins only for the month that holds
    its frontier, partial before it."""

    def __init__(self, base: Bundle | Parts | None, packs: list[Pack], coin: str):
        self._base, self._coin = base, coin
        self.files: dict[str, list] = dict(base.files) if base is not None else {}
        self._of: dict[str, Pack | None] = {p: None for p in self.files}
        for pk in packs:
            for p, e in pk.coins.get(coin, {}).items():
                if not new_period(p, pk.frontier):
                    continue
                self.files[p], self._of[p] = e, pk
        self.periods = sorted(self.files)

    def read(self, period: str) -> bytes:
        src = self._of[period]
        return self._base.read(period) if src is None else src.read(self._coin, period)  # type: ignore[union-attr]

    def close(self) -> None:
        if self._base is not None:
            self._base.close()


# ---------------------------------------------------------------------------------------------- the lake

class Lake:
    """The lake at a now: what is visible, where, and the bytes. A coin whose first file is not yet visible answers as
    a coin the lake does not have. An extended lake answers a now from the catalog valid at it (catalog_at) and a
    coin's files from the base and the packs (View); a lake without ext/ reads exactly as before."""

    def __init__(self, root: str | os.PathLike, cache: int = 64):
        self.root = Path(root)
        self.catalog = json.loads((self.root / "lake.json").read_text())
        if self.catalog.get("format") != LAKE_FORMAT:
            raise ValueError(f"{self.root}: format {self.catalog.get('format')!r}, expected {LAKE_FORMAT!r}")
        self._exts: list[tuple[int, Path, dict]] = []          # (frontier ms, folder, catalog), oldest first
        self._valid: list[int] = []                             # each catalog's valid_from, ms
        ext = self.root / EXT
        for d in sorted(ext.iterdir()) if ext.is_dir() else []:
            if d.name.startswith(".") or not d.is_dir():
                continue                                        # a desktop's .DS_Store and the like
            if not (RE_DAY.fullmatch(d.name) and (d / "lake.json").is_file()):
                raise ValueError(f"{d}: an extension is ext/<YYYY-MM-DD>/ with a lake.json")
            cat = json.loads((d / "lake.json").read_text())
            f = day_ms(date.fromisoformat(d.name))
            if cat.get("format") != LAKE_FORMAT or iso_ms(cat.get("valid_from", "")) != visible_from(d.name):
                raise ValueError(f"{d}/lake.json: format {LAKE_FORMAT!r} and valid_from "
                                 f"{ms_iso(visible_from(d.name))} (its folder day's time cut) expected")
            self._exts.append((f, d, cat))
            self._valid.append(visible_from(d.name))
        self.frontiers = [f for f, _, _ in self._exts]
        newest = self._exts[-1][2] if self._exts else self.catalog
        self.name = newest.get("name")
        self.end = newest.get("end")                            # the exclusive end day (extensions; None: the base's)
        self._packs: dict[tuple[int, str], Pack | None] = {}
        self._bundles: OrderedDict[tuple[str, str], Bundle | Parts | View] = OrderedDict()
        self._cache = cache

    def catalog_at(self, now: int) -> dict:
        """The catalog that answers at now: the newest extension's valid at now (valid_from at or before it), else
        lake.json."""
        cat = self.catalog
        for v, (_, _, c) in zip(self._valid, self._exts):
            if v <= now:
                cat = c
        return cat

    def _pack(self, i: int, ds: str) -> Pack | None:
        f, d, _ = self._exts[i]
        key = (f, ds)
        if key not in self._packs:
            stem = d / ds
            pk = Pack(stem) if Path(str(stem) + ".idx.json").is_file() else None
            if pk is not None and (pk.frontier != f or pk.dataset != ds):
                raise ValueError(f"{stem}.idx.json: its index names dataset {pk.dataset!r} and frontier "
                                 f"{ms_iso(pk.frontier)}, its folder and name {ds!r} and {ms_iso(f)}")
            self._packs[key] = pk
        return self._packs[key]

    def view(self, ds: str, coin: str) -> Bundle | Parts | View | None:
        """Every file of a coin (universe: "all") in the lake, whatever the now: what builders read."""
        packs = [pk for i in range(len(self._exts)) if (pk := self._pack(i, ds)) is not None and coin in pk.coins]
        base = open_bundle(self.root / ds / coin)
        if not packs:
            return base
        return View(base, packs, coin)

    def _bundle(self, ds: str, coin: str) -> Bundle | Parts | View | None:
        key = (ds, coin)
        b = self._bundles.get(key)
        if b is not None:
            self._bundles.move_to_end(key)
            return b
        got = self.view(ds, coin)
        if got is None:
            return None
        b = self._bundles[key] = got
        if len(self._bundles) > self._cache:
            self._bundles.popitem(last=False)[1].close()
        return b

    def _ds(self, ds: str | None, now: int) -> dict:
        if not ds:
            raise LakeError(400, "give dataset=<name>; GET /v1/datasets lists them")
        cat = self.catalog_at(now)
        if ds not in DATASETS or ds not in cat["datasets"]:
            raise LakeError(400, f"unknown dataset {ds!r}; GET /v1/datasets lists them")
        return cat["datasets"][ds]

    def _coins_at(self, ds: str, last: date, now: int) -> dict[str, list[str]]:
        """coin -> [first day, last day visible] for the coins whose first file is visible."""
        out = {}
        for coin, (first, final) in self.catalog_at(now)["datasets"][ds]["coins"].items():
            if date.fromisoformat(first) <= last:
                out[coin] = [first, min(final, last.isoformat())]
        return out

    def datasets(self, now: int) -> dict:
        last = last_visible_day(now)
        out = {}
        catalog = self.catalog_at(now)
        for ds, spec in DATASETS.items():
            cat = catalog["datasets"].get(ds)
            if cat is None:
                continue
            coins = self._coins_at(ds, last, now)
            days = [v for v in coins.values()]
            entry = {"about": spec["about"], "files": "one per coin and " + ("day" if spec["cadence"] == "daily" else
                     "month (daily for the current month)") if spec["per_coin"] else "one per day",
                     "fields": [{"name": n, "unit": u, "about": a} for n, u, a in spec["fields"]],
                     "first_day": min((d[0] for d in days), default=None),
                     "last_day": max((d[1] for d in days), default=None)}
            if spec["per_coin"]:
                entry["coins"] = len(coins)
            if cat.get("notes"):
                entry["notes"] = cat["notes"]
            short = [s for s in cat.get("short_days", []) if s["day"] <= last.isoformat()]
            if short:
                entry["short_days"] = short
            cut = (last + timedelta(1)).isoformat() + "T00:00:00Z"
            gaps = [g for g in cat.get("gaps", []) if g[1] <= cut]
            if gaps:
                entry["gaps"] = gaps
            out[ds] = entry
        return {"datasets": out, "time_cut": FILES_TIME_CUT}

    def coins(self, ds: str | None, now: int) -> dict:
        spec = DATASETS.get(ds or "")
        self._ds(ds, now)
        if not spec["per_coin"]:
            raise LakeError(400, f"{ds} has one file per day, not per coin")
        coins = self._coins_at(ds, last_visible_day(now), now)
        return {"dataset": ds, "coins": [{"coin": c, "first_day": a, "last_day": b} for c, (a, b) in sorted(coins.items())]}

    def _listing(self, ds: str, coin: str, start: date, end: date, now: int) -> list[tuple[str, list]]:
        spec = DATASETS[ds]
        b = self._bundle(ds, coin if spec["per_coin"] else "all")
        if b is None:
            return []
        last = min(last_visible_day(now), end)
        out = []
        if spec["cadence"] == "daily":
            for p in b.periods:
                if RE_DAY.fullmatch(p) and start <= date.fromisoformat(p) <= last:
                    out.append((p, b.files[p]))
            return out
        lv = last_visible_day(now)
        for p in b.periods:                                     # whole months, visible, overlapping [start, end]
            if RE_MONTH.fullmatch(p) and visible_from(p) <= now:
                first, after = date.fromisoformat(p + "-01"), _period_end(p)
                if first <= end and after > start:
                    out.append((p, b.files[p]))
        current = lv.strftime("%Y-%m")
        if _period_end(current) - timedelta(1) != lv:           # the current month is not complete: its days
            for p in b.periods:
                if RE_DAY.fullmatch(p) and p.startswith(current + "-"):
                    d = date.fromisoformat(p)
                    if start <= d <= last:
                        out.append((p, b.files[p]))
        return out

    def files(self, ds: str | None, coin: str | None, start: str | None, end: str | None, now: int,
              base: str) -> dict:
        spec = DATASETS.get(ds or "")
        self._ds(ds, now)
        if spec["per_coin"] and not coin:
            raise LakeError(400, f"{ds} needs coin=<name>; GET /v1/coins?dataset={ds} lists them")
        try:
            a = date.fromisoformat(start) if start else date(1970, 1, 1)
            b = date.fromisoformat(end) if end else date(9999, 12, 31)
        except ValueError:
            raise LakeError(400, "start and end are dates, YYYY-MM-DD (both included)") from None
        if spec["per_coin"] and coin not in self._coins_at(ds, last_visible_day(now), now):
            entries = []
        else:
            entries = self._listing(ds, coin or "", a, b, now)
        where = f"{ds}/{coin}" if spec["per_coin"] else ds
        files = [{"period": p, "url": f"{base}/v1/files/{where}/{p}.csv.gz", "size": e[1], "sha256": e[2],
                  "rows": e[3], "first_time": e[4], "last_time": e[5]} for p, e in entries]
        return {"dataset": ds, **({"coin": coin} if spec["per_coin"] else {}), "files": files}

    def read(self, ds: str, coin: str | None, period: str, now: int) -> tuple[bytes, str] | None:
        """A file's bytes and sha256, or None when it is absent or not visible at now (one answer for both)."""
        spec = DATASETS.get(ds)
        if spec is None or ds not in self.catalog_at(now)["datasets"] or (spec["per_coin"] != (coin is not None)):
            return None
        if not (RE_DAY.fullmatch(period) or RE_MONTH.fullmatch(period)) or visible_from(period) > now:
            return None
        b = self._bundle(ds, coin if coin is not None else "all")
        if b is None or period not in b.files:
            return None
        if RE_DAY.fullmatch(period) and spec["cadence"] == "monthly":
            if period[:7] != last_visible_day(now).strftime("%Y-%m") or visible_from(period[:7]) <= now:
                return None                                     # a daily file of a complete month is not listed
        return b.read(period), b.files[period][2]
