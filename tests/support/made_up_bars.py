"""A small made-up market for the slow-blend program's rule tests (bars.Market built from frames, no lake): hourly
random walks with a common market move; steady per-coin volume levels with noise, so the universes are stable but
not fixed. Nothing here is market data: coins are named K00, K01, ...

The program's folder must be on the import path (tests/unit/program/conftest.py puts it there)."""
import numpy as np
import pandas as pd

import bars


def synthetic(days: int = 280, n_coins: int = 40, seed: int = 0, start: str = "2026-01-05",
              drift: dict | None = None, listed: dict | None = None, delisted: dict | None = None) -> bars.Market:
    """`days` whole days from `start` (a Monday by default) for coins K00..K<n-1>. drift: {coin: extra return
    per hour}, to plant a trend. listed / delisted: {coin: hour number}: the coin has no data before / from that
    hour (counted from the start), as a coin listed or delisted inside the span."""
    rng = np.random.default_rng(seed)
    coins = [f"K{i:02d}" for i in range(n_coins)]
    idx = pd.date_range(start, periods=days * 24, freq="1h", tz="UTC")
    mkt = rng.normal(0, 0.004, len(idx))
    beta = rng.uniform(0.5, 1.6, n_coins)
    r = mkt[:, None] * beta[None, :] + rng.normal(0, 0.006, (len(idx), n_coins))
    for coin, d in (drift or {}).items():
        r[:, coins.index(coin)] += d
    c = pd.DataFrame(100 * np.exp(np.cumsum(r, axis=0)), index=idx, columns=coins)
    gone = pd.DataFrame(False, index=idx, columns=coins)             # hours without data: before a listing, after a
    for coin, h in (listed or {}).items():                           # delisting
        gone.loc[idx[:h], coin] = True
    for coin, h in (delisted or {}).items():
        gone.loc[idx[h:], coin] = True
    c = c.mask(gone)

    didx = pd.date_range(start, periods=days, freq="1D", tz="UTC")
    level = 1e6 * (1 + np.arange(n_coins))[::-1]                       # K00 trades the most
    ntl = pd.DataFrame(level[None, :] * np.exp(rng.normal(0, 0.3, (days, n_coins))), index=didx, columns=coins)
    ntl = ntl.mask(gone.groupby(idx.floor("1D")).all())              # days without any data
    daily = c.groupby(idx.floor("1D")).last()
    return bars.Market(bars.Bars(c, idx), bars.Bars(daily, didx, ntl=ntl), didx[0], didx[-1] + pd.Timedelta("1D"))
