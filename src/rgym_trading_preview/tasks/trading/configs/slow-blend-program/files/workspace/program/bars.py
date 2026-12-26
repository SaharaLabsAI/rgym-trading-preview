"""The market the rule reads: hourly and daily closes and the daily notional volume of every coin, built from the
lake's per-minute market contexts.

- The minute's price is the mid, or the mark where the minute has no mid (empty or not above zero).
- A coin's bars cover its listed span only: from its first to its last minute with a mid above zero, in the days
  read. Before it (a listing's first minutes) and after it (a delisted coin) no row is used; inside it a minute
  without a mid still takes the mark.
- An hourly close is the hour's last recorded price, a daily close the UTC day's last recorded price; the day's
  volume is the 24-hour notional volume at the day's last recorded minute.

    m = build(start, end, folder, jobs=2)      # a Market over the whole UTC days [start, end)
    m.decisions(), m.universe(30), m.daily_returns(), m.h1.c, m.d1.c, m.d1.ntl
"""
from __future__ import annotations

import os
import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

from lake import COLUMNS, Lake, ms

MIN_CLOSES = 31                                       # daily closes a coin needs to be in a universe
TABLES = {"h1": ["t", "c"],                           # t: the bar's open, ms UTC
          "d1": ["t", "c", "ntl"]}                    # t: the day's 00:00
HOUR_MS, DAY_MS = 3_600_000, 86_400_000
_LAKES: dict[int, Lake] = {}                          # one HTTP client per process (coins are parsed in workers)


def ts(x) -> pd.Timestamp:
    t = pd.Timestamp(x)
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


class Bars:
    """Closes of one bar size as a wide frame `c` (index: bar open, UTC; columns: coins). A missing bar between a
    coin's first and last bar repeats the last close; outside them the coin has no value. `ntl` (daily bars only) is
    the notional volume, zero where missing inside the coin's bars."""

    def __init__(self, c: pd.DataFrame, index: pd.DatetimeIndex, ntl: pd.DataFrame | None = None):
        c = c.reindex(index)
        alive = c.ffill().notna() & c.bfill().notna()          # between a coin's first and last bar
        self.c = c.ffill().where(alive)
        self.ntl = ntl.reindex(index).fillna(0).where(alive) if ntl is not None else None


class Market:
    """Hourly bars `h1` and daily bars `d1` over [start, end), with what the rule reads from them."""

    def __init__(self, h1: Bars, d1: Bars, start, end):
        self.h1, self.d1 = h1, d1
        self.start, self.end = ts(start), ts(end)
        self.coins = list(d1.c.columns)
        self._universes: dict[int, pd.DataFrame] = {}

    def decisions(self) -> pd.DatetimeIndex:
        """The decision bars: every Sunday 23:00 hourly bar. A weight set on such a row is decided at that bar's
        close and held from Monday 00:00."""
        idx = self.h1.c.index
        return idx[(idx.dayofweek == 6) & (idx.hour == 23)]

    def at_decisions(self, daily: pd.DataFrame | pd.Series):
        """A daily table (index: day, value known at the day's end) on the decision rows: each Sunday's value."""
        dec = self.decisions()
        return daily.reindex(dec.floor("1D")).set_axis(dec)

    def daily_returns(self) -> pd.DataFrame:
        """Close over the previous close; NaN where either is missing."""
        return self.d1.c.pct_change(fill_method=None)

    def universe(self, n: int) -> pd.DataFrame:
        """At each decision, the universe of size n: among the coins that have a bar at the decision and at least
        MIN_CLOSES daily closes by Sunday, the n with the most notional volume over the 30 days through Sunday
        (ties to the first coin, and only coins with volume). New listings do not take a place before they are
        seasoned, so the universe holds n coins whenever n such coins exist. Index: decisions; boolean."""
        if n not in self._universes:
            dec = self.decisions()
            ntl = self.d1.ntl.reindex(columns=self.coins).fillna(0.0)
            vol = self.at_decisions(ntl.rolling(30, min_periods=1).sum())          # the 30 days through Sunday
            seasoned = self.at_decisions(self.d1.c.notna().cumsum() >= MIN_CLOSES).fillna(False).astype(bool)
            alive = self.h1.c.reindex(index=dec, columns=self.coins).notna()
            ok = seasoned & alive & (vol > 0)
            rank = vol.where(ok).rank(axis=1, ascending=False, method="first")
            self._universes[n] = (rank <= n) & ok
        return self._universes[n]


# ------------------------------------------------------------------------------------------- from the lake

def _table_path(folder: str, table: str, coin: str) -> str:
    return os.path.join(folder, table, f"{coin}.parquet")


def _price(df: pd.DataFrame) -> pd.Series:
    """The minute's price: the mid, or the mark where the minute has no mid (empty or not above zero); NaN when it
    has neither."""
    mid, mark = df.mid_px, df.mark_px
    return mid.where(mid > 0, mark.where(mark > 0))


def _closes(t: np.ndarray, px: pd.Series, width: int, last: dict | None = None) -> pd.DataFrame:
    """Per bucket of `width` ms (rows in time order): the last recorded price as `c`; `last` adds each named
    series' last recorded value per bucket."""
    last = last or {}
    g = pd.DataFrame({"t": t // width * width, "px": px.to_numpy(), **{k: v.to_numpy() for k, v in last.items()}})
    agg = {"c": ("px", "last"), **{k: (k, "last") for k in last}}
    return g.groupby("t", sort=True).agg(**agg).reset_index()     # last skips missing values


def _lake(last_day: str) -> Lake:
    """This process's client, taking `last_day` as the lake's last day: the one the coins were fetched with."""
    pid = os.getpid()
    if pid not in _LAKES or _LAKES[pid].last_day() != last_day:
        _LAKES[pid] = Lake(log=lambda *_: None, last_day=last_day)
    return _LAKES[pid]


def _month(coin: str, a: pd.Timestamp, lo: pd.Timestamp, hi: pd.Timestamp, last_day: str,
           span: tuple[int, int] | None = None) -> dict | None:
    """One month (YYYY-MM) of a coin's contexts inside the days [lo, hi), as partial tables, restricted to the
    minutes in `span` (first, last; ms, inclusive) when given; None without rows. Also: the month's first and last
    minute ("rows") and its first and last minute with a mid above zero ("mids", None without one)."""
    lo, hi = max(lo, a), min(hi, a + pd.offsets.MonthBegin(1))
    df = _lake(last_day).frames(coin, COLUMNS, lo, hi) if lo < hi else None
    if df is None:
        return None
    df = df.apply(pd.to_numeric, errors="coerce").dropna(subset=["time"])
    df = df.sort_values("time", kind="stable").drop_duplicates("time", keep="last")
    if span is not None:
        df = df[(df.time >= span[0]) & (df.time <= span[1])]
    if df.empty:
        return None
    t = df.time.to_numpy(np.int64)
    m = t[(df.mid_px > 0).to_numpy()]
    px = _price(df)
    return {"rows": (int(t[0]), int(t[-1])), "mids": (int(m[0]), int(m[-1])) if len(m) else None,
            "h1": _closes(t, px, HOUR_MS), "d1": _closes(t, px, DAY_MS, {"ntl": df.day_ntl_vlm})}


def _coin_tables(args) -> str:
    """Worker: one coin's contexts of the days [lo, hi), read a month at a time, into the two tables (each
    written only when missing, atomically), over the coin's listed span. The months holding the span's ends are
    read again, cut to the span. `last_day`: the lake's last day when the coins were fetched."""
    folder, coin, first, last, lo, hi, last_day = args
    todo = [k for k in TABLES if not os.path.exists(_table_path(folder, k, coin))]
    if not todo:
        return coin
    parts = {}
    for per in pd.period_range(first, last, freq="M"):
        a = pd.Timestamp(per.start_time, tz="UTC")
        if (r := _month(coin, a, lo, hi, last_day)) is not None:
            parts[a] = r
    listed = [(a, r["mids"]) for a, r in parts.items() if r["mids"] is not None]
    kept = []
    if listed:
        (a0, (first_mid, _)), (a1, (_, last_mid)) = listed[0], listed[-1]
        for a, r in parts.items():
            if a < a0 or a > a1:
                continue                                               # wholly before or after the listed span
            if r["rows"][0] < first_mid or r["rows"][1] > last_mid:
                r = _month(coin, a, lo, hi, last_day, (first_mid, last_mid))
            if r is not None:
                kept.append(r)

    def merge(parts, cols, last=()):
        if not parts:
            return pd.DataFrame({c: pd.Series(dtype="int64" if c == "t" else "float64") for c in cols})
        x = pd.concat(parts, ignore_index=True)
        if x.t.duplicated().any():                                     # a bucket split over two months: never, for
            x = x.groupby("t", sort=True).agg({"c": "last", **{k: "last" for k in last}}).reset_index()  # whole days
        return x[cols]

    out = {"h1": merge([r["h1"] for r in kept], TABLES["h1"]).dropna(subset=["c"]),
           "d1": merge([r["d1"] for r in kept], TABLES["d1"], ("ntl",)).dropna(subset=["c", "ntl"], how="all")}
    for k in todo:
        p = _table_path(folder, k, coin)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = f"{p}.{os.getpid()}.tmp"
        out[k].reset_index(drop=True).to_parquet(tmp, index=False)
        os.replace(tmp, p)
    return coin


def _wide(folder: str, table: str, coins: list[str], index: pd.DatetimeIndex, fields: tuple[str, ...]) -> dict:
    """{field: wide frame on `index` (columns: coins)} from the tables; rows off the index are left out."""
    vals = {f: np.full((len(index), len(coins)), np.nan) for f in fields}
    lo, hi = ms(index[0]), ms(index[-1])
    for j, coin in enumerate(coins):
        p = _table_path(folder, table, coin)
        if not os.path.exists(p):
            continue
        df = pd.read_parquet(p, columns=["t", *fields])
        df = df[(df.t >= lo) & (df.t <= hi)]
        pos = index.get_indexer(pd.to_datetime(df.t.to_numpy(), unit="ms", utc=True))
        keep = pos >= 0
        for f in fields:
            vals[f][pos[keep], j] = df[f].to_numpy(dtype=float)[keep]
    return {f: pd.DataFrame(v, index=index, columns=coins) for f, v in vals.items()}


def build(start, end, folder: str, jobs: int = 2, log=print) -> Market:
    """The Market over the whole UTC days [start, end) from the lake's contexts: every coin with a file in the
    span is fetched (one request per month), parsed into tables under `folder` by `jobs` processes, and read into
    wide frames. No row of a day before `start` or at or after `end` is read, even when a later day comes out
    while the build runs. Coins: every coin with a daily close in the span."""
    start, end = ts(start), ts(end)
    if start != start.floor("1D") or end != end.floor("1D") or start >= end:
        raise ValueError(f"a market spans whole UTC days: [{start}, {end})")
    http = Lake(log=log)
    first, last = start.strftime("%Y-%m-%d"), (end - pd.Timedelta("1D")).strftime("%Y-%m-%d")
    spans = {c: (max(a, first), min(z, last)) for c, (a, z) in http.spans().items() if z >= first and a <= last}
    t0, n0 = time.time(), http.fetched
    http.fetch(sorted(spans), start, end)
    log(f"lake contexts: {len(spans)} coins from {first} to {last}, {http.fetched - n0} requests, "
        f"{time.time() - t0:.0f} s")
    todo = [(folder, coin, a, z, start, end, http.last_day())
            for coin, (a, z) in sorted(spans.items(), key=lambda kv: kv[1][0])          # longest histories first
            if not all(os.path.exists(_table_path(folder, k, coin)) for k in TABLES)]
    if jobs <= 1:
        for a in todo:
            _coin_tables(a)
    elif todo:
        with ProcessPoolExecutor(jobs) as ex:
            list(ex.map(_coin_tables, todo, chunksize=1))

    hidx = pd.date_range(start, end - pd.Timedelta(1), freq="1h")
    didx = pd.date_range(start, end - pd.Timedelta(1), freq="1D")
    cands = sorted(spans)
    d = _wide(folder, "d1", cands, didx, ("c", "ntl"))
    coins = [c for c in cands if d["c"][c].notna().any()]
    if not coins:
        raise FileNotFoundError(f"the lake has no contexts for [{start.date()}, {end.date()})")
    h = _wide(folder, "h1", coins, hidx, ("c",))
    return Market(Bars(h["c"], hidx), Bars(d["c"][coins], didx, ntl=d["ntl"][coins]), start, end)
