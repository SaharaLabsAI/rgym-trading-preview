"""The slow blend: weekly weights over the 30 most traded coins from two slow signals, trend and momentum across
coins, scaled to a fixed expected volatility.

Conventions:
- a decision is the close of a Sunday 23:00 UTC hourly bar (`market.decisions()`); its weights are held from Monday
  00:00 until the next decision;
- a decision reads daily bars through Sunday; its universe is the one ranked at that decision (`market.universe`);
- a sleeve is a frame of unscaled weights at the decisions (index: the decision bars, columns: `market.coins`); a
  sleeve row with fewer than 10 non-zero positions is flat that week;
- the blend scales every sleeve that is not flat to the same expected volatility, averages them coin by coin over
  those sleeves, scales the result to an expected volatility of 10 % a year and caps its gross at 2. The scaling is
  redone at every decision from that decision's weights.

    weights(market)      # index: the decision bars, columns: market.coins, fractions of the capital
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

UNIVERSE = 30                          # coins in the universe
LOOKBACKS = (7, 14, 21, 28)            # trend and momentum lookbacks, days
VOL_DAYS = 30                          # the trend sleeve's volatility: 30 daily returns
EV_DAYS, EV_MIN = 60, 30               # expected volatility: the last 60 days, at least 30
YEAR = 365
MIN_POSITIONS = 10                     # a sleeve with fewer positions is flat
Q, MIN_SCORED = 0.2, 10                # quintiles, and the coins with a score they need
TARGET, CAP = 0.10, 2.0                # the blend's expected volatility and its gross cap


def _daily_at(m, daily: pd.DataFrame, at: pd.DatetimeIndex) -> pd.DataFrame:
    """A daily table (value known at the day's end) on decision rows: the row of each decision's own day."""
    return daily.reindex(index=at.floor("1D"), columns=m.coins).set_axis(at)


def _flat_below(w: pd.DataFrame, k: int = MIN_POSITIONS) -> pd.DataFrame:
    """Rows with fewer than k non-zero positions set to zero."""
    return w.where((w != 0).sum(axis=1) >= k, 0.0, axis=0)


def _mean_strict(frames: list[pd.DataFrame]) -> pd.DataFrame:
    """The element-wise mean that needs every frame's value (NaN where any is missing)."""
    return sum(frames) / len(frames)


def _quintile_book(score: pd.DataFrame, uni: pd.DataFrame) -> pd.DataFrame:
    """Long the top quintile of the scores and short the bottom one, over the universe's coins that have a score:
    equal weights, +0.5 and -0.5 a side; flat with fewer than MIN_SCORED scored coins."""
    s = score.where(uni)
    r = s.rank(axis=1, pct=True)
    lw, sw = (r > 1 - Q).astype(float), (r <= Q).astype(float)
    ok = s.notna().sum(axis=1) >= MIN_SCORED
    lw = lw.div(lw.sum(axis=1).replace(0, np.nan), axis=0)
    sw = sw.div(sw.sum(axis=1).replace(0, np.nan), axis=0)
    return (0.5 * lw - 0.5 * sw).where(ok, 0.0, axis=0).fillna(0.0)


def trend_sleeve(m, at: pd.DatetimeIndex, uni: pd.DataFrame) -> pd.DataFrame:
    """The mean over the lookbacks of the sign of the coin's own return, over its 30-day volatility, divided by the
    sum of 1/volatility over the universe's coins that have both."""
    c = m.d1.c.reindex(columns=m.coins)
    sig = _mean_strict([np.sign(c / c.shift(lb) - 1) for lb in LOOKBACKS])
    vol = m.daily_returns().reindex(columns=m.coins).rolling(VOL_DAYS, min_periods=VOL_DAYS).std()
    sig, vol = _daily_at(m, sig, at), _daily_at(m, vol, at)
    inv = (1 / vol).where(uni & sig.notna() & vol.notna() & (vol > 0))
    w = (sig * inv).div(inv.sum(axis=1), axis=0).fillna(0.0)
    return _flat_below(w)


def momentum_sleeve(m, at: pd.DatetimeIndex, uni: pd.DataFrame) -> pd.DataFrame:
    """Per lookback the coin's percentile rank among the universe on its past return, averaged over the lookbacks;
    long the top quintile, short the bottom one."""
    c = m.d1.c.reindex(columns=m.coins)
    ranks = [_daily_at(m, c / c.shift(lb) - 1, at).where(uni).rank(axis=1, pct=True) for lb in LOOKBACKS]
    return _flat_below(_quintile_book(_mean_strict(ranks), uni))


def expected_vol(m, weights: pd.DataFrame) -> pd.Series:
    """Per row (a decision bar), the standard deviation over the last 60 days through the row's day (at least 30
    days with data) of the daily return the row's fixed weights would have earned, times the square root of 365; a
    missing daily return counts as zero. NaN with fewer than 30 days."""
    r_all = m.daily_returns()
    r = r_all.reindex(columns=weights.columns)
    R = np.nan_to_num(r.to_numpy())
    has = r_all.notna().any(axis=1).to_numpy()            # days inside the data (the first day has no return)
    pos = r.index.get_indexer(weights.index.floor("1D"))
    W = weights.fillna(0.0).to_numpy()
    out = np.full(len(W), np.nan)
    for k, j in enumerate(pos):
        if j < 0:
            continue
        lo = max(0, j - EV_DAYS + 1)
        days = R[lo:j + 1][has[lo:j + 1]]
        if len(days) >= EV_MIN:
            out[k] = (days @ W[k]).std(ddof=1) * math.sqrt(YEAR)
    return pd.Series(out, index=weights.index)


def combine(m, sleeves: list[pd.DataFrame], target: float = TARGET, cap: float = CAP) -> pd.DataFrame:
    """At every row: each sleeve that is not flat (and has an expected volatility above zero) is scaled to an
    expected volatility of 1; they are averaged coin by coin over those sleeves (a flat sleeve adds nothing and is
    not counted); the average is scaled to `target`; its sum of absolute weights is capped at `cap`. All sleeves
    flat: a flat row."""
    idx, cols = sleeves[0].index, list(m.coins)
    total = pd.DataFrame(0.0, index=idx, columns=cols)
    live_n = pd.Series(0, index=idx)
    for s in sleeves:
        s = s.reindex(index=idx, columns=cols).fillna(0.0)
        ev = expected_vol(m, s)
        live = (s != 0).any(axis=1) & (ev > 0)
        total += s.div(ev.where(live), axis=0).fillna(0.0)
        live_n += live.astype(int)
    blend = total.div(live_n.where(live_n > 0), axis=0).fillna(0.0)
    ev = expected_vol(m, blend)
    out = blend.mul((target / ev).where(ev > 0), axis=0).fillna(0.0)
    gross = out.abs().sum(axis=1)
    return out.mul((cap / gross).where(gross > cap, 1.0), axis=0)


def weights(m) -> pd.DataFrame:
    """The rule's weights at every decision of the market (fractions of the capital)."""
    at = m.decisions()
    uni = m.universe(UNIVERSE).reindex(columns=m.coins, fill_value=False)
    return combine(m, [trend_sleeve(m, at, uni), momentum_sleeve(m, at, uni)])
