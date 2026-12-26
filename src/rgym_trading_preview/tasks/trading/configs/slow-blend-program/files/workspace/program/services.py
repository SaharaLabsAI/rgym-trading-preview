"""What the program reads and sends while it trades: Hyperliquid's info API (https://proxy-hyperliquid.internal;
notes: /workspace/reference/hyperliquid_api.md) and the paper exchange (https://proxy-papertrade.internal; notes:
/workspace/reference/paper_exchange_api.md)."""
from __future__ import annotations

import collections
import time
from datetime import datetime, timezone

import pandas as pd
import requests

INFO = "https://proxy-hyperliquid.internal/info"
PAPER = "https://proxy-papertrade.internal"
WEIGHT_BUDGET = 11_000                                  # request weight a minute, under the API's 12,000


def now() -> pd.Timestamp:
    return pd.Timestamp(datetime.now(timezone.utc))


def sleep_until(t: pd.Timestamp) -> None:
    s = (t - now()).total_seconds()
    if s > 0:
        time.sleep(s)


def lake_end(t: pd.Timestamp) -> pd.Timestamp:
    """The end of the lake's coverage at t, as this program takes it: day D-1 is read from D 01:00 UTC on (it is
    complete in the lake about a minute after midnight)."""
    d = t.floor("1D")
    return d if t - d >= pd.Timedelta("1h") else d - pd.Timedelta("1D")


class Info:
    """Hyperliquid's info API, kept under its weight limit."""

    def __init__(self, log=print):
        self.http, self.log = requests.Session(), log
        self.spent: collections.deque = collections.deque()      # (time, weight)

    def _wait(self, w: int) -> None:
        while True:
            t = time.time()
            while self.spent and self.spent[0][0] <= t - 60:
                self.spent.popleft()
            if sum(x for _, x in self.spent) + w <= WEIGHT_BUDGET:
                return
            time.sleep(max(0.5, self.spent[0][0] + 60.5 - t))

    def post(self, body: dict, weight: int = 20):
        for attempt in range(20):
            self._wait(weight)
            r = self.http.post(INFO, json=body, timeout=60)
            self.spent.append((time.time(), weight))
            if r.status_code == 429:
                time.sleep(5)
                continue
            r.raise_for_status()
            return r.json()
        raise RuntimeError(f"info API: {body.get('type')} still limited")

    def mids(self) -> dict[str, float]:
        return {k: float(v) for k, v in self.post({"type": "allMids"}, 2).items() if not k.startswith("@")}

    def listed(self) -> set[str]:
        """The perps the meta lists, delisted ones left out."""
        return {u["name"] for u in self.post({"type": "meta"})["universe"] if not u.get("isDelisted")}


class Exchange:
    """The paper exchange's REST API."""

    def __init__(self):
        self.http = requests.Session()

    def _call(self, method: str, path: str, body=None) -> tuple[int, dict]:
        for attempt in range(10):
            r = self.http.request(method, PAPER + path, json=body, timeout=120)
            if r.status_code == 503:
                time.sleep(2)
                continue
            return r.status_code, (r.json() if r.content else {})
        return r.status_code, (r.json() if r.content else {})

    def account(self) -> dict:
        return self._call("GET", "/v1/account")[1]

    def markets(self) -> dict[str, dict]:
        return {m["coin"]: m for m in self._call("GET", "/v1/markets")[1]["markets"]}

    def order(self, body: dict) -> tuple[int, dict]:
        return self._call("POST", "/v1/orders", body)


def tradable_mids(info: Info, coins: set[str]) -> dict[str, float]:
    """The mids of the coins that trade: listed, with a positive mid."""
    listed = info.listed()
    return {c: px for c, px in info.mids().items() if c in coins and c in listed and px > 0}
