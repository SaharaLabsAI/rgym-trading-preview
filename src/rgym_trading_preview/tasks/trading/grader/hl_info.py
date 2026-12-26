"""Hyperliquid's `/info` API answered from a market world at a given now. Pure: no network, no clock; every answer
is a function of (the artifact, the days the run was given, the request body, now in ms). market_env.py puts it on
the wire.

    world = World(Path("/data/world"))
    info = Info(world)
    status, payload, weight, rule = info.answer(body, now_ms)    # payload: a JSON value (None is JSON null)

The time cut: books, mids and trades by block time <= now; the context of the latest minute <= now; a candle
from its open, the open one built only from trades <= now; funding by settlement time <= now; the universe from the
coins that have a context at now. Formats follow replies of api.hyperliquid.xyz recorded on 2026-10-14: numbers are
strings with at least one decimal (`"62482.0"`), a delisted coin's context has `premium`, `midPx` and `impactPxs`
null, a 429 is `null`, an unknown request is HTTP 422 text. Fields the world adds (`_liq`, `_np`) never leave.

What is not the API's (each answer's rule says which): the context is per minute where the API's moves per block,
except, in a world with a marks stream, `markPx` and `oraclePx` (the latest `SetGlobalAction` update <= now, about
every 3 s) and `midPx` (the latest book's, as `allMids`); the book is the archive's snapshot (20 levels, 0.54-5.4 s
apart, with recorder gaps of minutes), its `time` the snapshot's; `nSigFigs` aggregates those 20 levels;
`predictedFundings` holds Hyperliquid's own leg only; HIP-3 dexes are empty. In a world that serves other accounts'
rows (`has_users`), accounts answer from the archive's fills and events from the accounts' first day (fills of
main-dex perps and spot, TWAP slices, hourly funding, ledger updates; balances and open orders stay empty: no starting
state exists) and `recentTrades` carries `users`; otherwise every user is an empty account and `recentTrades` has no
`users`. Spot is HYPE/USDC (@107) alone (its trades and candles; no book) in a world with a spot_meta.json, and empty
without one. The paper account lives elsewhere. A coin is delisted from its settlement (delistings.json) or from the
first context row that shows it so; the archive writes such a row's `midPx`, `premium` and `impactPxs` as zeros, read
here as the API's nulls (api_ctx), and `allMids` leaves the coin out. A settled coin's candles end with the bar its
settlement falls in, as the API's do; the world's 1m rows go on after it at the last close. Standard library plus
hl_store (zstandard).

The days a run was given (`World(root, days=...)`). A run may hold only a part of the world's day files: rgym fetches,
for each part of the data entry, a range of days computed from the run's window, and tells the environment and the
grader those ranges. `days` maps a part (PARTS) to its first and last day:

    {"core":     {"first": "2026-04-26", "last": "2026-05-04"},    book, mids, trades, ctx, marks, and the three
                                                                   by-time streams
     "candles":  {"first": "2025-12-27", "last": "2026-05-03"},    candles_1m
     "accounts": {"first": "2026-04-20", "last": "2026-05-03"}}    user_fills, trade_users, user_funding, user_ledger:
                                                                   other accounts' rows; left out unless a run asks

With `days` the world is the one those files make, whatever else the folder holds:

- It serves [start, end): `start` is the later of the build's start and 00:00 of the day after the first core day
  (that first day is there to be looked back into), `end` the earlier of the build's end and 00:00 of the day after
  the last core day. `in_span` is false outside, and the service refuses such a now.
- A day file outside its part's range is never opened, though it be on the disk from another run (`pack`). The
  walk-backs through books and trades stop at the first core day (`core_from`), and the 1m candles start at the first
  candles day (`lookback`), so the world answers as one built from those days.
- Other accounts' rows are served when `accounts` is among the parts, from its first day (`users_from`), and not at
  all otherwise, whatever the folder holds.
- The candles' days must start at or before the first day served, and they and the accounts' days must reach the last
  day served or the day before it; other days are refused at the start (`_given`). The day before is allowed because
  the core days reach one day past a window that ends at midnight, for the instant the window ends at: the paper
  exchange and the grade read that instant, and no candle or account row of its day.
- A request that reads such a part is refused past what the part's days hold, as a now outside the span is (`covers`;
  HTTP 503 on the wire): candleSnapshot from the first whole minute of a day without its candles, and recentTrades and
  the user* types from the first instant of a day without its accounts' rows. So no absent day is answered as a day
  on which nothing happened.
- At the start, every day of every range must have its pack for each stream the world needs (`_check_given`): the
  first missing file fails the start with its path. The by-time streams are a speed-up and may be absent for any day.

Without `days` (a whole artifact, a test's world) the world serves the build's whole span and reads whatever the
folder holds; other accounts' rows are served when build.json declares them and user_fills/ exists. The task's grader
replays the paper journal through this same class with the same `days`, so it stops at the same bounds and reads the
same files.

An extended world (a later build of the same data that reaches further in time) holds every file of the world before
it unchanged and adds new files beside them:

    settings/<YYYYMMDD>/meta.json, spot_meta.json, coins.json, delistings.json
                         what the base's single file of the same name says, in force from that day 00:00 UTC
    history/<YYYYMMDD>/candles_1h, candles_4h, candles_1d, funding
                         packs of the frozen API rows that extension added (every row's time >= that day)

World reads them by time: `meta_at(t)`, `spot_meta_at(t)`, `coins_at(t)` and `delistings_at(t)` give the newest dated
file of that kind at or before t, else the base's single file (`World.meta`, `.spot_meta`, `.coins`, `.delistings`,
which stay the base's); a frozen series at t is the base's api/ pack followed by every history pack dated at or before
t. So for every now before the first dated day, each answer is the one the world before gives, byte for byte. A world
without settings/ or history/ reads the base's files alone.

Two things a world may declare in build.json (both opt-in: a world without them answers as described above):

    book_max_age_ms     one age limit for every reader of the books. A snapshot older than this
                        (now - time > the limit) is no book: l2Book answers null (rule market:book-none) for a listed
                        coin too, allMids and the marks world's midPx take the context's mid, and the paper exchange
                        (World.book) fills at the context's impact prices. Without it, l2Book walks back to the
                        first core day for a listed coin, and the others look at this hour and the one before
    candles.prefix      api/candles_<i>_rebuilt packs (i in PREFIX; rebuilt from the lake's klines) hold bars that
                        close at or before the lookback's start, where the world has no 1m candles. candleSnapshot
                        serves them there (the frozen API's own bar first), and
                        aggregates the intervals of PREFIX_BASE from them, so 5m, 15m and 30m reach the API's 5,000
                        bars and 1h and 2h reach back to the lake's first trades. From the lookback on every bar is
                        built from the 1m candles as before; a prefix bar's close never makes the open bar of a coin
                        that has no data from the lookback on (one that ended before it). The packs belong to
                        every run, whatever days it was given. A build without them serves no 5m, 15m or 1h bar
                        from before the lookback beyond the frozen API's own

Three derived streams may sit beside marks/, mids/ and ctx/. They are an index laid out by time, so that "every coin
at one moment" loads one block where the by-coin layout loads an hour of each coin (or, for ctx/, the hour of every
coin):

    marks_t/<YYYYMMDD>  key "HH:MM", a minute m0: per coin {"coin", "time": [...], "oracle": [...], "mark": [...]},
                        oldest first: mark_row(coin, m0, strict=True) when there is one, then every update of the minute
    mids_t/<YYYYMMDD>   key "HH:MM": per coin {"coin", "time": [...], "mid": [...]}: the latest entry before m0 that
                        mids() could give for a now inside the minute, then every entry of the minute
    ctx_t/<YYYYMMDD>    key "HH:MM": the rows of ctx/<day> whose time is that minute, as they are (no carried rows)

`marks_at`, `mids` and `ctx_at` read the minute's block when the day has the table and compute the same answer from
marks/, mids/ and ctx/ when it does not (older worlds, the tests' worlds), so a world with or without the tables
answers the same.
"""
from __future__ import annotations

import bisect
import json
import math
import re
from collections import OrderedDict
from datetime import datetime, timezone
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import hl_store as store

MINUTE, HOUR, DAY = 60_000, 3_600_000, 86_400_000
INTERVALS = {"1m": MINUTE, "3m": 3 * MINUTE, "5m": 5 * MINUTE, "15m": 15 * MINUTE, "30m": 30 * MINUTE, "1h": HOUR,
             "2h": 2 * HOUR, "4h": 4 * HOUR, "8h": 8 * HOUR, "12h": 12 * HOUR, "1d": DAY, "3d": 3 * DAY, "1w": 7 * DAY,
             "1M": 30 * DAY}                    # 1M as 30-day epoch-aligned bars: unverified against the API
CANDLE_CAP = 5000                               # bars the API keeps per interval, counted back from now
FROZEN = {"1h": "candles_1h", "4h": "candles_4h", "1d": "candles_1d"}   # closed bars served as the API froze them
FROZEN_BASE = {"2h": "1h", "8h": "4h", "12h": "4h", "3d": "1d", "1w": "1d", "1M": "1d"}  # before the 1m coverage
PREFIX = ("1h", "15m", "5m")                    # build.json candles.prefix: api/candles_<i>_rebuilt (the module docstring)
PREFIX_BASE = {"30m": "15m", "2h": "1h"}        # aggregated from a prefix series before the 1m coverage
FUNDING_PAGE = 500
RECENT_TRADES = 10
USER_FILLS = 2000                               # userFills, userFillsByTime, userTwapSliceFills: rows per reply
USER_FUNDING = 500                              # userFunding: rows per reply (page by moving startTime)
USER_LEDGER = 2000
BOOK_LOOKBACK_HOURS = 2                         # the engine's: a book older than this (no snapshot in the hour or the one
                                                # before) is none; l2Book looks back to the first core day for a listed coin
MARK_LOOKBACK_HOURS = 2                         # each coin-hour of marks/ opens with the state carried in, so its own hour
                                                # answers; the hour before covers a coin-hour the build skipped
CTX_KEYS = ("funding", "openInterest", "prevDayPx", "dayNtlVlm", "premium", "oraclePx", "markPx", "midPx", "impactPxs",
            "dayBaseVlm")
MALFORMED = "Failed to deserialize the JSON body into the target type"
RE_TIME = re.compile(rb'"time":(\d+)')
RE_T = re.compile(rb'"t":(\d+)')                # a candle's open time
RE_HEX40 = re.compile(r"^0x[0-9a-fA-F]{40}$")
OPEN_PACKS = 256                                # packs holding an open file: a span of months has thousands of packs
SERIES_CACHE = 128                              # frozen API series kept, per (series, coin): each is one coin's whole
                                                # history of one kind (its 1h, 4h or 1d candles, or its funding)
SETTINGS = {"meta": "meta.json", "spot_meta": "spot_meta.json", "coins": "coins.json", "delistings": "delistings.json"}
HISTORY = ("candles_1h", "candles_4h", "candles_1d", "funding")     # history/<YYYYMMDD>/<name>: an extension's API rows
RE_DAY = re.compile(r"^\d{8}$")
# the by-time tables (the module docstring): stream -> the fields of a coin's row after "coin", each a list (None: the
# base stream's rows as they are)
BY_TIME = {"marks_t": ("time", "oracle", "mark"), "mids_t": ("time", "mid"), "ctx_t": None}
BY_TIME_CACHE = 8                               # decoded minute blocks kept per by-time stream
# The parts a data entry's day files form (the module docstring: the days a run was given) and the streams of each; a
# stream's day file is <stream>/<YYYYMMDD>. Every other file of the artifact (build.json, the settings, api/ and
# history/) belongs to every run.
PARTS = {"core": ("book", "mids", "trades", "ctx", "marks", "marks_t", "mids_t", "ctx_t"),
         "candles": ("candles_1m",),
         "accounts": ("user_fills", "trade_users", "user_funding", "user_ledger")}
PART_OF = {stream: part for part, streams in PARTS.items() for stream in streams}
# The request types that read a part besides the core one: each is refused past what the part's given days hold
# (World.covers). recentTrades reads the accounts' rows for its `users`, in a world that serves them.
READS = {"candleSnapshot": "candles", "recentTrades": "accounts", "userFills": "accounts", "userFillsByTime": "accounts",
         "userTwapSliceFills": "accounts", "userFunding": "accounts", "userNonFundingLedgerUpdates": "accounts"}
CTX_CACHE = 6                                  # hours of contexts kept (ctx_hour), apart from the blocks: a request for
                                                # every coin never pushes the hour's contexts out

# The API's weights (docs: rate limits): 2 for these, 60 for userRole, 20 otherwise; + 1 per 20 items returned for the
# list-of-history types, + 1 per 60 for candleSnapshot.
LIGHT = {"l2Book", "allMids", "clearinghouseState", "orderStatus", "spotClearinghouseState", "exchangeStatus"}
PER_20 = {"recentTrades", "historicalOrders", "userFills", "userFillsByTime", "fundingHistory", "userFunding",
          "nonUserFundingUpdates", "twapHistory", "userTwapSliceFills", "userTwapSliceFillsByTime", "delegatorHistory",
          "delegatorRewards", "validatorStats"}


class BadRequest(Exception):
    """A body the API would not deserialise: HTTP 422 text."""


def num(s: Any) -> str | None:
    """A number as the API writes it: plain decimal notation with at least one fractional digit."""
    if s is None:
        return None
    s = str(s)
    if "e" in s or "E" in s:
        try:
            s = format(Decimal(s), "f")
        except InvalidOperation:
            return s
    return s if "." in s else s + ".0"


def dec_str(x: Decimal) -> str:
    """A computed decimal (a sum) as the API writes one: no trailing zeros, at least one fractional digit."""
    return num(format(x.normalize(), "f") if x else "0")


def floor_to(t: int, step: int) -> int:
    return t - t % step


def day_of(t: int) -> str:
    return datetime.fromtimestamp(t / 1000, tz=timezone.utc).strftime("%Y%m%d")


def minute_key(t: int) -> str:
    """The by-time tables' key of the minute holding t: "HH:MM"."""
    return f"{(t % DAY) // HOUR:02d}:{(t % HOUR) // MINUTE:02d}"


def iso(t: int) -> str:
    return datetime.fromtimestamp(t / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ymd_ms(s: str) -> int:
    """'20261027' -> that day's 00:00 UTC in ms."""
    return int(datetime.strptime(s, "%Y%m%d").replace(tzinfo=timezone.utc).timestamp() * 1000)


def iso_ms(s: str) -> int:
    """'2026-10-27T00:00:00Z' -> ms."""
    return int(datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp() * 1000)


def dated_files(root: Path) -> dict[str, list[tuple[int, Path]]]:
    """kind -> [(day ms, path)] of an extended world's settings/<YYYYMMDD>/ files, oldest first (empty lists for a
    world without settings/)."""
    out: dict[str, list[tuple[int, Path]]] = {k: [] for k in SETTINGS}
    sd = root / "settings"
    for d in sorted(p for p in sd.iterdir() if p.is_dir() and RE_DAY.fullmatch(p.name)) if sd.is_dir() else []:
        for kind, name in SETTINGS.items():
            if (d / name).is_file():
                out[kind].append((ymd_ms(d.name), d / name))
    return out


def history_dirs(root: Path) -> list[tuple[int, str]]:
    """[(day ms, "history/<YYYYMMDD>")] of an extended world's history packs, oldest first."""
    hd = root / "history"
    return [(ymd_ms(p.name), f"history/{p.name}") for p in sorted(hd.iterdir())
            if p.is_dir() and RE_DAY.fullmatch(p.name)] if hd.is_dir() else []


def public(row: dict) -> dict:
    """A world row without the world's own fields (`_liq`, `_np`)."""
    return {k: v for k, v in row.items() if not k.startswith("_")}


class _LRU(OrderedDict):
    def __init__(self, n: int):
        super().__init__()
        self.n = n

    def put(self, k, v):
        self[k] = v
        self.move_to_end(k)
        while len(self) > self.n:
            self.popitem(last=False)
        return v


class _Times:
    """The times of a block's lines, each read from its line when first indexed: a bisect reads about log2(n) of
    them, not all n."""
    __slots__ = ("lines", "rx", "memo")

    def __init__(self, lines: list[bytes], rx: re.Pattern):
        self.lines, self.rx = lines, rx
        self.memo: list[int | None] = [None] * len(lines)

    def __len__(self) -> int:
        return len(self.lines)

    def __getitem__(self, i: int) -> int:
        v = self.memo[i]
        if v is None:
            v = self.memo[i] = int(self.rx.search(self.lines[i]).group(1))
        return v


class World:
    """The artifact, read by time. Packs open lazily; decoded chunks are cached (books, trades, marks, 1m candles and
    the frozen API series as raw lines with their times, so a lookup parses only its rows). The frozen series, the
    hours of contexts and each by-time table have a cache of their own: both services read the same few series every
    hour, and the hour chunks would push them out.

    `days`: the days the run was given, per part (the module docstring); None: the whole artifact.
    `by_time_root`: where the by-time tables are read (default: the world's root; None: never, as for a world
    without them; a program that writes the tables points it at its output folder)."""

    def __init__(self, root: str | Path, cache: int = 64, days: dict | None = None):
        self.root = Path(root)
        self.build = json.loads((self.root / "build.json").read_text())
        self.meta = json.loads((self.root / "meta.json").read_bytes())
        self.coins: dict[str, dict] = json.loads((self.root / "coins.json").read_text())
        span = self.build["span"]
        p = lambda x: int(datetime.strptime(x, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp() * 1000)  # noqa: E731
        # [start, end): the nows served. lookback: where the 1m candles start. core_from: where the walk-backs through
        # books and trades stop. The build's own, until the days a run was given narrow them (_given)
        self.start, self.end, self.lookback = p(span["start"]), p(span["end"]), p(span["lookback_start"])
        self.core_from = self.lookback
        self.days: dict[str, tuple[str, str]] | None = None        # part -> (first, last) as YYYYMMDD
        self._part_end: dict[str, int] = {}                        # candles, accounts -> 00:00 after the part's last day
        self._packs: dict[str, store.Pack | None] = {}
        self._open: OrderedDict[str, store.Pack] = OrderedDict()   # the packs that may hold a file, least recent first
        self._chunks = _LRU(cache)
        self._series = _LRU(SERIES_CACHE)
        self._ctx = _LRU(CTX_CACHE)
        self._marks_t = _LRU(BY_TIME_CACHE)
        self._mids_t = _LRU(BY_TIME_CACHE)
        self._ctx_t = _LRU(BY_TIME_CACHE)
        self._mark_coins_of = _LRU(8)
        self.by_time_root: Path | None = self.root
        self.has_marks = (self.root / "marks").is_dir()            # the world has the mark and oracle of each update
        dl = self.root / "delistings.json"
        self.delistings: dict[str, dict] = json.loads(dl.read_text()) if dl.is_file() else {}
        acc = self.build.get("accounts")                            # the build holds other accounts' rows
        self.has_users = acc is not None and (self.root / "user_fills").is_dir()
        self.users_from: int | None = p(acc["from"]) if self.has_users else None
        sm = self.root / "spot_meta.json"
        self.spot_meta: dict | None = json.loads(sm.read_text()) if sm.is_file() else None
        # an extended world: dated settings (each kind its own times) and each extension's history packs
        self._dated: dict[str, tuple[list[int], list]] = {
            k: ([t for t, _ in fs], [json.loads(p.read_bytes()) for _, p in fs]) for k, fs in dated_files(self.root).items()}
        self.history: list[tuple[int, str]] = history_dirs(self.root)
        # the module docstring: one age limit for the books (None: today's lookups), the rebuilt candles before the
        # lookback (interval -> the api/ series name; empty: none)
        age = self.build.get("book_max_age_ms")
        self.book_max_age: int | None = int(age) if age is not None else None
        pre = (self.build.get("candles") or {}).get("prefix") or {}
        self.prefix: dict[str, str] = {}
        for i in pre.get("intervals") or {}:
            if i not in PREFIX or not (self.root / f"api/candles_{i}_rebuilt{store.INDEX_SUFFIX}").is_file():
                raise ValueError(f"{self.root}: build.json candles.prefix names {i!r}, which has no api/candles_"
                                 f"{i}_rebuilt pack (intervals {PREFIX})")
            self.prefix[i] = f"candles_{i}_rebuilt"
        if days is not None:
            self._given(days)

    # ---- the days a run was given (the module docstring)

    def _given(self, days: dict) -> None:
        """Narrow the world to the days the run was given: the span served, where the look-backs stop, whether other
        accounts' rows are served and from when; then check that the files of those days are there."""
        if not isinstance(days, dict) or not {"core", "candles"} <= set(days) or not set(days) <= set(PARTS):
            raise ValueError(f"{self.root}: days must give the parts core and candles (and may give accounts), "
                             f"not {days!r}")
        got: dict[str, tuple[str, str]] = {}
        for part, d in days.items():
            try:
                a, b = (datetime.strptime(d[k], "%Y-%m-%d").strftime("%Y%m%d") for k in ("first", "last"))
            except (KeyError, TypeError, ValueError):
                raise ValueError(f"{self.root}: days of {part} must be {{'first': 'YYYY-MM-DD', 'last': "
                                 f"'YYYY-MM-DD'}}, not {d!r}") from None
            if b < a:
                raise ValueError(f"{self.root}: days of {part} end ({d['last']}) before they start ({d['first']})")
            got[part] = (a, b)
        acc = self.build.get("accounts")
        if "accounts" in got and acc is None:
            raise ValueError(f"{self.root}: the run was given days of accounts, and this build holds no "
                             f"accounts' rows")
        built = (self.start, self.end, self.lookback)
        start, end = max(self.start, ymd_ms(got["core"][0]) + DAY), min(self.end, ymd_ms(got["core"][1]) + DAY)
        if start >= end:
            raise ValueError(f"{self.root}: the core days {days['core']} leave nothing of the build's span "
                             f"{self.build['span']}")
        # the candles and the accounts' rows must hold what the span served reads of them: the candles from the
        # first day served (the build's own 1m candles start at or before it), and both through the last day served
        # or the day before it (the module docstring says why the day before is enough for a run's window)
        last = floor_to(end - 1, DAY)
        for part in ("candles", "accounts"):
            if part not in got:
                continue
            a, b = ymd_ms(got[part][0]), ymd_ms(got[part][1])
            if (part == "candles" and a > start) or b < last - DAY:
                raise ValueError(f"{self.root}: the {part} days {days[part]} do not hold the span the core days "
                                 f"{days['core']} serve, {iso(start)} to {iso(end)}")
            self._part_end[part] = b + DAY
        self.start, self.end = start, end
        self.core_from = max(self.lookback, ymd_ms(got["core"][0]))
        self.lookback = max(self.lookback, ymd_ms(got["candles"][0]))
        self.has_users = "accounts" in got
        self.users_from = max(iso_ms(acc["from"]), ymd_ms(got["accounts"][0])) if self.has_users else None
        self.days = got
        self._check_given(*built)

    def covers(self, part: str, now: int) -> bool:
        """Whether the days the run was given hold every row of `part` that a request at now reads (the module
        docstring). The candles: every whole minute before now's lies in a given day (the open minute is built from
        trades). The accounts' rows: now lies in a given day. True without days, and for a part the run has none of
        (a world without other accounts' rows answers their types with empty lists)."""
        end = self._part_end.get(part)
        if end is None:
            return True
        return floor_to(now, MINUTE) <= end if part == "candles" else now < end

    def _check_given(self, start: int, end: int, lookback: int) -> None:
        """Every day of the given ranges has its pack for each stream the world needs, from the first day the build
        (span [start, end), 1m candles and trades from lookback) has that stream; the first missing file raises
        FileNotFoundError with its path. Needed: contexts, books and trades; the mids and the marks when the world
        has them; the 1m candles; the four accounts' streams when the run was given them (funding and ledger rows
        from build.json accounts.misc_from where it names a later day). The by-time streams are never needed."""
        first = {"ctx": start, "book": start, "trades": lookback, "candles_1m": lookback}
        if (self.root / "mids").is_dir():
            first["mids"] = start
        if self.has_marks or "marks" in self.build:
            first["marks"] = start - DAY
        if self.has_users:
            acc = self.build["accounts"]
            first["user_fills"] = first["trade_users"] = iso_ms(acc["from"])
            first["user_funding"] = first["user_ledger"] = iso_ms(acc.get("misc_from") or acc["from"])
        for stream, t0 in first.items():
            part = PART_OF[stream]
            a, b = self.days[part]
            d, stop = max(ymd_ms(a), floor_to(t0, DAY)), min(ymd_ms(b), floor_to(end - 1, DAY))
            while d <= stop:
                for path in store.pack_paths(self.root / stream / day_of(d)):
                    if not path.is_file():
                        raise FileNotFoundError(f"{path}: the run was given the {part} days {a} to {b}, and this "
                                                f"file of {stream} is absent")
                d += DAY

    @property
    def served(self) -> dict[str, str]:
        """The span of nows this world serves, as text: the build's, or what the days a run was given leave of it."""
        return {"start": iso(self.start), "end": iso(self.end)}

    def history_from(self) -> dict[str, int]:
        """ms of the oldest row this world can serve, per candle interval and for `funding`: the start of its 1m
        candles, or the first row of a frozen API series or a rebuilt prefix the interval is served or aggregated from
        where one starts earlier, by the packs' indexes."""
        def first(name: str | None) -> int:
            pk = self.pack(f"api/{name}") if name is not None else None
            starts = [pk.span(key)[0] for key in pk.index] if pk is not None else []
            return min((a for a in starts if a is not None), default=self.lookback)

        out = {}
        for i in INTERVALS:
            names = (FROZEN.get(i) or FROZEN.get(FROZEN_BASE.get(i)),
                     self.prefix.get(i) or self.prefix.get(PREFIX_BASE.get(i)))
            out[i] = min(self.lookback, *map(first, names))
        out["funding"] = min(self.lookback, first("funding"))
        return out

    # ---- settings as of a time

    def _as_of(self, kind: str, base: Any, t: int | None) -> Any:
        ts, vs = self._dated[kind]
        if t is None or not ts:
            return base
        i = bisect.bisect_right(ts, t) - 1
        return vs[i] if i >= 0 else base

    def meta_at(self, t: int | None) -> dict:
        """The `meta` reply in force at t: the newest settings/<day>/meta.json dated <= t, else meta.json."""
        return self._as_of("meta", self.meta, t)

    def spot_meta_at(self, t: int | None) -> dict | None:
        return self._as_of("spot_meta", self.spot_meta, t)

    def coins_at(self, t: int | None) -> dict[str, dict]:
        return self._as_of("coins", self.coins, t)

    def delistings_at(self, t: int | None) -> dict[str, dict]:
        return self._as_of("delistings", self.delistings, t)

    @property
    def has_delistings(self) -> bool:
        """Whether the world settles any delisted coin at some moment: the single file's or a dated file's entries."""
        return bool(self.delistings) or any(self._dated["delistings"][1])

    # ---- packs

    def pack(self, stem: str) -> store.Pack | None:
        """The pack of a stem, or None when the world has none. A day file outside the days the run was given is
        none, whatever the folder holds: every read of a day file comes through here."""
        if stem not in self._packs:
            head, _, day = stem.partition("/")
            base = self.by_time_root if head in BY_TIME else self.root
            idx = base / (stem + store.INDEX_SUFFIX) if base is not None else None
            if self.days is not None and head in PART_OF:
                lim = self.days.get(PART_OF[head])
                if lim is None or not lim[0] <= day <= lim[1]:
                    idx = None
            self._packs[stem] = store.Pack(base / stem, cache=0) if idx is not None and idx.is_file() else None
        pk = self._packs[stem]
        if pk is not None:                          # the least recent pack's file closes; it reopens when next read
            self._open[stem] = pk
            self._open.move_to_end(stem)
            if len(self._open) > OPEN_PACKS:
                self._open.popitem(last=False)[1].close()
        return pk

    def _timed(self, stem: str, key: str, rx: re.Pattern = RE_TIME) -> tuple[_Times, list[bytes]] | None:
        """(times, raw lines) of one key, cached; rx finds a line's time, read when a lookup first needs it."""
        ck = (stem, key)
        hit = self._chunks.get(ck)
        if hit is not None:
            self._chunks.move_to_end(ck)
            return hit
        pk = self.pack(stem)
        if pk is None or not pk.has(key):
            return None
        lines = pk.lines(key)
        return self._chunks.put(ck, (_Times(lines, rx), lines))

    def _rows(self, stem: str, key: str) -> list | None:
        ck = (stem, key, "rows")
        hit = self._chunks.get(ck)
        if hit is not None:
            self._chunks.move_to_end(ck)
            return hit
        pk = self.pack(stem)
        if pk is None or not pk.has(key):
            return None
        return self._chunks.put(ck, pk.rows(key))

    # ---- time-cut reads

    def in_span(self, now: int) -> bool:
        return self.start <= now < self.end

    def ctx_hour(self, h: int) -> dict[int, dict[str, dict]]:
        """minute -> coin -> context row, for the hour starting at h (one cache entry per hour)."""
        hit = self._ctx.get(h)
        if hit is not None:
            self._ctx.move_to_end(h)
            return hit
        pk = self.pack(f"ctx/{day_of(h)}")
        key = f"{(h % DAY) // HOUR:02d}"
        out: dict[int, dict[str, dict]] = {}
        for r in (pk.rows(key) if pk is not None and pk.has(key) else []):
            out.setdefault(r["time"], {})[r["coin"]] = api_ctx(r)
        return self._ctx.put(h, out)

    def ctx_at(self, now: int) -> dict[str, dict]:
        """coin -> the context row of the latest minute <= now (read only): from the hour's contexts when they are
        decoded already (the catch-up's), else from the minute's block of ctx_t, else from the hour of ctx/."""
        h, m = floor_to(now, HOUR), floor_to(now, MINUTE)
        hour = self._ctx.get(h)
        if hour is None:
            got = self._ctx_minute(m)
            if got is not None:
                return got
            hour = self.ctx_hour(h)
        return hour.get(m, {})

    def _ctx_minute(self, m: int) -> dict[str, dict] | None:
        """coin -> api_ctx(row) of the minute m from its block of ctx_t, cached; None when the day has no such table
        or the table no such minute (ctx_at then asks the hour)."""
        day, key = day_of(m), minute_key(m)
        hit = self._ctx_t.get((day, key))
        if hit is not None:
            self._ctx_t.move_to_end((day, key))
            return hit
        pk = self.pack(f"ctx_t/{day}")
        if pk is None or not pk.has(key):
            return None
        out: dict[str, dict] = {}
        for line in pk.lines(key):
            r = store.loads(line)
            out[r["coin"]] = api_ctx(r)
        return self._ctx_t.put((day, key), out)

    def _by_time(self, stream: str, t: int) -> dict[str, tuple[list, ...]] | None:
        """coin -> its row's lists (BY_TIME's fields) in the by-time block of the minute holding t, cached; empty for a
        minute without rows; None when the day has no such table."""
        cache = self._marks_t if stream == "marks_t" else self._mids_t
        day, key = day_of(t), minute_key(t)
        hit = cache.get((day, key))
        if hit is not None:
            cache.move_to_end((day, key))
            return hit
        pk = self.pack(f"{stream}/{day}")
        if pk is None:
            return None
        fields = BY_TIME[stream]
        out = {}
        for line in pk.lines(key) if pk.has(key) else []:
            r = store.loads(line)
            out[r["coin"]] = tuple(r[f] for f in fields)
        return cache.put((day, key), out)

    def _mark_coins(self, t: int) -> list[str]:
        """The coins with a block of marks in the hours mark_row(_, t) reads (no other coin has a mark row at t)."""
        h0 = floor_to(t, HOUR)
        hit = self._mark_coins_of.get(h0)
        if hit is not None:
            return hit
        coins: set[str] = set()
        for back in range(MARK_LOOKBACK_HOURS):
            h = h0 - back * HOUR
            pk = self.pack(f"marks/{day_of(h)}")
            end = f"/{(h % DAY) // HOUR:02d}"
            if pk is not None:
                coins.update(k[:-len(end)] for k in pk.index if k.endswith(end))
        return self._mark_coins_of.put(h0, sorted(coins))

    def marks_at(self, t: int) -> dict[str, dict]:
        """coin -> mark_row(coin, t) for every coin that has one (fresh dicts): from the minute's block of marks_t, else
        from the by-coin blocks."""
        blk = self._by_time("marks_t", t)
        out: dict[str, dict] = {}
        if blk is None:
            for c in self._mark_coins(t):
                r = self.mark_row(c, t)
                if r is not None:
                    out[c] = r
            return out
        for c, (ts, oracle, mark) in blk.items():
            i = bisect.bisect_right(ts, t) - 1
            if i >= 0:
                out[c] = {"time": ts[i], "oracle": oracle[i], "mark": mark[i]}
        return out

    def mark_row(self, coin: str, t: int, strict: bool = False) -> dict | None:
        """The coin's latest mark update {time, oracle, mark} with time <= t (< t when strict), or None. From the
        minute's block of marks_t when it is decoded already (a lookup never loads one), else from the coin's hours."""
        blk = self._marks_t.get((day_of(t), minute_key(t))) if self._marks_t else None
        if blk is not None:
            e = blk.get(coin)
            if e is None:
                return None
            ts = e[0]
            i = (bisect.bisect_left(ts, t) if strict else bisect.bisect_right(ts, t)) - 1
            return {"time": ts[i], "oracle": e[1][i], "mark": e[2][i]} if i >= 0 else None
        h0 = floor_to(t, HOUR)
        for back in range(MARK_LOOKBACK_HOURS):
            h = h0 - back * HOUR
            got = self._timed(f"marks/{day_of(h)}", f"{coin}/{(h % DAY) // HOUR:02d}")
            if got is None:
                continue
            times, lines = got
            i = (bisect.bisect_left(times, t) if strict else bisect.bisect_right(times, t)) - 1
            if i >= 0:
                return store.loads(lines[i])
        return None

    def mark_changes(self, coin: str, a: int, b: int) -> list[dict]:
        """The coin's mark updates with a <= time <= b (a and b in one hour), oldest first."""
        got = self._timed(f"marks/{day_of(a)}", f"{coin}/{(a % DAY) // HOUR:02d}")
        if got is None:
            return []
        times, lines = got
        return [store.loads(x) for x in lines[bisect.bisect_left(times, a):bisect.bisect_right(times, b)]]

    def user_rows(self, stream: str, user: str, a: int, b: int, newest: bool = False, limit: int | None = None,
                  keep=None) -> list[dict]:
        """An account's rows of user_fills, user_funding or user_ledger with a <= time <= b, oldest first (newest
        first with `newest`), at most `limit` of those `keep` accepts, without the world's `_u`."""
        if self.users_from is None:
            return []
        a = max(a, self.users_from)
        if b < a:
            return []
        key, needle = user[2:5], b'"_u":"' + user.encode() + b'"'
        days = range(floor_to(a, DAY), floor_to(b, DAY) + 1, DAY)
        out: list[dict] = []
        for d in (reversed(days) if newest else days):
            got = self._timed(f"{stream}/{day_of(d)}", key)
            if got is None:
                continue
            times, lines = got
            lo, hi = bisect.bisect_left(times, a), bisect.bisect_right(times, b)
            for i in (range(hi - 1, lo - 1, -1) if newest else range(lo, hi)):
                if needle not in lines[i]:
                    continue
                r = store.loads(lines[i])
                if keep is not None and not keep(r):
                    continue
                out.append(public(r))
                if limit is not None and len(out) >= limit:
                    return out
        return out

    def trade_users(self, coin: str, rows: list[dict]) -> dict[int, list]:
        """tid -> [buyer, seller] for these trades of `coin`."""
        out: dict[int, list] = {}
        for h in sorted({floor_to(r["time"], HOUR) for r in rows}):
            for r in self._rows(f"trade_users/{day_of(h)}", f"{coin}/{(h % DAY) // HOUR:02d}") or []:
                out[r["tid"]] = r["users"]
        return out

    def settled(self, coin: str, t: int) -> bool:
        """Whether `coin` was delisted and settled at or before t (by the delistings known at t)."""
        d = self.delistings_at(t).get(coin)
        return d is not None and d["settled_at"] <= t

    def funding(self, coin: str, a: int, b: int) -> list[dict]:
        """The frozen funding settlements of `coin` with a <= time <= b."""
        return self.frozen_rows("funding", coin, a, b)

    def book(self, coin: str, now: int, hours: int | None = BOOK_LOOKBACK_HOURS) -> dict | None:
        """The latest l2Book snapshot of `coin` with time <= now, looking back at most `hours` hours (None: to the
        first core day, `core_from`). In a world that declares book_max_age_ms, every caller gets that one rule instead,
        whatever `hours` says: the latest snapshot no older than the limit, else None (the module docstring)."""
        h0 = floor_to(now, HOUR)
        oldest = now - self.book_max_age if self.book_max_age is not None else None
        if oldest is not None:
            h, stop = h0, floor_to(oldest, HOUR)
        else:
            h, stop = h0, floor_to(self.core_from, HOUR) if hours is None else h0 - (hours - 1) * HOUR
        while h >= stop:
            got = self._timed(f"book/{day_of(h)}", f"{coin}/{(h % DAY) // HOUR:02d}")
            h -= HOUR
            if got is None:
                continue
            times, lines = got
            i = bisect.bisect_right(times, now) - 1
            if i >= 0:
                if oldest is not None and times[i] < oldest:    # older hours hold older snapshots still
                    return None
                return store.loads(lines[i])
        return None

    def mids(self, now: int) -> dict[str, str]:
        """coin -> the mid of its latest snapshot <= now (this hour or the one before; in a world that declares
        book_max_age_ms, no older than that, the rule of `book`): from the minute's block of mids_t, else from the
        hours of mids/."""
        oldest = now - self.book_max_age if self.book_max_age is not None else None
        blk = self._by_time("mids_t", now)
        if blk is None:
            return {c: m for c, (_, m) in self.mid_entries(now, oldest).items()}
        out: dict[str, str] = {}
        for c, (ts, mid) in blk.items():
            i = bisect.bisect_right(ts, now) - 1
            if i >= 0 and (oldest is None or ts[i] >= oldest):
                out[c] = mid[i]
        return out

    def mid_entries(self, now: int, oldest: int | None, strict: bool = False) -> dict[str, tuple[int, str]]:
        """coin -> (time, mid) of its latest snapshot <= now (< now when strict) and >= oldest, from mids/: the hour of
        now and the one before (oldest None), or back to oldest's hour."""
        out: dict[str, tuple[int, str]] = {}
        h0 = floor_to(now, HOUR)
        hours = BOOK_LOOKBACK_HOURS if oldest is None else (h0 - floor_to(oldest, HOUR)) // HOUR + 1
        find = bisect.bisect_left if strict else bisect.bisect_right
        for back in range(hours):
            h = h0 - back * HOUR
            for r in self._rows(f"mids/{day_of(h)}", f"{(h % DAY) // HOUR:02d}") or []:
                if r["coin"] in out:
                    continue
                i = find(r["time"], now) - 1
                if i >= 0 and (oldest is None or r["time"][i] >= oldest):
                    out[r["coin"]] = (r["time"][i], r["mid"][i])
        return out

    def mids_between(self, a: int, b: int) -> dict[str, tuple[list[int], list[str]]]:
        """coin -> (times, mids) of its snapshots with a <= time <= b (a and b in one hour), for the coins with any."""
        out = {}
        for r in self._rows(f"mids/{day_of(a)}", f"{(a % DAY) // HOUR:02d}") or []:
            lo, hi = bisect.bisect_left(r["time"], a), bisect.bisect_right(r["time"], b)
            if hi > lo:
                out[r["coin"]] = (r["time"][lo:hi], r["mid"][lo:hi])
        return out

    def trades(self, coin: str, now: int, n: int) -> list[dict]:
        """The last n trades of `coin` with time <= now, oldest first (looking back up to a day)."""
        out: list[dict] = []
        h = floor_to(now, HOUR)
        while len(out) < n and h >= max(self.core_from, now - DAY):
            got = self._timed(f"trades/{day_of(h)}", f"{coin}/{(h % DAY) // HOUR:02d}")
            if got is not None:
                times, lines = got
                j = bisect.bisect_right(times, now)
                take = lines[max(0, j - (n - len(out))):j]
                out = [store.loads(x) for x in take] + out
            h -= HOUR
        return out

    def trades_between(self, coin: str, a: int, now: int) -> list[dict]:
        """The trades of `coin` with a <= time <= now (a and now in one hour)."""
        got = self._timed(f"trades/{day_of(a)}", f"{coin}/{(a % DAY) // HOUR:02d}")
        if got is None:
            return []
        times, lines = got
        return [store.loads(x) for x in lines[bisect.bisect_left(times, a):bisect.bisect_right(times, now)]]

    def minutes(self, coin: str, a: int, b: int) -> list[dict]:
        """The stored 1m candles of `coin` with a <= t < b (complete minutes: the caller keeps b <= now's minute)."""
        out: list[dict] = []
        d = floor_to(max(a, self.lookback), DAY)
        while d < b and d < self.end:
            got = self._timed(f"candles_1m/{day_of(d)}", coin, RE_T)
            if got is not None:
                times, lines = got
                out += [store.loads(x) for x in lines[bisect.bisect_left(times, a):bisect.bisect_left(times, b)]]
            d += DAY
        return out

    def frozen_timed(self, name: str, coin: str, now: int | None = None) -> tuple[list[int], list[bytes]]:
        """(times, raw lines) of a frozen API series of `coin` as it stands at now (api/<name>, then each history
        pack dated <= now; None: every pack; funding by `time`, candles by `t`), both empty when it has none."""
        stems = [f"api/{name}"] + [f"{h}/{name}" for t, h in self.history if now is None or t <= now]
        ck = (name, coin, len(stems))
        hit = self._series.get(ck)
        if hit is not None:
            self._series.move_to_end(ck)
            return hit
        lines: list[bytes] = []
        for stem in stems:
            pk = self.pack(stem)
            if pk is not None and pk.has(coin):
                lines += pk.lines(coin)
        rx = RE_TIME if name == "funding" else RE_T
        times = [int(rx.search(line).group(1)) for line in lines]
        if any(b < a for a, b in zip(times, times[1:])):     # never in a build's output (each pack starts after the last)
            pairs = sorted(zip(times, lines), key=lambda x: x[0])
            times, lines = [t for t, _ in pairs], [x for _, x in pairs]
        return self._series.put(ck, (times, lines))

    def frozen_rows(self, name: str, coin: str, a: int, b: int, now: int | None = None) -> list[dict]:
        """The rows of a frozen API series of `coin` with a <= time <= b, as the series stands at min(b, now)."""
        times, lines = self.frozen_timed(name, coin, b if now is None else min(b, now))
        return [store.loads(x) for x in lines[bisect.bisect_left(times, a):bisect.bisect_right(times, b)]]

    def frozen_first(self, name: str, coin: str, now: int | None = None) -> int | None:
        """The time of a frozen API series' first row as it stands at now (None: no series)."""
        times = self.frozen_timed(name, coin, now)[0]
        return times[0] if times else None


def aggregate(rows: list[dict], t: int, iv: int, coin: str, interval: str, prev_close: str | None) -> dict | None:
    """One bar from 1m rows (and a partial minute): o/h/l/c over the minutes whose trades set prices (`_np`), v and n
    over all; a bar with no price-setting trade stands at the previous close."""
    if not rows:
        return None
    priced = [r for r in rows if r.get("_np", r["n"]) > 0]
    stand = prev_close if prev_close is not None else rows[0]["o"]
    if priced:
        o, c = priced[0]["o"], priced[-1]["c"]
        h = max((r["h"] for r in priced), key=Decimal)
        lo = min((r["l"] for r in priced), key=Decimal)
    else:
        o = c = h = lo = stand
    v = sum((Decimal(r["v"]) for r in rows), Decimal(0))
    return {"t": t, "T": t + iv - 1, "s": coin, "i": interval, "o": o, "c": c, "h": h, "l": lo, "v": dec_str(v),
            "n": sum(r["n"] for r in rows)}


def partial_minute(world: World, coin: str, now: int, prev_close: str | None) -> dict | None:
    """The minute containing now, from the trades <= now (liquidations count in v and n only)."""
    m = floor_to(now, MINUTE)
    trades = world.trades_between(coin, m, now)
    if not trades and prev_close is None:
        return None
    priced = [x for x in trades if not x.get("_liq")]
    row = {"t": m, "o": prev_close, "h": prev_close, "l": prev_close, "c": prev_close, "n": len(trades), "_np": len(priced),
           "v": dec_str(sum((Decimal(x["sz"]) for x in trades), Decimal(0)))}
    if priced:
        row.update(o=priced[0]["px"], c=priced[-1]["px"], h=max((x["px"] for x in priced), key=Decimal),
                   l=min((x["px"] for x in priced), key=Decimal))
    return row


class Info:
    """The /info request types on a World. `answer` returns (HTTP status, payload, weight, rule): 200, or 503 with a
    null payload and the rule `market:outside-world` for a type that reads a part of the day files past what the days
    the run was given hold of it (READS, World.covers)."""

    def __init__(self, world: World):
        self.w = world

    # ---- the universe at now

    def universe(self, now: int) -> tuple[list[dict], dict[str, dict]]:
        """(the meta universe as it stood at now, the contexts at now). A coin is listed at now when it has a context
        then; it is delisted at now when it was settled (delistings.json) or that context has no mid, no impact prices
        and no open interest."""
        ctx = self.w.ctx_at(now)
        uni = []
        for u in self.w.meta_at(now).get("universe", []):
            r = ctx.get(u["name"])
            if r is None:
                continue
            e = {k: v for k, v in u.items() if k != "isDelisted"}
            if delisted(r) or self.w.settled(u["name"], now):
                e["isDelisted"] = True
            uni.append(e)
        return uni, ctx

    def meta(self, now: int) -> dict:
        uni, _ = self.universe(now)
        out = {"universe": uni}
        for k, v in self.w.meta_at(now).items():
            if k != "universe":
                out[k] = v
        return out

    @staticmethod
    def ctx(r: dict) -> dict:
        out = {}
        for k in CTX_KEYS:
            v = r.get(k)
            if k == "impactPxs":
                out[k] = [num(x) for x in v] if v else None
            elif k == "dayBaseVlm":
                out[k] = num(v) if v is not None else "0.0"
            else:
                out[k] = num(v)
        return out

    # ---- dispatch

    def answer(self, body: Any, now: int) -> tuple[int, Any, int, str]:
        if not isinstance(body, dict) or not isinstance(body.get("type"), str):
            raise BadRequest(MALFORMED)
        t = body["type"]
        fn = getattr(self, "t_" + t, None)
        if fn is None:
            if t in USER_EMPTY:
                payload = USER_EMPTY[t]() if callable(USER_EMPTY[t]) else USER_EMPTY[t]
                return 200, payload, weight(t, payload), "market:user-empty"
            raise BadRequest(MALFORMED)
        if t in READS and not self.w.covers(READS[t], now):
            return 503, None, 0, "market:outside-world"
        payload, rule = fn(body, now)
        return 200, payload, weight(t, payload), rule

    # ---- market types

    def t_meta(self, body, now):
        if body.get("dex") not in (None, ""):
            return None, "market:dex-unknown"
        return self.meta(now), "market:meta"

    def t_metaAndAssetCtxs(self, body, now):
        if body.get("dex") not in (None, ""):
            return None, "market:dex-unknown"
        uni, ctx = self.universe(now)
        meta = {"universe": uni, **{k: v for k, v in self.w.meta_at(now).items() if k != "universe"}}
        if not self.w.has_marks:
            return [meta, [self.ctx(ctx[u["name"]]) for u in uni]], "market:ctx-minute"
        mids = self.w.mids(now)
        marks = self.w.marks_at(now)
        out = []
        for u in uni:
            c = self.ctx(ctx[u["name"]])
            if not u.get("isDelisted"):
                mr = marks.get(u["name"])
                if mr is not None and mr["mark"] is not None:
                    c["markPx"] = num(mr["mark"])
                    if mr["oracle"] is not None:
                        c["oraclePx"] = num(mr["oracle"])
                if mids.get(u["name"]) is not None:
                    c["midPx"] = num(mids[u["name"]])
            out.append(c)
        return [meta, out], "market:ctx-marks"

    def t_allMids(self, body, now):
        uni, ctx = self.universe(now)
        mids = self.w.mids(now)
        out = {}
        for u in uni:
            if u.get("isDelisted"):
                continue
            m = mids.get(u["name"]) or ctx[u["name"]].get("midPx")
            if m is not None:
                out[u["name"]] = num(m)
        return dict(sorted(out.items())), "market:mids"

    def t_l2Book(self, body, now):
        coin = body.get("coin")
        if not isinstance(coin, str):
            raise BadRequest(MALFORMED)
        listed = coin in self.w.coins_at(now) and not self.w.settled(coin, now)   # its book however old, as live has one
        row = self.w.book(coin, now, None if listed else BOOK_LOOKBACK_HOURS)     # (or the world's age limit)
        if row is None:
            return None, "market:book-none"
        n_sig = body.get("nSigFigs")
        if n_sig is None:
            return public(row), "market:book"
        if n_sig not in (2, 3, 4, 5):
            raise BadRequest(MALFORMED)
        mant = body.get("mantissa")
        if mant is not None and (n_sig != 5 or mant not in (1, 2, 5)):
            raise BadRequest(MALFORMED)
        return {"coin": row["coin"], "time": row["time"],
                "levels": [group(row["levels"][0], n_sig, mant, bids=True),
                           group(row["levels"][1], n_sig, mant, bids=False)]}, "market:book-grouped"

    def t_candleSnapshot(self, body, now):
        req = body.get("req")
        if not isinstance(req, dict) or req.get("interval") not in INTERVALS or not isinstance(req.get("coin"), str) \
                or not isinstance(req.get("startTime"), int):
            raise BadRequest(MALFORMED)
        coin, interval = req["coin"], req["interval"]
        iv = INTERVALS[interval]
        end = req.get("endTime")
        end = now if not isinstance(end, int) else min(end, now)
        cur = floor_to(now, iv)
        lo = max(floor_to(req["startTime"], iv), cur - (CANDLE_CAP - 1) * iv)
        hi = min(floor_to(end, iv), cur)
        settled = self.w.delistings_at(now).get(coin)
        if settled is not None:                     # the API's bars end with the settlement's; the 1m rows go on, flat
            hi = min(hi, floor_to(settled["settled_at"], iv))
        bars: list[dict] = []
        frozen = {r["t"]: r for r in self.w.frozen_rows(FROZEN[interval], coin, lo, hi, now)} if interval in FROZEN \
            else {}
        base = FROZEN_BASE.get(interval)
        base_first = self.w.frozen_first(FROZEN[base], coin, now) if base else None
        # The API kept 5,000 bars of 1h and 4h when they were frozen. A base series that starts after the coin's first
        # day was cut there, and a bar that starts before its first bar would be partial: none is served.
        days_first = self.w.frozen_first(FROZEN["1d"], coin, now) if base_first is not None and base != "1d" else None
        base_from = base_first if days_first is not None and base_first >= days_first + DAY else None
        # the base rows inside the bars asked for: [lo, hi + iv)
        base_rows = self.w.frozen_rows(FROZEN[base], coin, lo, hi + iv - 1, now) if base_first is not None else []
        # the world's rebuilt bars before the lookback (the module docstring: candles.prefix), and the prefix rows an
        # interval of PREFIX_BASE is aggregated from, by the bar they fall in; both empty in a world without a prefix
        pre = {r["t"]: r for r in self.w.frozen_rows(self.w.prefix[interval], coin, lo, min(hi, self.w.lookback), now)} \
            if interval in self.w.prefix and lo < self.w.lookback else {}
        pre_parts: dict[int, list[dict]] = {}
        if PREFIX_BASE.get(interval) in self.w.prefix and lo < self.w.lookback:
            for r in self.w.frozen_rows(self.w.prefix[PREFIX_BASE[interval]], coin, lo, min(hi + iv, self.w.lookback) - 1,
                                        now):
                pre_parts.setdefault(floor_to(r["t"], iv), []).append(r)
        before = self.w.minutes(coin, lo - MINUTE, lo) if lo > self.w.lookback else []
        prev_close: str | None = before[-1]["c"] if before else None      # the close the first bar may stand at
        rebuilt = False                             # the last bar served came from the prefix
        t = lo
        while t <= hi:
            closed = t + iv <= now
            from_prefix = False
            if closed and t in frozen:                              # the API's own bar
                bar = public(frozen[t])
            elif t + iv <= self.w.lookback and t in pre:            # before the 1m coverage: the world's rebuilt bar
                bar, from_prefix = public(pre[t]), True
            elif t + iv <= self.w.lookback:                         # before the 1m coverage: from a coarser series,
                own = pre_parts.get(t, [])                          # the prefix's rows and the frozen ones (the prefix
                parts = [r for r in base_rows if t <= r["t"] < t + iv] \
                    if base and (base_from is None or t >= base_from or own) else []    # completes a cut series' bar)
                parts = [{**r, "_np": r["n"] if r["n"] else 0} for r in parts]
                if own:                                             # the frozen row wins where both have one
                    seen = {r["t"] for r in parts}
                    parts = sorted([r for r in own if r["t"] not in seen] + parts, key=lambda r: r["t"])
                bar = aggregate(parts, t, iv, coin, interval, prev_close) if parts else None
                from_prefix = bool(own)
            else:
                stop = t + iv if closed else floor_to(now, MINUTE)
                rows = self.w.minutes(coin, t, stop)
                if t < self.w.lookback and base:                    # a bar across the coverage's start (3d, 1w, 1M)
                    rows = [{**r, "_np": r["n"]} for r in base_rows if t <= r["t"] < self.w.lookback] + rows
                if not closed:
                    # a prefix close never carries into the open bar: a coin without data from the lookback on
                    # (one that ended before it) has none
                    pc = rows[-1]["c"] if rows else (None if rebuilt else prev_close)
                    pm = partial_minute(self.w, coin, now, pc)
                    if pm is not None:
                        rows = rows + [pm]
                bar = aggregate(rows, t, iv, coin, interval, prev_close)
            if bar is not None:
                bars.append(bar)
                prev_close, rebuilt = bar["c"], from_prefix
            t += iv
        return bars, "market:candles"

    def t_recentTrades(self, body, now):
        coin = body.get("coin")
        if not isinstance(coin, str):
            raise BadRequest(MALFORMED)
        rows = [public(r) for r in self.w.trades(coin, now, RECENT_TRADES)]
        if self.w.has_users:
            users = self.w.trade_users(coin, rows)
            rows = [{**r, "users": users[r["tid"]]} if r["tid"] in users else r for r in rows]
        return rows[::-1], "market:trades"                       # newest first, as the API answers

    def t_fundingHistory(self, body, now):
        coin, start, end = body.get("coin"), body.get("startTime"), body.get("endTime")
        if not isinstance(coin, str) or not isinstance(start, int):
            raise BadRequest(MALFORMED)
        hi = now if not isinstance(end, int) else min(end, now)
        times, lines = self.w.frozen_timed("funding", coin, now)
        i = bisect.bisect_left(times, start)
        return [store.loads(x) for x in lines[i:min(i + FUNDING_PAGE, bisect.bisect_right(times, hi))]], "market:funding"

    def t_predictedFundings(self, body, now):
        uni, ctx = self.universe(now)
        nxt = floor_to(now, HOUR) + HOUR
        out = [[u["name"], [["HlPerp", {"fundingRate": num(ctx[u["name"]].get("funding")), "nextFundingTime": nxt,
                                         "fundingIntervalHours": 1}]]]
               for u in sorted(uni, key=lambda u: u["name"]) if not u.get("isDelisted")]
        return out, "market:predicted-hl-only"

    def t_perpDexs(self, body, now):
        return [None], "market:main-dex-only"

    def t_spotMeta(self, body, now):
        sm = self.w.spot_meta_at(now)
        if sm is None:
            return {"universe": [], "tokens": []}, "market:spot-empty"
        return sm, "market:spot-hype"

    def t_spotMetaAndAssetCtxs(self, body, now):
        sm = self.w.spot_meta_at(now)
        if sm is None:
            return [{"universe": [], "tokens": []}, []], "market:spot-empty"
        return [sm, [self.spot_ctx(u["name"], now) for u in sm["universe"]]], "market:spot-hype;guessed"

    def spot_ctx(self, coin: str, now: int) -> dict:
        """A spot pair's context from its trades: the last trade as the mark, 24 h volumes, the 1m open 24 h ago as
        prevDayPx; no book (midPx null) and no supply figures."""
        last = self.w.trades(coin, now, 1)
        base = ntl = Decimal(0)
        h = floor_to(now - DAY, HOUR)
        while h <= now:
            for x in self.w.trades_between(coin, max(h, now - DAY + 1), min(h + HOUR - 1, now)):
                base += Decimal(x["sz"])
                ntl += Decimal(x["sz"]) * Decimal(x["px"])
            h += HOUR
        ago = self.w.minutes(coin, floor_to(now - DAY, MINUTE), floor_to(now - DAY, MINUTE) + MINUTE)
        return {"prevDayPx": num(ago[0]["o"]) if ago else None, "dayNtlVlm": dec_str(ntl),
                "markPx": num(last[-1]["px"]) if last else None, "midPx": None, "circulatingSupply": None, "coin": coin,
                "totalSupply": None, "dayBaseVlm": dec_str(base)}

    # ---- accounts (a world that serves other accounts' rows)

    @staticmethod
    def _user(body) -> str:
        u = body.get("user")
        if not isinstance(u, str) or not RE_HEX40.match(u):
            raise BadRequest(MALFORMED)
        return u.lower()

    @staticmethod
    def _span(body, now) -> tuple[int, int]:
        start, end = body.get("startTime"), body.get("endTime")
        if not isinstance(start, int):
            raise BadRequest(MALFORMED)
        return start, (now if not isinstance(end, int) else min(end, now))

    def t_userFills(self, body, now):
        u = self._user(body)
        if not self.w.has_users:
            return [], "market:user-empty"
        rows = self.w.user_rows("user_fills", u, self.w.lookback, now, newest=True, limit=USER_FILLS,
                                keep=lambda r: r.get("twapId") is None)
        return rows, "market:user-fills" + (";guessed" if body.get("aggregateByTime") else "")

    def t_userFillsByTime(self, body, now):
        u = self._user(body)
        a, b = self._span(body, now)
        if not self.w.has_users:
            return [], "market:user-empty"
        rows = self.w.user_rows("user_fills", u, a, b, limit=USER_FILLS, keep=lambda r: r.get("twapId") is None)
        return rows, "market:user-fills" + (";guessed" if body.get("aggregateByTime") else "")

    def t_userTwapSliceFills(self, body, now):
        u = self._user(body)
        if not self.w.has_users:
            return [], "market:user-empty"
        rows = self.w.user_rows("user_fills", u, self.w.lookback, now, newest=True, limit=USER_FILLS,
                                keep=lambda r: r.get("twapId") is not None)
        return [{"fill": {**r, "twapId": None}, "twapId": r["twapId"]} for r in rows], "market:user-twap-fills;guessed"

    def t_userFunding(self, body, now):
        u = self._user(body)
        a, b = self._span(body, now)
        if not self.w.has_users:
            return [], "market:user-empty"
        return self.w.user_rows("user_funding", u, a, b, limit=USER_FUNDING), "market:user-funding;guessed"

    def t_userNonFundingLedgerUpdates(self, body, now):
        u = self._user(body)
        a, b = self._span(body, now)
        if not self.w.has_users:
            return [], "market:user-empty"
        return self.w.user_rows("user_ledger", u, a, b, limit=USER_LEDGER), "market:user-ledger"

    def t_exchangeStatus(self, body, now):
        return {"specialStatuses": None, "time": now}, "market:exchange-status;guessed"

    def t_clearinghouseState(self, body, now):
        zero = {"accountValue": "0.0", "totalNtlPos": "0.0", "totalRawUsd": "0.0", "totalMarginUsed": "0.0"}
        return {"marginSummary": dict(zero), "crossMarginSummary": dict(zero), "crossMaintenanceMarginUsed": "0.0",
                "withdrawable": "0.0", "assetPositions": [], "time": now}, "market:user-empty"


def api_ctx(r: dict) -> dict:
    """A context row as the API has it. The archive writes the book fields of a coin without a book (a delisted one)
    as zeros, where the API has null: midPx "0", premium "0", impactPxs ["0", "0"]."""
    try:
        bookless = r.get("midPx") is not None and Decimal(r["midPx"]) == 0
    except InvalidOperation:
        return r
    return {**r, "midPx": None, "premium": None, "impactPxs": None} if bookless else r


def delisted(r: dict) -> bool:
    if r.get("midPx") is not None or r.get("impactPxs"):
        return False
    try:
        return Decimal(r.get("openInterest") or "0") == 0
    except InvalidOperation:
        return False


def group(levels: list[dict], n_sig: int, mantissa: int | None, bids: bool) -> list[dict]:
    """Levels grouped to `n_sig` significant figures (bids down, asks up), as the API's nSigFigs, from the 20 levels
    the archive holds (so fewer, coarser levels than the API's full book)."""
    out: list[dict] = []
    for lv in levels:
        px = Decimal(lv["px"])
        if px <= 0:
            continue
        exp = math.floor(math.log10(px)) - n_sig + 1
        step = Decimal(mantissa or 1).scaleb(exp)
        q = (px / step).to_integral_value(rounding=ROUND_FLOOR if bids else ROUND_CEILING) * step
        key = format(q.normalize(), "f")
        if out and out[-1]["px"] == num(key):
            out[-1]["sz"] = dec_str(Decimal(out[-1]["sz"]) + Decimal(lv["sz"]))
            out[-1]["n"] += lv["n"]
        else:
            out.append({"px": num(key), "sz": lv["sz"], "n": lv["n"]})
    return out


def weight(t: str, payload: Any) -> int:
    if t in LIGHT:
        return 2
    if t == "userRole":
        return 60
    n = len(payload) if isinstance(payload, list) else 0
    if t in PER_20:
        return 20 + n // 20
    if t == "candleSnapshot":
        return 20 + n // 60
    return 20


# Every user is an empty account here: the paper account lives at the paper exchange (GET / here says so).
USER_EMPTY: dict[str, Any] = {
    "spotClearinghouseState": lambda: {"balances": []},
    "openOrders": list, "frontendOpenOrders": list, "userFills": list, "userFillsByTime": list, "userFunding": list,
    "historicalOrders": list, "userTwapSliceFills": list, "userTwapSliceFillsByTime": list, "twapHistory": list,
    "userNonFundingLedgerUpdates": list, "delegations": list, "delegatorHistory": list, "delegatorRewards": list,
    "subAccounts": lambda: None, "orderStatus": lambda: {"status": "unknownOid"}, "userRole": lambda: {"role": "missing"},
    "delegatorSummary": lambda: {"delegated": "0.0", "undelegated": "0.0", "totalPendingWithdrawal": "0.0",
                                 "nPendingWithdrawals": 0},
    "portfolio": list, "userVaultEquities": list, "maxBuilderFee": lambda: 0, "referral": lambda: None,
}
