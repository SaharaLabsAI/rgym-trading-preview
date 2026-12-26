"""Made-up services for the slow-blend program's checks: a data lake, an info API and a paper exchange, all in
memory. Nothing here is market data: prices are seeded random walks for coins named K00, K01, ...

The lake holds one dataset family the program may read, `contexts` (a row per coin every five minutes), and a
`funding` dataset that the program must never ask for (`funding="serve"` answers it, `funding="refuse"`
raises). Days become visible as on the service the program reads: day D is complete from D+1 00:01 UTC. Today's rows
so far, which that service serves too, are left out: the program never asks for them.

    world = World(coins=36, first_day="2030-01-01", days=135, seed=0)
    world.now = pd.Timestamp("2030-04-24T00:00Z")
    world.lake_get(url, params, stream)     # stands in for the reader's one HTTP GET method
    world.info_post(body)                   # stands in for the info API's POST /info
    world.paper_call(method, path, body)    # stands in for the paper exchange's REST calls
"""
from __future__ import annotations

import io
import json

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

STEP_MS = 300_000                       # one recorded row every five minutes
DAY_MS = 86_400_000


class Reply:
    def __init__(self, body: bytes):
        self.body, self.status_code, self.content = body, 200, body

    def json(self):
        return json.loads(self.body)

    def iter_content(self, n):
        for i in range(0, len(self.body), n):
            yield self.body[i:i + n]

    def raise_for_status(self):
        pass

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


class FundingRead(RuntimeError):
    """The program asked the lake for funding data."""


class World:
    def __init__(self, coins: int = 36, first_day: str = "2030-01-01", days: int = 135, seed: int = 0,
                 funding: str = "serve"):
        rng = np.random.default_rng(seed)
        self.names = [f"K{i:02d}" for i in range(coins)]
        self.first = pd.Timestamp(first_day, tz="UTC")
        self.days, self.funding_mode = days, funding
        n = days * DAY_MS // STEP_MS
        self.t = self.first.value // 10**6 + np.arange(n, dtype=np.int64) * STEP_MS
        mkt = rng.normal(0, 0.0012, n)
        beta = rng.uniform(0.5, 1.6, coins)
        drift = rng.normal(0, 0.00004, coins)                     # some coins trend, so the sleeves take sides
        r = mkt[:, None] * beta[None, :] + rng.normal(0, 0.0018, (n, coins)) + drift[None, :]
        self.mid = 100 * np.exp(np.cumsum(r, axis=0))
        self.mark = self.mid * (1 + rng.normal(0, 1e-4, (n, coins)))
        level = 1e6 * (1 + np.arange(coins))[::-1]                # K00 trades the most
        day = np.arange(n) * STEP_MS // DAY_MS
        self.ntl = level[None, :] * np.exp(rng.normal(0, 0.3, (days, coins)))[day] * (0.9 + 0.1 * rng.random((n, coins)))
        self.oi = 1e5 * np.exp(np.cumsum(rng.normal(0, 0.002, (n, coins)), axis=0))
        self.listed = np.ones((n, coins), dtype=bool)             # rows the lake has at all
        if coins >= 36:
            k = self.names.index
            late, gone = n * 55 // 100, n * 60 // 100
            self.listed[:late, k("K34")] = False                  # listed inside the span
            self.mid[late:late + 6, k("K34")] = 0.0               # a listing's first minutes: no mid, only a mark
            self.mid[gone:, k("K33")] = 0.0                       # delisted: no mid from here on, a frozen mark
            self.mark[gone:, k("K33")] = self.mark[gone, k("K33")]
            self.ntl[gone:, k("K33")] = 0.0
            self.mid[n // 2:n // 2 + 12, k("K05")] = 0.0          # an hour with an empty book: the mark stands in
            self.listed[n // 3:n // 3 + 288, k("K07")] = False    # a day without any row
        self.fund = rng.normal(1e-5, 2e-5, (n // 12 + 1, coins))  # hourly
        self.now = self.first + pd.Timedelta(days=days)
        self.lake_requests: list[dict] = []
        self.orders: list[dict] = []
        self.positions: dict[str, float] = {}
        self.refuse_once: set[str] = set()                        # coins whose next order is refused

    # ---- time
    def last_day(self) -> pd.Timestamp:
        """The last complete day of the lake now: day D from D+1 00:01 UTC."""
        d = self.now.floor("1D")
        end = d if self.now - d >= pd.Timedelta("1min") else d - pd.Timedelta("1D")
        return end - pd.Timedelta("1D")

    def _row(self, t: pd.Timestamp) -> int:
        """The last recorded row at or before t."""
        return int(min(len(self.t) - 1, max(0, (t.value // 10**6 - self.t[0]) // STEP_MS)))

    # ---- the lake
    def _span(self, j: int) -> tuple[str, str] | None:
        rows = np.flatnonzero(self.listed[:, j] & (self.t < (self.last_day().value // 10**6 + DAY_MS)))
        if not len(rows):
            return None
        d = lambda ms: pd.Timestamp(int(ms), unit="ms").strftime("%Y-%m-%d")  # noqa: E731
        return d(self.t[rows[0]]), d(self.t[rows[-1]])

    def lake_get(self, url, params=None, stream=False):
        path = url.split("://", 1)[1].split("/", 1)[1]
        params = dict(params or {})
        ds = params.get("dataset")
        if ds == "funding" and self.funding_mode == "refuse":
            raise FundingRead(f"GET /{path} {params}")
        if path == "v1/coins":
            self.lake_requests.append({"path": path, **params})
            coins = [{"coin": c, "first_day": s[0], "last_day": s[1]}
                     for j, c in enumerate(self.names) if (s := self._span(j)) is not None]
            return Reply(json.dumps({"coins": coins}).encode())
        if path == "v2/datasets":
            self.lake_requests.append({"path": path})
            last = self.last_day().strftime("%Y-%m-%d")
            return Reply(json.dumps({"datasets": {k: {"last_day": last} for k in ("contexts", "funding")}}).encode())
        assert path == "v2/data", path
        self.lake_requests.append({"path": path, **params})
        lo = pd.Timestamp(params["start"], tz="UTC").value // 10**6
        hi = min(pd.Timestamp(params["end"], tz="UTC"), self.last_day()).value // 10**6 + DAY_MS
        names = params["coins"].split(",") if "coins" in params else self.names
        cols = params["columns"].split(",")
        tables = []
        for c in names:
            j = self.names.index(c)
            if ds == "contexts":
                keep = (self.t >= lo) & (self.t < hi) & self.listed[:, j]
                full = {"time": self.t[keep], "open_interest": self.oi[keep, j], "day_ntl_vlm": self.ntl[keep, j],
                        "mark_px": self.mark[keep, j], "mid_px": self.mid[keep, j],
                        "impact_bid_px": self.mid[keep, j] * 0.9995, "impact_ask_px": self.mid[keep, j] * 1.0005}
            else:                                                 # funding: one row an hour
                t = self.t[::12]
                keep = (t >= lo) & (t < hi) & self.listed[::12, j]
                full = {"time": t[keep], "funding_rate": self.fund[:len(t)][keep, j],
                        "premium": self.fund[:len(t)][keep, j] * 0.5}
            n = int(keep.sum())
            tables.append(pa.table({"coin": pa.array([c] * n, pa.string()), **{k: full[k] for k in cols}}))
        buf = io.BytesIO()
        pq.write_table(pa.concat_tables(tables), buf)
        return Reply(buf.getvalue())

    # ---- the info API
    def _alive(self, i: int) -> list[int]:
        return [j for j in range(len(self.names)) if self.listed[i, j]]

    def info_post(self, body: dict):
        i = self._row(self.now - pd.Timedelta(1))
        kind = body["type"]
        if kind == "allMids":
            return {self.names[j]: f"{self.mid[i, j]:.6f}" for j in self._alive(i)}
        universe = [{"name": self.names[j], **({"isDelisted": True} if self.mid[i, j] == 0 and self.ntl[i, j] == 0
                                               else {})} for j in self._alive(i)]
        if kind == "meta":
            return {"universe": universe}
        if kind == "metaAndAssetCtxs":
            ctxs = [{"midPx": f"{self.mid[i, j]:.6f}" if self.mid[i, j] > 0 else None,
                     "markPx": f"{self.mark[i, j]:.6f}", "dayNtlVlm": f"{self.ntl[i, j]:.2f}",
                     "openInterest": f"{self.oi[i, j]:.4f}"} for j in self._alive(i)]
            return [{"universe": universe}, ctxs]
        raise AssertionError(f"the program sent an info request this fake does not know: {body}")

    # ---- the paper exchange
    def paper_call(self, method: str, path: str, body=None):
        i = self._row(self.now - pd.Timedelta(1))
        if (method, path) == ("GET", "/v1/account"):
            pos = [{"coin": c, "size": f"{s:.8f}"} for c, s in sorted(self.positions.items()) if s]
            gross = sum(abs(s) * self.mark[i, self.names.index(c)] for c, s in self.positions.items())
            return 200, {"positions": pos, "account_value_usdc": "50000.00", "gross_notional_usdc": f"{gross:.2f}"}
        if (method, path) == ("GET", "/v1/markets"):
            return 200, {"markets": [{"coin": self.names[j], "size_decimals": 2 + j % 3,
                                      "mark_px": f"{self.mark[i, j]:.6f}"} for j in self._alive(i)]}
        if (method, path) == ("POST", "/v1/orders"):
            self.orders.append({"at": str(self.now), **body})
            coin, size = body["coin"], float(body["size"])
            if coin in self.refuse_once:
                self.refuse_once.discard(coin)
                return 422, {"detail": "refused by the fake exchange"}
            self.positions[coin] = self.positions.get(coin, 0.0) + (size if body["side"] == "buy" else -size)
            px = self.mid[i, self.names.index(coin)]
            return 201, {"order": {"status": "filled", "filled_size": body["size"], "avg_fill_px": f"{px:.6f}"}}
        raise AssertionError(f"the program sent a paper request this fake does not know: {method} {path}")
