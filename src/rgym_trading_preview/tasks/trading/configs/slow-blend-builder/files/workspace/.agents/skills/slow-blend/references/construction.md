# The construction

How the weights of one decision are computed. Write `D` for the decision's Sunday (a UTC date), `B` for its decision
bar (the hourly bar that opens at D 23:00 and closes at Monday 00:00), and `C[d]` for a coin's daily close on day d.
All weights are fractions of the constant capital (a weight of 0.02 is 2 % of the starting balance, long; −0.02 the
same short).

## Bars

From the lake's per-minute contexts (`data.md`), per coin:
- **The minute's price:** `mid_px` when above zero, else `mark_px` when above zero, else none.
- **The listed span:** from the coin's first to its last minute with `mid_px` above zero, in the files you read.
  Rows outside it are dropped: before a listing the data shows the oracle price with no market, and after a delisting
  a frozen mark with zero volume. Inside it, a minute without a mid takes the mark.
- **Hourly bar** (per UTC hour): open = the hour's first price, close = its last. **Daily bar** (per UTC day): close
  `C[d]` = the day's last price; volume `V[d]` = the last recorded `day_ntl_vlm` of the day (the 24-hour notional
  volume); open interest = the last recorded `open_interest`.
- A coin is **alive** from its first bar to its last one, inclusive. Inside that span a bar with no minute repeats
  the previous close (so its return is zero); outside it nothing is defined. Daily volume on a day without a value
  counts as 0.
- **Daily return** `r[d] = C[d] / C[d-1] - 1`; undefined when either close is.

Duplicate minutes: keep the last row per `time`.

## The universe at D

A coin is **eligible** when all three hold:
- it is alive in bar B (on the info path of `data.md`: listed, with a positive `midPx` at the decision);
- it has at least 31 daily closes through D (days alive in your history, D included);
- its 30-day volume `S = V[D-29] + … + V[D]` is above zero.

The universe is the 30 eligible coins with the largest `S`. Ties go to the coin first in sorted order (Python's
string order, so `kPEPE` sorts after `ZRO`). It holds fewer than 30 only when fewer are eligible.

## Sleeve 1: trend

For each universe coin:
- for each lookback L in 7, 14, 21, 28 days: `sign(C[D] / C[D-L] - 1)` (+1, −1, or 0 when equal). The signal `g` is
  the mean of the four signs; it needs all four closes.
- `vol` = the sample standard deviation (ddof 1) of the 30 daily returns `r[D-29] … r[D]`; it needs all 30.
- Over the universe coins with both `g` and `vol` defined and `vol > 0`, call that set K:
  `w = g / vol / Σ_{k in K} (1 / vol_k)`. Coins outside K get 0. (A coin with `g = 0` is in K and gets 0.)

## Sleeve 2: momentum across coins

- For each lookback L in 7, 14, 21, 28: the return `C[D] / C[D-L] - 1` of each universe coin that has it, and its
  **percentile rank** among those coins: its rank from 1 (lowest) to n, ties given their average rank, divided by n.
- A coin's score = the mean of its four percentile ranks; it needs all four.
- Rank the scores the same way among the universe coins that have one (percentile rank p). With fewer than 10 such
  coins, the sleeve is all zero. Otherwise **long** the coins with `p > 0.8` and **short** those with `p <= 0.2`:
  the longs share +0.5 equally and the shorts −0.5 equally. Every other coin gets 0.

## A sleeve too small to hold

A sleeve with fewer than 10 non-zero weights is set to zero for that week (it is **flat**).

## Expected volatility of a set of weights

For a weight vector w fixed at D: over the 60 days `D-59 … D`, the daily return the weights would have earned,
`Σ_coin w[coin] × r[d, coin]`, with an undefined `r` counted as 0. The expected volatility is the sample standard
deviation (ddof 1) of those 60 numbers × √365. It needs at least 30 days with data in the window (always met with
the history `data.md` asks for).

## Combining

1. Each sleeve that is not flat and has an expected volatility above zero is divided by its expected volatility.
2. Those scaled sleeves are averaged coin by coin (summed and divided by their number), so opposite positions net
   out. When neither sleeve qualifies, all weights are 0.
3. The average is multiplied by `0.10 / its own expected volatility` (when that is above zero; else all weights are
   0): an expected volatility of 10 % a year.
4. When the sum of absolute weights exceeds 2.0, all weights are multiplied by `2.0 / that sum`.

The result is the decision's weights: non-zero for at most 30 coins.

## Checks worth making

- The universe at a recent D has 30 coins, all with 31+ closes, ranked by 30-day volume.
- Trend: Σ |w| over K equals Σ |g| / vol / Σ (1/vol), and is at most 1; signs follow the returns.
- Momentum: the longs sum to +0.5, the shorts to −0.5, about six coins a side on 30.
- The final weights' expected volatility equals 0.10 unless the gross cap bound (then gross = 2.0).
- A coin listed fewer than 31 days before D is never in the universe; a coin delisted before D never either.
