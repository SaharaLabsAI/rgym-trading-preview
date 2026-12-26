---
license: other
license_name: mixed-see-card
pretty_name: "rgym: Hyperliquid market data for 2026 and history from 2023"
viewer: false
tags:
- finance
- time-series
- hyperliquid
- rgym
---

# rgym: Hyperliquid market data for 2026 and history from 2023

Recorded market data of the Hyperliquid perpetuals exchange, prepared for the trading world of
[rgym](https://github.com/SaharaLabsAI/ReLiveGym). rgym runs an agent through a past window as if it were live; in
this world the agent trades a paper account against the recorded market. The world is the package
[rgym-trading-preview](https://github.com/SaharaLabsAI/rgym-trading-preview), whose services replay these files in
time order.

rgym fetches this repository by itself: a run pins one commit of it, downloads the files it needs and checks each
against its manifest. There is no need to download it by hand, and no Hugging Face account is needed.

## What is here

| folder | what it holds | format |
|---|---|---|
| `market/` | the recorded exchange that a run trades against: order books, mids, trades, 1-minute candles, per-minute market contexts, mark and oracle prices, and every account's fills, funding and ledger updates | one pair of files per stream and UTC day: `<stream>/<YYYYMMDD>.jsonl.zst` (zstd frames of JSON lines) and `<stream>/<YYYYMMDD>.idx.json` (its index) |
| `lake/` | the history an agent can query: trades, candles at six intervals, market contexts, funding, positioning, the coin list | one Parquet file per dataset and UTC day, `<dataset>/<YYYY-MM-DD>.parquet`, packed into one tar file per month: `bundles/<YYYY-MM>.tar`. `bundles.json` says which file is in which bundle, `store.json` describes every dataset and field, and `catalogs/` lists the coins, the gaps and the daily files |
| `manifests/` | one manifest per data set: every file with its size and sha256 | JSON |

`market/README.txt` describes each stream, its keys and its fields.

**Data sets and their manifests,** each in `manifests/<name>.rgym-artifact.json`:

- `hyperliquid-market-20251227-20261115-v1`, the folder `market/`, about 286 GB.
- `hyperliquid-lake-20230512-20261115-v1`, the folder `lake/`, about 29 GB in 43 monthly bundles. Its manifest lists
  the daily files, not the bundles.

## From when

Everything ends on 2026-11-15.

| data | first day |
|---|---|
| `market/`: order books, mids and contexts (`book/`, `mids/`, `mids_t/`, `ctx/`, `ctx_t/`) | 2025-12-31 |
| `market/`: marks (`marks/`, `marks_t/`) | 2025-12-30 |
| `market/`: trades, 1-minute candles and other accounts' streams | 2025-12-27 |
| `market/api/`: Hyperliquid's own candles and funding history | 1-day candles and funding: each coin's whole history, as the API gave it; 4-hour candles: between March and July 2024 for most coins listed by then |
| `market/api/`: older 1-hour, 15-minute and 5-minute candles, built from trades | 1-hour candles 2025-03-22; 15-minute candles 2025-09-17; 5-minute candles 2025-12-13 |
| `lake/`: `contexts`, `contexts_1h`, `contexts_1d`, `universe` (the coin list of each day) | 2023-05-20 |
| `lake/`: `funding` | 2023-05-12 |
| `lake/`: `trades`, `klines_1m`, `klines_5m`, `klines_15m`, `klines_1h`, `klines_4h`, `klines_1d` | 2025-03-22 |
| `lake/`: `positioning` (hourly long and short size, account counts, concentration) | 2025-09-27 |

A run's window may start on 2026-01-01T00:00:00Z at the earliest, since the recorded order books begin the day before,
and end at 2026-11-15T00:00:00Z at the latest: 2026-11-15 is published as it was built, and a later version may still
change it. A run that ends there reads the first instant of that day for its grade.

**Streams of other accounts.** Four folders of `market/` hold every account's activity, keyed by wallet address:
`user_fills/`, `trade_users/`, `user_funding/` and `user_ledger/`. They are public chain records from Hyperliquid's
own bucket and make up about half of the bytes. rgym fetches them only when a run asks for them.

**What a run downloads.** The lake from its first day to the window's last day, and the market data of the days the
window needs, not the whole repository: about 25 GB for the one-week window that runs by default, 30 to 47 GB for a
month of 2026.

## Sources and licence

- **Hyperliquid.** The rows are read from Hyperliquid's public S3 buckets (`hyperliquid-archive`,
  `hl-mainnet-node-data`) and its public info API (`api.hyperliquid.xyz/info`). Hyperliquid states no licence for
  them.
- **Hydromancer.** Data: Hydromancer Reservoir (reservoir.hydromancer.xyz), CC BY 4.0,
  https://creativecommons.org/licenses/by/4.0/ . These rows are the order-book snapshots marked `"_filler": true` in
  `market/book/`, and the fills of the blocks that the official fills archive lacks (listed in `market/build.json`
  under `fills_overlay`).
  - **What we changed:** minute order books were converted to Hyperliquid's `l2Book` row format and placed only
    where the official book is more than 30 seconds old; fills were converted to the row format of Hyperliquid's
    `node_fills_by_block`.
  - This copy is not Hydromancer's official source.
  - No restriction is added to those rows.

`market/sources/` holds the fetch records of the build: which bucket each file came from and when it was read.

## What was derived

- Every candle of the lake, the 1-minute candles of `market/` and the older candles of `market/api/` are rebuilt from
  the trades.
- Market-context minutes of `market/` that the archive lacks are rebuilt from the other streams and marked
  `"_rb": true`.
- Order books recorded more often than every 5 seconds are thinned to the first snapshot of each 5.4-second cell.
- The lake's files are built from the same sources: the trades, the market contexts, the funding history and the
  ledger events.

`market/build.json` records the parameters and the counts.

## Known gaps

We leave a gap empty and never fill it with made-up rows.

- **Market contexts of August to December 2025** (`lake/contexts/`): 15 minutes on six days have no row, nine of them
  on 2025-08-23, because Hyperliquid's own archive has none. In 22 other minutes the archive's row is stamped some
  seconds after the minute; it is kept with that time.
- **`prev_day_px` of seven coins delisted in 2025** (AI16Z, LAUNCHCOIN, MKR, NEIROETH, OGN, STG, kDOGS): on 21 days of
  2026, in minutes the archive lacks, the value in `lake/contexts/` and in the market contexts of `market/` is wrong.
  These coins no longer trade.

## Checking a download

Every file's sha256 is in the manifest of its data set under `manifests/`; for the lake, that is the sha256 of each
daily file inside the bundles. rgym checks each file it fetches against the manifest.
