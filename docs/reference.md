# Reference

## Periods

`--variant` picks a period. All times are UTC, and the end is not included.

| variant | start | end |
|---|---|---|
| `week-2026-04-27` (default) | 2026-04-27 00:00 | 2026-05-04 00:00 |
| `2026-01` to `2026-10` | the first day of that month | the first day of the next month |

A run config can set any other period between 2026-01-01T00:00:00Z and 2026-11-15T00:00:00Z:

```yaml
window: {start: "2026-03-09T00:00:00Z", end: "2026-03-23T00:00:00Z"}
```

The ready-made strategy was chosen after backtests on data up to 31 May 2026. Its results before June 2026 are
therefore not a fair test of it.

A run cannot be extended beyond the period it started with. To go on from where it ended, start a new run from its last
checkpoint: `rgym fork RUN --end TIME`.

## The two configs

| config | what it runs | what it needs |
|---|---|---|
| `slow-blend-program` (default) | the ready-made strategy, a Python program that runs every hour | Docker |
| `slow-blend-builder` | Codex, which writes that program itself ([guide](slow-blend-builder.md)) | Docker and an OpenAI API key |

`rgym run trading/trading --config NAME` picks one. A run that names only a harness, such as `--harness codex`, is
refused, because the package has no general trading instruction: [write your own](your-own-agent.md).

## The account

- It starts with 50,000 USDC and trades Hyperliquid's perpetual futures, with Hyperliquid's order rules, leverage, margin
  modes and hourly funding.
- A taker fee of 0.045 % and a maker fee of 0.015 % of the traded amount.
- All positions together may not exceed 3 times the account's value. This limit is ours, not Hyperliquid's.
- The smallest order is 10 USDC.
- A market order fills at prices up to 10 % from the mark price, and the rest is cancelled.
- When the recorded order book is more than 30 seconds old, an order that takes liquidity fills at the impact price
  recorded for that minute.

Orders fill against the recorded order book and trades, and they do not change what was recorded. A very large order
can therefore look better here than it would in a live market.

## The services

| address in the agent's container | what it is |
|---|---|
| `https://proxy-hyperliquid.internal` | Hyperliquid's info API |
| `https://proxy-papertrade.internal` | the paper exchange with the agent's account |
| `https://proxy-datalake.internal` | the market history, as Parquet, Arrow or CSV |
| `https://proxy-news.internal` | news search, listing and a live stream |
| `https://proxy-usage.internal` | what the agent has spent on model calls, against its budget |

The agent finds a note on each of them in `/workspace/reference/`. The same notes are in the package, under
[`assets/common/workspace/reference`](../src/rgym_trading_preview/tasks/trading/assets/common/workspace/reference).

## Limits

- The info API allows a weight of 12,000 a minute, counted as Hyperliquid counts it. The news API allows 600 requests a
  minute, 30 of them for article text. Beyond that the answer is HTTP 429.
- The agent's container has 2 CPUs and 4 GB of memory. `--limits` changes that.
- Nothing can be installed during a run. Python 3 with numpy, pandas, scipy, requests, pyarrow and
  `hyperliquid-python-sdk` is there, and so is `jq`.
- The agent reaches the services above and its model provider, and no other address.

## Grading

When the period ends, a grader replays every action the agent sent to the paper exchange against the recorded market. The
score is the account's net return: its value at the end compared with its value at the start. Positions that are still
open count at their value then.

`reward.json` holds the score and more: profit before fees, fees, funding, turnover, the largest loss from a peak and a
daily Sharpe ratio. The [task card](../src/rgym_trading_preview/tasks/trading/README.md#how-it-is-graded) lists every
field.

## What your machine contacts

- **Hugging Face,** to download the data.
- **The model provider,** for a run with a model.
- **The Internet Archive,** only when a run includes the headlines of news sites worldwide and the agent opens an
  article. Several such runs at once share the Archive's limit for your address, so lower it in each config:
  `environments: {news: {config: {article: {cdx_per_minute: 10, replay_per_minute: 15}}}}`.
- **Docker Hub, Debian and PyPI,** when `rgym build` builds the images.

## Versions

This version works with ReLiveGym `>=0.1.1,<0.2.0` and says so if yours is another. Neither package is on PyPI. To
upgrade, run the two install commands again with `pip install --upgrade`, then build the images again.

`pip install --no-compile` keeps Python's cache files out of the package's folder. ReLiveGym copies the ready-made
program from there into the agent's container as it is.

As with any Python package, installing this one lets its code run on your machine: ReLiveGym imports the package to
find its task. The environments themselves run in containers.

## Run from a clone

With ReLiveGym installed and this package not:

```
git clone https://github.com/SaharaLabsAI/rgym-trading-preview
cd rgym-trading-preview/src/rgym_trading_preview
rgym build --task ./tasks/trading --harness command
rgym run ./tasks/trading
```

Run it from that folder. The task is then named by its path, `./tasks/trading`, instead of `trading/trading`.
