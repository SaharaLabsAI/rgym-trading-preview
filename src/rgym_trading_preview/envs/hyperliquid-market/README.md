# trading/hyperliquid-market

An environment that serves Hyperliquid's recorded market to a run, on three hosts:

| host | service | code |
|---|---|---|
| `proxy-hyperliquid.internal` | Hyperliquid's info API, `POST /info`, for the main-dex perpetuals and HYPE spot | `market_env.py`, `hl_info.py`, `recover.py` |
| `proxy-papertrade.internal` | a paper exchange: one account per agent, REST under `/v1`, orders filled against this market | `hl_paper.py`, `hl_paper_api.py` |
| `proxy-datalake.internal` | a data lake of bulk market data, history included: `GET /v2` (any coins, days or times and columns of a dataset in one reply) and `GET /v1` (one csv.gz file per coin and period, for complete days) | `hl_lakestore.py`, `hl_lake.py` |

`hl_store.py` reads and writes the market data's file format. Every answer is a function of the data, the request
and the run's time: nothing is visible before its own time.

- **Span:** a run's window must lie inside 2026-01-01T00:00:00Z to 2026-11-15T00:00:00Z. The order books start on
  2025-12-31, so that a run that starts on 2026-01-01 can look back a day. The data also holds 2026-11-15, which a
  later build may still change. No window includes that day; a run that ends at the span's end reads its first instant
  for the grade.
- **Data:** two entries, `world` (the market data, mounted at `/data/world`) and `lake` (mounted at `/data/lake`),
  the artifacts `hyperliquid-market-20251227-20261115-v1` (286.2 GB, 8,443 files) and
  `hyperliquid-lake-20230512-20261115-v1` (29.3 GB, 11,033 files), from the Hugging Face dataset
  `SaharaAI-ML/rgym-hyperliquid`. A run fetches only the days it needs (`fetch` in `env.yaml`).
- **Image:** its own, `rgym-world-trading-hyperliquid-market`, built from `Dockerfile` and `requirements.txt`:
  rgym's core image plus pinned pyarrow (the data lake) and orjson (faster reading of the market data's rows). The
  build runs `licences.py`, which copies the licence texts of every package pip installs there to
  `/usr/share/licenses/<package>/`.
- **The agent's notes** for the three services are the task's reference notes,
  `tasks/trading/assets/common/workspace/reference/{hyperliquid_api,paper_exchange_api,bulk_data_api}.md`.

## The market data

One pair of files per stream and UTC day: `<stream>/<YYYYMMDD>.jsonl.zst` (one zstd frame per key, JSON lines;
`zstdcat` prints it) and `<stream>/<YYYYMMDD>.idx.json` (`{key: [offset, length, rows, t_first, t_last]}`). A reader
seeks one key and decompresses one frame, so a month is served without loading it.

| stream | key | rows |
|---|---|---|
| `book/` | `COIN/HH` | `{coin, time, levels}`: the API's `l2Book` reply, 20 levels a side, as Hyperliquid recorded it |
| `mids/` | `HH` | per coin `{coin, time: […], mid: […]}`: (best bid + best ask) / 2, exact decimal |
| `trades/` | `COIN/HH` | `{coin, side, px, sz, time, hash, tid}`: the taker's fill of each trade, in block order |
| `candles_1m/` | `COIN` | the API's 1-minute candle; a minute without trades repeats the previous close with `n: 0` |
| `ctx/` | `HH` | per minute per coin: `funding, openInterest, prevDayPx, dayNtlVlm, premium, oraclePx, markPx, midPx, impactPxs` and `dayBaseVlm` |
| `marks/` | `COIN/HH` | `{time, oracle, mark}` at each of Hyperliquid's price updates (about every 3 seconds) where either changed |
| `marks_t/`, `mids_t/`, `ctx_t/` | `HH:MM` | the same marks, mids and contexts laid out by minute, for requests about every coin at one moment |
| `trade_users/` | `COIN/HH` | `{time, tid, users: [buyer, seller]}`, one per trade |
| `user_fills/`, `user_funding/`, `user_ledger/` | address shard | every account's fills, hourly funding and ledger updates, as the API's `user*` replies |
| `api/candles_1h`, `api/candles_4h`, `api/candles_1d`, `api/funding` | `COIN` | the API's own replies, as returned when the data was built: daily candles from the coin's first trading day, 4-hour ones from between March and July 2024 for most coins listed by then, funding from its listing |
| `api/candles_1h_rebuilt`, `api/candles_15m_rebuilt`, `api/candles_5m_rebuilt` | `COIN` | the older candles of those intervals, built from the trades: they end where the 1-minute candles start (`build.json` names them under `candles.prefix`) |

Beside them: `meta.json` and `spot_meta.json` (the API's `meta` and the HYPE/USDC part of `spotMeta`), `coins.json`
(per coin: its spans and its meta entry), `delistings.json` (settlement time and price), `build.json` (the build's
parameters and counts) and `README.txt`.

**What a run is given.** The 1-minute candles from their first day to the window's last day; the books, mids, trades,
contexts and marks from the day before the window to the day that holds its end; the four account streams
(`trade_users/`, `user_fills/`, `user_funding/`, `user_ledger/`) from 7 days before the window, only when the run
asks for them. The environment and the grader read no day outside what the run was given, and a request at a time
past those days is refused with HTTP 503, never answered as a day on which nothing happened: any request past the
last day of books and contexts, and a request for candles or for other accounts' rows past the last day of those.

## The info API (`proxy-hyperliquid.internal`)

| `/info` type | answer at the run's time |
|---|---|
| `meta`, `metaAndAssetCtxs` | the universe restricted to the coins with a context now; `isDelisted` as of now; the latest minute's contexts, the latest mark and oracle prices and the latest book's mid. A delisted coin's mid, premium and impact prices are null, as the API's |
| `allMids` | per listed coin, the latest book's mid, else the context's `midPx`; delisted coins left out |
| `l2Book` | the latest snapshot, with its own `time`; `nSigFigs` and `mantissa` group the 20 levels. A book more than 2 hours old is not served: the answer is `null` |
| `candleSnapshot` (1m to 1M) | closed 1h, 4h and 1d bars as the API returned them; other closed bars from the 1-minute candles, and before those start from the older candles above; the open bar from the candles and trades so far; the most recent 5,000 bars at most, as the API. 1h and 2h bars reach back to 2025-03-22, 1m and 3m bars to the first day of the 1-minute candles |
| `recentTrades` | the last 10 trades, newest first; with `users` = `[buyer, seller]` only when the run has other accounts' rows |
| `fundingHistory` | rows from `startTime` to the earlier of `endTime` and now, 500 at most; from the coin's listing |
| `predictedFundings` | Hyperliquid's own leg only: the context's `funding`, for the next hour |
| `perpDexs` | the main dex only |
| `spotMeta`, `spotMetaAndAssetCtxs` | HYPE/USDC and its tokens; the context from its trades |
| `userFills`, `userFillsByTime`, `userTwapSliceFills`, `userFunding`, `userNonFundingLedgerUpdates` | when the run has other accounts' rows: any address, from 7 days before the window. Otherwise an empty list |
| other user types (`clearinghouseState`, `openOrders`, …) | an empty account: the paper account is the paper exchange's |
| anything else | HTTP 422 `Failed to deserialize the JSON body into the target type` |

`GET /` describes the service, with a field `accounts` that says whether other accounts' rows are served. `/exchange`
gets Hyperliquid's answer for a wallet with no account; `/ws` and other paths answer 404. The rate limit is 12,000
weight a minute per agent, ten times the live API's, then 429.

**Where it differs from the live API, by construction:** contexts move once a minute; books move at the recording's
cadence, with its pauses; `nSigFigs` groups 20 levels only; `predictedFundings` has no other venues; 1M bars are 30
days aligned on the epoch (unverified); `exchangeStatus` is a guess.

## The paper exchange (`proxy-papertrade.internal`)

One account per agent, a REST API under `/v1`; `GET /` on that host lists it with the rules. The account's settings
are `config.paper` in `env.yaml`: 50,000 USDC to start, a taker fee of 0.045 % and a maker fee of 0.015 %, a gross
cap of 3, a stale-book limit of 30 seconds, a minimum order of 10 USDC.

- An order that takes liquidity walks the latest book, remembering the depth it already took from that snapshot. A
  market order takes liquidity up to 10 % from the mark price; the rest is cancelled.
- When the book is more than 30 seconds old, such an order fills at the minute's impact bid or ask instead.
- Resting orders fill from the market's trades: through the limit price by up to the trade's size, or once the queue
  ahead of them has traded.
- Triggers fire on the mark price, at each of its updates.
- Hyperliquid's order types: stops and take-profits, linked to an order or to the whole position; trailing stops on
  the mark; TWAP in 30-second slices; modify (a new order id).
- Funding is paid each hour on Hyperliquid's own settlements and the oracle price.
- Hyperliquid's margin: a leverage and a margin mode per coin (`POST /v1/leverage`; 20 times cross, or the coin's
  maximum if lower, until set), the initial margin of each order that adds exposure, isolated margin added or removed
  (`POST /v1/margin`), the margin tiers of `meta`.
- Liquidation at the maintenance margin, for the cross positions together and for each isolated position.
- A delisted coin's orders are cancelled and its position closed at the settlement price, with no fee.
- The gross cap: the gross notional of all positions may not pass 3 times the account value. It is the account's
  cap, not Hyperliquid's.

**The account is its journal:** `state/hyperliquid-market/<agent>/journal.jsonl` (every action with its time,
written before the answer) and `rules.json`. The engine is deterministic: a restart replays the journal, and the
task's grader replays it with byte copies of `hl_paper.py`, `hl_info.py` and `hl_store.py`.

## The data lake (`proxy-datalake.internal`)

Bulk market data for research, from the `lake` entry, one Parquet file per dataset and UTC day:

```
store.json                      every dataset: about, cadence, per_coin, fields (with each field's type)
catalogs/<END>.json             per dataset its coins, notes, short days, gaps and day files before END
<dataset>/<YYYY-MM-DD>.parquet  one file per dataset and day, every coin; rows by coin, then time; zstd
```

- **Datasets:** `universe` (the coins of each day, delisted ones included), `contexts` (per minute), `contexts_1h`
  and `contexts_1d` (their hourly and daily summaries), `funding`, `klines_1m` to `klines_1d`, `trades` (every taker
  fill, no addresses) and `positioning` (hourly: long and short size, account counts, concentration). Main-dex
  perpetuals only.
- **First days:** `funding` 2023-05-12; `universe`, `contexts`, `contexts_1h` and `contexts_1d` 2023-05-20; `trades`
  and the candles 2025-03-22; `positioning` 2025-09-27.
- **When a row appears:** one minute after it closes. A trade, a minute of `contexts`, a funding settlement and a
  `positioning` row: one minute after its time. A candle and an hourly or daily summary: one minute after its interval
  ends. A day's `universe`: one minute after the day ends. So a day is complete at 00:01 UTC on the next day. Coins,
  datasets, gaps and short days are listed by the same rule: none is shown before the row, or the day, that makes it
  known.
- **What a reply was cut at:** `through` in `/v2/datasets` and the header `X-Lake-Through` on every `/v2` reply give the
  time (ms) up to which rows are served. `last_day` is the last complete day. The `/v1` files hold complete days only.
- **Routes:** `GET /v2/datasets`; `GET /v2/data?dataset=&coins=&start=&end=&columns=&format=`, streamed as Parquet
  (the default), Arrow IPC or gzip CSV, with `start` and `end` as days, times or milliseconds, both included; and the
  file routes `GET /v1/datasets`, `/v1/coins?dataset=`,
  `/v1/files?dataset=&coin=&start=&end=` and `/v1/files/<dataset>/[<coin>/]<period>.csv.gz`. A file of the `/v1`
  routes is generated the first time it is asked for and kept in a temporary folder while the service runs, so it
  takes disk in the environment's container.

## Data, source and licence

The rows are read from Hyperliquid's public S3 buckets (`hyperliquid-archive`, `hl-mainnet-node-data`) and its
public info API; Hyperliquid states no licence for them. Some minute order books and the fills of blocks missing from
Hyperliquid's fills archive come from Hydromancer Reservoir (reservoir.hydromancer.xyz), CC BY 4.0,
https://creativecommons.org/licenses/by/4.0/ ; the dataset card says what was changed. The card of
`SaharaAI-ML/rgym-hyperliquid` (`datasets/cards/rgym-hyperliquid.md`) gives the details.

## Known limits

- Order books are snapshots of 20 levels a side, 0.5 to 5.4 seconds apart; the recording pauses for a few minutes
  now and then.
- Most context fields move once a minute.
- HIP-3 markets and outcome markets are absent; spot is HYPE/USDC alone.
- Other accounts' history is served only when a run downloads those rows.
- A run's window ends at the span's end, 2026-11-15T00:00:00Z, at the latest.
