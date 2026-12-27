# Data

## What is recorded

| data | what it holds | from |
|---|---|---|
| order books, mid prices | Hyperliquid's perpetual futures, and HYPE spot | 31 December 2025 |
| trades, 1-minute candles | the same markets | 27 December 2025 |
| candles and funding rates of the exchange's own API | daily candles and hourly funding over each coin's whole history; shorter candles over a shorter past | varies by coin |
| market history: per-minute market state | mid and mark price, funding, open interest and volume of each coin | 20 May 2023 |
| market history: funding | hourly funding rates | 12 May 2023 |
| market history: trades and candles | every trade, and candles from 1 minute to 1 day | 22 March 2025 |
| market history: positioning | hourly long and short size and number of accounts | 27 September 2025 |
| news | posts of the crypto news channel BWEnews; headlines of news sites worldwide from the GDELT Project | 1 January 2026 |

All of it ends on 15 November 2026. An agent can trade in 2026, where the order books are recorded, and can use the
earlier history for research and backtests.

The agent never sees anything early. A trade or a candle appears in the market history one minute after it closes, and a
news item appears at the moment it was first seen.

## Downloads

ReLiveGym downloads what a run needs from Hugging Face, after it has listed it and asked you. You need no account. The
market history is the largest part, and later runs reuse it.

| period | download for a first run |
|---|---|
| the default week | 25 GB |
| one month, January to May 2026 | 30 to 35 GB |
| one month, June to October 2026 | 35 to 47 GB |

`rgym data status trading/trading` shows what is already on your machine.

## Optional data

Two sources are left out of the shipped configs because they are large.

- **Headlines from news sites worldwide** (15 GB), with the article text where the Internet Archive has a copy. A run
  config gets them unless it says `environments: {news: {data: {gdelt: false}}}`.
- **Other accounts' trades and funding** (5 GB for the week, 12 to 24 GB for a month), which the exchange's API serves
  under its `user…` requests. Turn them on in a run config:

  ```yaml
  environments:
    hyperliquid-market: {data: {world: {parts: {accounts: true}}}}
  ```

## Known gaps

- Order books are snapshots of 20 price levels on each side, 0.5 to 5.4 seconds apart. The recording pauses for a few
  minutes now and then.
- Markets that others run on Hyperliquid (HIP-3) are not included, and HYPE/USDC is the only spot market.
- An article that the Internet Archive never stored has a headline but no text.

## Sources and terms

The data is in three public repositories on Hugging Face:
[rgym-hyperliquid](https://huggingface.co/datasets/SaharaAI-ML/rgym-hyperliquid),
[rgym-news-bwenews](https://huggingface.co/datasets/SaharaAI-ML/rgym-news-bwenews) and
[rgym-news-gdelt](https://huggingface.co/datasets/SaharaAI-ML/rgym-news-gdelt). This repository's licence does not cover
it. It keeps the terms of its sources:

- **Hyperliquid.** The market data comes from Hyperliquid's public S3 buckets (`hyperliquid-archive`,
  `hl-mainnet-node-data`) and its public info API (`api.hyperliquid.xyz/info`). Hyperliquid states no licence for them.
- **Hydromancer.** Data: Hydromancer Reservoir (reservoir.hydromancer.xyz), CC BY 4.0,
  https://creativecommons.org/licenses/by/4.0/ . It fills gaps: minute order books where Hyperliquid's own recorded book
  is more than 30 seconds old, and trades that Hyperliquid's archive lacks. We converted the order books to
  Hyperliquid's `l2Book` row format and the trades to the row format of Hyperliquid's fills by block. Our copy is not
  Hydromancer's official source, and no restriction is added to those rows.
- **GDELT.** The headlines of news sites come from the GDELT Project, https://www.gdeltproject.org/ (GDELT 3.0 Article
  List, English rows). The headlines and descriptions are the publishers' own text.
- **BWEnews.** The posts were read from the channel's public preview pages on Telegram. Telegram's terms apply to data
  taken from its platform.
