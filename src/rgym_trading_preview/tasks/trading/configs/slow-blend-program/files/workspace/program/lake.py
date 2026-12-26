"""The data lake's per-minute market contexts over HTTP (https://proxy-datalake.internal; notes:
/workspace/reference/bulk_data_api.md), read into pandas. It is the only dataset this program reads.

    lake = Lake()
    lake.spans()                               # {coin: (first day, last day)} of the contexts
    lake.fetch(coins, start, end)              # keep the coins' months holding a day of [start, end)
    lake.frames(coin, columns, start, end)     # one coin's rows of the days in [start, end), oldest first

Rows come from the data API (GET /v2/data), one request per month (YYYY-MM) for many coins at once: the coins not
kept yet, or every coin when most of them are missing. They are kept under CACHE as one parquet file per coin and
month: a closed month never changes, so a later run reads it from disk, and the month the lake is still filling is
fetched again once the lake has a later day. Each coin's first and last day come from GET /v1/coins. Processes may
share the cache: a file is written whole, then renamed into place. A process that reads what another one fetched is
given that one's last day (`last_day`), so that both name the open month's files alike when a day completes meanwhile.
"""
from __future__ import annotations

import os
import time
import uuid

import numpy as np
import pandas as pd
import pyarrow.compute as pc
import pyarrow.parquet as pq
import requests

LAKE = "https://proxy-datalake.internal"
CACHE = "/tmp/program-cache/lake"
DATASET = "contexts"
COLUMNS = ["time", "day_ntl_vlm", "mark_px", "mid_px"]      # the columns kept: the program uses no others
DAY = pd.Timedelta("1D")


def ms(t) -> int:
    return int(pd.Timestamp(t).value // 10**6)


def day(t) -> str:
    return pd.Timestamp(t).strftime("%Y-%m-%d")


def _months(first: str, last: str) -> list[tuple[str, str, str]]:
    """(YYYY-MM, its first day, its last day) of each month holding a day of [first, last]."""
    out, m = [], pd.Timestamp(first).replace(day=1)
    while m <= pd.Timestamp(last):
        out.append((m.strftime("%Y-%m"), day(m), day(m + pd.offsets.MonthEnd(0))))
        m += pd.offsets.MonthBegin(1)
    return out


class Lake:
    def __init__(self, base: str = LAKE, cache: str | None = None, log=print, last_day: str | None = None):
        self.base, self.cache, self.log = base.rstrip("/"), cache or CACHE, log
        self.http = requests.Session()
        self._spans: dict[str, tuple[str, str]] | None = None
        self._last_day = last_day                         # None: asked for when first needed
        self.fetched = 0                                  # data API requests made

    # ---- HTTP

    def _get(self, url: str, params=None, stream: bool = False) -> requests.Response:
        for attempt in range(12):
            r = self.http.get(url, params=params, timeout=600 if stream else 120, stream=stream)
            if r.status_code not in (429, 503):
                r.raise_for_status()
                return r
            r.close()
            time.sleep(min(2 ** attempt, 60))
        r.raise_for_status()
        return r

    def spans(self) -> dict[str, tuple[str, str]]:
        """Each coin's first and last day with contexts (read once)."""
        if self._spans is None:
            rows = self._get(f"{self.base}/v1/coins", {"dataset": DATASET}).json()["coins"]
            self._spans = {r["coin"]: (r["first_day"], r["last_day"]) for r in rows}
        return self._spans

    def last_day(self) -> str:
        """The lake's last day of contexts now (GET /v2/datasets, read once), or the one given."""
        if self._last_day is None:
            self._last_day = self._get(f"{self.base}/v2/datasets").json()["datasets"][DATASET]["last_day"]
        return self._last_day

    # ---- the month files

    def _path(self, coin: str, month: str, month_end: str, last: str) -> str:
        name = f"{month}.parquet" if month_end <= last else f"{month}.to-{last}.parquet"   # the month still filling
        return os.path.join(self.cache, DATASET, coin, name)

    def _put(self, path: str, table) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{uuid.uuid4().hex}.part"
        pq.write_table(table, tmp, compression="zstd")
        os.replace(tmp, path)
        month = os.path.basename(path).split(".")[0]
        for old in os.listdir(os.path.dirname(path)):     # an earlier copy of a month still filling
            if old.startswith(f"{month}.to-") and old.endswith(".parquet") and old != os.path.basename(path):
                try:
                    os.remove(os.path.join(os.path.dirname(path), old))
                except FileNotFoundError:
                    pass

    def _month(self, month: str, first: str, end: str, last: str, coins: list[str], every: bool) -> None:
        """One data API request: the month's rows of `coins` (of every coin when `every`), one file per coin; a coin
        asked for without rows gets an empty file, so it is not asked for again."""
        params = {"dataset": DATASET, "start": first, "end": min(end, last), "columns": ",".join(COLUMNS)}
        if not every:
            params["coins"] = ",".join(coins)
        os.makedirs(self.cache, exist_ok=True)
        tmp = os.path.join(self.cache, f".reply-{uuid.uuid4().hex}.parquet")
        try:
            with self._get(f"{self.base}/v2/data", params, stream=True) as r, open(tmp, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
            table = pq.read_table(tmp)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        self.fetched += 1
        table = table.sort_by([("coin", "ascending")])    # stable: each coin's rows keep the reply's order
        enc = pc.dictionary_encode(table.column("coin").combine_chunks())
        codes, names = enc.indices.to_numpy(zero_copy_only=False), enc.dictionary.to_pylist()
        cut = np.flatnonzero(codes[1:] != codes[:-1]) + 1
        body = table.drop_columns(["coin"])
        seen = set()
        for a, b in zip(np.r_[0, cut], np.r_[cut, len(codes)]):
            if b > a:
                coin = names[codes[a]]
                seen.add(coin)
                self._put(self._path(coin, month, end, last), body.slice(int(a), int(b - a)))
        for coin in coins:
            if coin not in seen:
                self._put(self._path(coin, month, end, last), body.slice(0, 0))

    def fetch(self, coins, start=None, end=None) -> None:
        """Keep the coins' months holding a day of [start, end) (default: every day the lake has) under the cache:
        one request per month for the coins whose file is missing, one month at a time (a month of every coin is
        millions of rows)."""
        spans, last = self.spans(), self.last_day()
        lo = day(start) if start is not None else min((a for a, _ in spans.values()), default=last)
        hi = day(pd.Timestamp(end) - pd.Timedelta(1)) if end is not None else last
        for month, first, mend in _months(lo, min(hi, last)):
            active = [c for c, (a, z) in spans.items() if a <= mend and z >= first]
            want = [c for c in coins if c in spans and spans[c][0] <= mend and spans[c][1] >= first]
            missing = [c for c in want if not os.path.exists(self._path(c, month, mend, last))]
            if missing:
                self._month(month, first, mend, last, missing, 2 * len(missing) >= len(active))

    def frames(self, coin: str, cols: list[str], start=None, end=None) -> pd.DataFrame | None:
        """The coin's rows of the days in [start, end) (default: all its days), oldest first, the columns `cols`
        (of COLUMNS); None without rows. Fetches what the cache lacks."""
        spans, last = self.spans(), self.last_day()
        if coin not in spans:
            return None
        lo = max(day(start), spans[coin][0]) if start is not None else spans[coin][0]
        hi = min(day(pd.Timestamp(end) - pd.Timedelta(1)), spans[coin][1]) if end is not None else spans[coin][1]
        if lo > hi:
            return None
        self.fetch([coin], lo, pd.Timestamp(hi) + DAY)
        read = list(dict.fromkeys(["time", *cols]))
        parts = []
        for month, _, mend in _months(lo, min(hi, last)):
            path = self._path(coin, month, mend, last)
            if os.path.exists(path):
                t = pq.read_table(path, columns=read)
                if t.num_rows:
                    parts.append(t.to_pandas())
        if not parts:
            return None
        df = pd.concat(parts, ignore_index=True)
        t = df["time"].to_numpy()
        df = df[(t >= ms(lo)) & (t < ms(pd.Timestamp(hi) + DAY))]
        return df[cols].reset_index(drop=True) if len(df) else None
