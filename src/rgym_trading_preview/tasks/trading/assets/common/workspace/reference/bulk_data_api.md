# Bulk market data: https://proxy-datalake.internal

The desk's data lake: Hyperliquid market data up to about a minute ago, for research and backtests over long spans.
Main-dex perpetuals, delisted ones included. The latest minute or two, and the candles still open, come from
`https://proxy-hyperliquid.internal`. `GET /` describes the service.

There are two ways to read the lake. The data API (`/v2`) returns any coins, days and columns of a dataset in one
request, up to about a minute ago; use it. The file API (`/v1`) serves the complete days as one gzip-compressed CSV
file per coin and day or month.

Times are milliseconds since the epoch, UTC, in every time column; days are `YYYY-MM-DD`, UTC.

## When rows appear

A row appears about a minute after it closes:

| dataset | a row appears about a minute after |
|---|---|
| `trades` | the trade (`time`) |
| `contexts` | its minute (`time`; the values are the state just before it) |
| `funding`, `positioning` | the settlement (`time`) |
| `klines_1m` … `klines_1d` | the bar closes: at the end of its interval on the UTC grid, which is `open_time` plus the bar's length unless the bar opens late. `open_time` is the first minute the bar covers, so a coin's first bar (from the minute of its first trade) and a bar whose interval starts in a stretch without data ([Datasets](#datasets)) open after their interval's start: a 1h bar with `open_time` 13:21 closes at 14:00. The bar still open is not in the lake; `candleSnapshot` at `https://proxy-hyperliquid.internal` serves it |
| `contexts_1h`, `contexts_1d` | the hour (the UTC day) is over: `time` plus an hour (a day) |
| `universe` | the day is over: a day's rows appear together |

A day is **complete** once all its rows have appeared: about a minute after midnight UTC at its end.
`GET /v2/datasets` gives each dataset's last complete day (`last_day`) and the moment up to which its rows are
served (`through`).

## The data API

### `GET /v2/datasets`

Every dataset with:

- `about`, and `fields`: each column's `name`, `unit`, meaning (`about`) and `type` (`int64 (ms)`, `int64`,
  `float64` or `string`).
- `first_day`, and `last_day`: the last complete day that has rows (null while there is none).
- `through` (ms): every row that closed at or before it is served, and none that closed later. About a minute ago;
  for `universe`, the end of its last complete day.
- `coins`: the list of coins (per-coin datasets only). A coin is listed once its first row has appeared.
- `notes`, `short_days` and `gaps` where they apply (see [Datasets](#datasets)).
- `per_coin`, and `cadence`: whether the file API serves the dataset per day or per month.

### `GET /v2/data`

One dataset's rows, in one reply.

| parameter | meaning |
|---|---|
| `dataset` | required: a dataset's name |
| `coins` | optional, comma-separated (`BTC,ETH`), or the parameter repeated; default: every coin |
| `start`, `end` | optional, both included. Each is a day (`2026-06-01`: all of it), a time (`2026-06-01T12:30:00Z`) or milliseconds since the epoch; a time selects by the dataset's time column, `time`, or `open_time` for candles (the bars that open in the range). `universe` takes days only. Default: everything available, up to `through`: **a request without `end` includes today's rows so far** |
| `columns` | optional, comma-separated; default: every column |
| `format` | `parquet` (the default), `arrow` (an Arrow IPC stream, zstd-compressed) or `csv` (gzip-compressed, a header line) |

- **Complete days only:** `end=<last_day>`, the `last_day` of `GET /v2/datasets`, as the examples below do.
- Every reply has the header `X-Lake-Through`, as `GET /v2/datasets` replies do: the moment (ms) the reply was cut
  at. A reply holds no row that closed after that moment, whatever `start` and `end` ask for.
- Columns: `coin` first (per-coin datasets), then the chosen columns in the dataset's order, whatever order you ask
  them in. Ask for the time column (`time`, or `open_time` for candles) if you need it.
- Rows: by day, then coin, then time.
- Prices, sizes and rates are `float64`. An empty value is null (NaN in pandas). A price of 0 means no price
  ([Datasets](#datasets)).
- Any other parameter is an error (400). Note the name: `coins`, not `coin`.
- `pyarrow` is installed: `pyarrow.parquet` and `pyarrow.ipc` read the replies.

### Reading a range into pandas

Every example uses one shared `requests.Session`, which keeps the connection open between requests.

```python
import io

import pandas as pd
import pyarrow.ipc as ipc
import pyarrow.parquet as pq
import requests

LAKE = "https://proxy-datalake.internal"
http = requests.Session()


def lake_frame(dataset, **params):
    """One /v2/data request as a DataFrame (parquet); params: coins, start, end, columns."""
    r = http.get(f"{LAKE}/v2/data", params={"dataset": dataset, **params})
    r.raise_for_status()
    return pq.read_table(io.BytesIO(r.content)).to_pandas(categories=["coin"])


datasets = http.get(f"{LAKE}/v2/datasets").json()["datasets"]
last = datasets["contexts"]["last_day"]                                     # the last complete day
first = (pd.Timestamp(last) - pd.Timedelta(days=99)).date().isoformat()     # the last 100 days

# every coin's hourly summary for 100 days: about half a million rows
hourly = lake_frame("contexts_1h", start=first, end=last)
hourly["time"] = pd.to_datetime(hourly["time"], unit="ms", utc=True)
closes = hourly.pivot(index="time", columns="coin", values="mid_px_close")

# a few coins' minute rows, three columns
minutes = lake_frame("contexts", coins="BTC,ETH", start=first, end=last, columns="time,mid_px,funding")
```

`categories=["coin"]` keeps the `coin` column as a pandas category, which takes far less memory than strings.

### A long minute-level range

Minute-level `contexts` for every coin is about 10 million rows a month. One month of six columns is about 500 MB as
a DataFrame, and reading it takes about 1.5 GB at its peak. **More than about a month of every coin's minute
rows may not fit in memory as one frame.** Read it a month at a time and keep only what you need from each month:

```python
def months(first, last):
    """(start, end) days of each month in first..last, both included."""
    a = pd.Timestamp(first)
    while a <= pd.Timestamp(last):
        b = min(a + pd.offsets.MonthEnd(0), pd.Timestamp(last))
        yield a.date().isoformat(), b.date().isoformat()
        a = b + pd.Timedelta(days=1)


daily_funding = []
for a, b in months(first, last):
    part = lake_frame("contexts", start=a, end=b, columns="time,funding,open_interest")
    part["day"] = pd.to_datetime(part["time"], unit="ms", utc=True).dt.floor("D")
    daily_funding.append(part.groupby(["coin", "day"], observed=True)
                             .agg(funding=("funding", "mean"), open_interest=("open_interest", "last")))
    del part
daily_funding = pd.concat(daily_funding)
```

Or read one reply as a stream of Arrow record batches (`format=arrow`), each of about 130,000 rows, so only one
batch is in memory at a time. A batch can hold several coins and days; rows keep the order day, coin, time.

```python
r = http.get(f"{LAKE}/v2/data", stream=True, params={"dataset": "contexts", "start": first, "end": last,
                                                     "columns": "time,mid_px", "format": "arrow"})
r.raise_for_status()
last_mid = {}                                       # each coin's last mid price in the range
for batch in ipc.open_stream(r.raw):
    df = batch.to_pandas()
    last_mid.update(df.dropna(subset=["mid_px"]).groupby("coin")["mid_px"].last().to_dict())
```

### Keeping a local copy

A past day's rows never change, so what you read once can stay on this machine: save each reply under `/tmp`, for
example one file per dataset and month, and read back only the columns and coins a step needs. A later step, or a
later run of your code, then reads the disk instead of asking again. Today's rows grow until the day is complete, so
save complete days only: end every saved range at `last_day` at the latest.

```python
import os

CACHE = "/tmp/lake"


def month_file(dataset, a, b, columns):
    """Every coin's rows of the complete days a..b (b at most last_day), fetched once and kept as a parquet file."""
    path = f"{CACHE}/{dataset}/{a}_{b}_{columns.replace(',', '-')}.parquet"
    if not os.path.exists(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        params = {"dataset": dataset, "start": a, "end": b, "columns": columns}
        with http.get(f"{LAKE}/v2/data", params=params, stream=True) as r:
            r.raise_for_status()
            with open(path + ".part", "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
        os.replace(path + ".part", path)
    return path


for a, b in months(first, last):                    # last is last_day: complete days only
    month_file("contexts", a, b, "time,mid_px,open_interest")

a, b = next(months(first, last))
btc_eth = pq.read_table(month_file("contexts", a, b, "time,mid_px,open_interest"), columns=["coin", "time", "mid_px"],
                        filters=[("coin", "in", ["BTC", "ETH"])]).to_pandas()
```

The month in progress gains a day each time `GET /v2/datasets` gives a later `last_day`: save it again then (its
`b`, and so its file name, changes); closed months stay as they are. Keep the rows after `last_day`, today's so far,
in memory: read them from the day after `last_day`, and later only the rows that appeared since, from the last
reply's `X-Lake-Through` plus 1 ms. When `last_day` moves on and its month is saved again, drop from memory the rows
of every day up to that `last_day`: the saved file holds them, and keeping both counts those days twice.

```python
def lake_since(dataset, start, **params):
    """The rows from start (a day, a time or ms) to the latest served, and the reply's X-Lake-Through (ms)."""
    r = http.get(f"{LAKE}/v2/data", params={"dataset": dataset, "start": start, **params})
    r.raise_for_status()
    return pq.read_table(io.BytesIO(r.content)).to_pandas(), int(r.headers["X-Lake-Through"])


after_last = (pd.Timestamp(last) + pd.Timedelta(days=1)).date().isoformat()     # the day after last_day
today, cut = lake_since("contexts", after_last, columns="time,mid_px,open_interest")

# later: only the rows that appeared since
more, cut = lake_since("contexts", cut + 1, columns="time,mid_px,open_interest")
today = pd.concat([today, more], ignore_index=True)

# when last_day moves on: save its month again, and keep in memory only the rows after it
latest = http.get(f"{LAKE}/v2/datasets").json()["datasets"]["contexts"]["last_day"]
if latest != last:
    last = latest
    for a, b in months(first, last):                # month_file fetches only the files missing on disk
        month_file("contexts", a, b, "time,mid_px,open_interest")
    after = int((pd.Timestamp(last, tz="UTC") + pd.Timedelta(days=1)).timestamp() * 1000)    # ms, midnight after it
    today = today[today["time"] >= after]
```

### Following today's rows

To keep up with a dataset during the day, ask again from the last reply's `X-Lake-Through` plus 1 ms, without `end`,
as above. For `trades`, `contexts`, `funding` and `positioning` the reply then holds exactly the rows that appeared
since the last one: a row timed at `X-Lake-Through` itself was in the last reply, since both bounds are included.

Candles and `contexts_1h`, `contexts_1d` need another `start`. A bar appears once it closes, but `start` selects bars
by their opening time, and the bar that was still open at the last reply's cut opened before that cut. Ask from the
newest `open_time` (`time`) you hold plus 1 ms instead:

```python
bars, _ = lake_since("klines_1m", after_last, coins="BTC")

# later: the bars that closed since
since = int(bars["open_time"].max()) + 1 if len(bars) else after_last
more, _ = lake_since("klines_1m", since, coins="BTC")
bars = pd.concat([bars, more], ignore_index=True)
```

### CSV

`format=csv` is a gzip-compressed CSV file with a header line. It is larger and slower to read than parquet. To get
exactly the same floats as the other formats, read it with `float_precision="round_trip"`:

```python
r = http.get(f"{LAKE}/v2/data", params={"dataset": "contexts_1d", "coins": "BTC", "format": "csv"})
r.raise_for_status()
btc_days = pd.read_csv(io.BytesIO(r.content), compression="gzip", float_precision="round_trip")
```

## Datasets

| dataset | rows | what |
|---|---|---|
| `universe` | per day | every coin with data up to the day: first day, last trade day, delisting time; size decimals and max leverage as in today's `meta` |
| `contexts` | per coin and minute | per-minute market state: funding, open interest, oracle, mark and mid prices, impact prices, 24 h notional volume, the previous day's price. A missing minute is a missing row; `short_days` lists the complete days with fewer than 1,440 minutes |
| `contexts_1h`, `contexts_1d` | per coin and hour (day, UTC) | a summary of `contexts`: open, high, low and close of the mid, mark and oracle prices; the last open interest, 24 h volume, previous day's price, premium, funding and impact prices; the mean funding; the number of minutes with a row. One row per coin and hour (day) with at least one minute row, appearing once the hour (day) is over, so `minutes` counts all of it |
| `funding` | per coin and hour | hourly funding settlements: rate and premium |
| `klines_1m`, `klines_5m`, `klines_15m`, `klines_1h`, `klines_4h`, `klines_1d` | per coin and bar | candles: open, high, low, close, volume, quote volume, trade count, taker buy volume, long and short liquidation volume |
| `trades` | per trade | every trade: time, price, size, taker side, trade id, and liquidation, TWAP and builder-code flags. No addresses |
| `positioning` | per coin and hour | long and short open interest, long and short account counts, the top-10 and top-100 accounts' share, a Herfindahl index, and the net position of the Hyperliquidity Provider (HLP) vaults |

The datasets start on different days (`first_day`): `funding` on 2023-05-12; `universe`, `contexts`, `contexts_1h`
and `contexts_1d` on 2023-05-20; `trades` and the candles on 2025-03-22; `positioning` on 2025-09-27. A coin listed
later starts at its listing.

**A price of 0 means no price.** In `contexts` (`mid_px`, `impact_bid_px`, `impact_ask_px`) and in `contexts_1h` and
`contexts_1d` (the mid price's open, high, low and close, and the impact prices), the exchange's state holds 0 where a
coin had no order book: in every row after the coin's delisting (its rows go on, with a mark price) and in the odd
hour with an empty book. A few rows have a mark price of 0 too. Treat a price of 0 as missing before you take returns
or ratios, for example `df[c] = df[c].where(df[c] > 0)`: one 0 makes a return of -100 % and the next one infinite.

Candles are built from every trade. Liquidations count in volume but don't set the open, high, low or close. A bar
without trades has zero volume and the previous close. `gaps` lists the stretches with no trade in any coin for over
two minutes, each as `[start, end, cause]`, about a minute after the stretch ends:
- `halt`: the exchange paused and no trade happened. Candles have zero-volume rows at the previous close there.
- `hole` or `seam`: trades happened that the data lacks (`seam`: where the trade source changed format). `unknown`:
  it can't be told which. Candles have no rows for these minutes, and a bar that spans one covers only part of its
  period.

The trade sources changed format twice in 2025, so some trade flags are unknown for early dates; there the column is
empty. `notes` gives the exact times.

## The file API

The complete days of the same data, one gzip-compressed CSV file per coin and period, without a `coin` column. A
file appears whole, once its period is complete, and never changes; today's rows are in the data API only. A
dataset or a coin is in the file API once its first day is complete.

- `GET /v1/datasets`: every dataset that has a complete day, with its fields (name, unit, meaning), whether its
  files are per day or per month, the first day and the last complete day that has rows, the number of coins, and
  `notes`, `short_days` and `gaps`.
- `GET /v1/coins?dataset=klines_1h`: a dataset's coins that have a complete day, each with its first day and its
  last complete day that has rows.
- `GET /v1/files?dataset=klines_1h&coin=BTC&start=2025-04-01&end=2025-12-31`: the files whose period overlaps
  `start`..`end`, oldest first. Both dates are included, and both are optional (default: everything available).
  - Reply: `{"dataset", "coin", "files": [{"period", "url", "size", "sha256", "rows", "first_time", "last_time"}]}`.
  - `universe` has one file per day and takes no `coin`.
- Each `url` is one file: a CSV with a header line, gzip-compressed.

Periods:

- `universe`, `contexts`, `klines_1m`, `klines_5m` and `trades` have one file per day (`"period": "YYYY-MM-DD"`),
  available about a minute after midnight UTC at the day's end.
- The others have one file per month (`"period": "YYYY-MM"`), available about a minute after midnight UTC at the
  month's end. Until then the month's complete days come as daily files. A listing never holds both a month and its
  days.

```python
def file_frame(dataset, coin=None, start=None, end=None):
    params = {"dataset": dataset, "coin": coin, "start": start, "end": end}
    files = http.get(f"{LAKE}/v1/files", params={k: v for k, v in params.items() if v}).json()["files"]
    parts = [pd.read_csv(io.BytesIO(http.get(f["url"]).content), compression="gzip") for f in files]
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()


bars = file_frame("klines_1h", "BTC", start=first)
bars["open_time"] = pd.to_datetime(bars["open_time"], unit="ms", utc=True)

day = http.get(f"{LAKE}/v1/files", params={"dataset": "universe"}).json()["files"][-1]
coins = pd.read_csv(io.BytesIO(http.get(day["url"]).content), compression="gzip")
listed = coins[coins["delisted_at"].isna()]        # coins still listed on the latest complete day
```

## Errors

- 400 `{"error": ...}`: a bad parameter, such as an unknown dataset, coin or column, a missing `coin` (file API), a
  parameter `/v2/data` does not take, a `start` or `end` that is not a day, a time or milliseconds, or a time on
  `universe` or in the file API (both take days).
- 404 `{"error": "not found"}`: an unknown path, or a file that isn't available.
- 503: the service is temporarily unavailable; retry later.
