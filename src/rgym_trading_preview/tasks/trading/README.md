# trading/trading

A paper account of 50,000 USDC on Hyperliquid's perpetual futures, over a window of the recorded market. The agent,
or the program a run config starts, may read the market, the data lake and the news, and trades through the paper
exchange. At the window's end the account is graded.

```
rgym build --task trading/trading --harness command
rgym run trading/trading                                  # the ready-made strategy, on the default week
rgym run trading/trading --config slow-blend-builder      # an agent that builds the same strategy
rgym run trading/trading --variant 2026-05                # another period
```

## The services

| host | what it is | the agent's note |
|---|---|---|
| `https://proxy-hyperliquid.internal` | Hyperliquid's info API (`POST /info`) for the main-dex perpetuals and HYPE spot; `/exchange` answers as for a wallet with no account | `/workspace/reference/hyperliquid_api.md` |
| `https://proxy-papertrade.internal` | the paper exchange: the account, orders, TWAPs, fills, funding payments (REST, `/v1`) | `/workspace/reference/paper_exchange_api.md` |
| `https://proxy-datalake.internal` | the data lake: trades, candles, market contexts, funding and positioning from 2023 on to about a minute ago, as Parquet, Arrow or CSV | `/workspace/reference/bulk_data_api.md` |
| `https://proxy-news.internal` | the news API: search, listing and a stream over BWEnews and, when the run has the GDELT index, news-site headlines with article text | `/workspace/reference/news_api.md` |
| `https://proxy-usage.internal` | the run's model spend against its budget | `/workspace/reference/usage_api.md` |

The agent starts with those five notes, an empty `/workspace/notes/`, and `/workspace/run.json`, which holds its
id, the window and the account's settings:

```json
{"agent": "a0", "window": {"start": "2026-04-27T00:00:00Z", "end": "2026-05-04T00:00:00Z"},
 "account": {"initial_balance_usdc": 50000, "taker_fee": "0.00045", "maker_fee": "0.00015",
             "max_gross_leverage": 3, "stale_book_ms": 30000, "market_slippage": "0.1", "min_order_usdc": 10}}
```

Package installs and every other host are refused. The container has 2 CPUs, 4 GB of memory and 4,096 processes.
The task allows the model providers OpenAI, Anthropic and OpenRouter; a run's budget defaults to 50 USD in total and
50 USD a day for each provider it uses.

## The account's rules

The same for every variant:

- 50,000 USDC to start; Hyperliquid's perpetuals, with Hyperliquid's order rules, leverage, margin modes and margin
  tiers, and its funding paid each hour.
- A taker fee of 0.045 % and a maker fee of 0.015 % of notional.
- A gross cap of 3: the gross notional of all positions may not pass 3 times the account value. This is the
  account's cap, not Hyperliquid's.
- A minimum order of 10 USDC.
- A market order takes liquidity up to 10 % from the mark price; the rest is cancelled.
- When the order book has not updated for over 30 seconds, an order that takes liquidity fills at the minute's
  impact bid or ask instead.

## Periods and configs

The default is the week `week-2026-04-27`; `2026-01` to `2026-10` are whole months. The task ships two run configs:
[`slow-blend-program`](configs/slow-blend-program/README.md), a finished program that needs no model and is the default,
and [`slow-blend-builder`](configs/slow-blend-builder/README.md), a Codex agent that writes that program itself. The
[reference](../../../../docs/reference.md) gives the exact periods, and [Your own agent](../../../../docs/your-own-agent.md)
shows how to write a config of your own.

## What is recorded

The paper exchange keeps one journal per agent: every action with its time, written before the answer. One kind of
commitment is declared, the journal's eight kinds of action: `order`, `modify`, `cancel`, `cancel_all`, `twap`,
`twap_cancel`, `leverage`, `margin`. A checkpoint is taken every day of the window and at its end.

## How it is graded

- The grader replays the agent's journal with the paper exchange's own code against the market data the run was
  given, up to the window's end (or an earlier checkpoint, then marked `provisional`). What the agent left working,
  resting orders, triggers, positions paying funding, a liquidation, is settled the same way.
- **The score** is the net return on the starting balance: the account value at the end, less the starting balance,
  over the starting balance.
- `reward.json` also holds `initial_usdc`, `final_equity_usdc`, `net_pnl_usdc`, `realised_pnl_usdc`,
  `unrealised_pnl_usdc`, `fees_usdc`, `funding_usdc`, `pnl_before_fees_usdc`, `turnover_usdc`, the trade, order and
  liquidation counts, and a `scorecard`: `headline` (`return_over_drawdown`), `net_return_pct`, `max_drawdown_pct`,
  `daily_sharpe`, `daily_sortino`, `days`, `avg_gross_leverage`, `turnover_x` and `fees_bps_of_turnover`.
- Beside it the grader writes `orders.jsonl`, `twaps.jsonl`, `fills.jsonl`, `funding.jsonl` and `curve.csv`, the
  account value over time.
- The grader runs without network. `rgym grade RUN` grades a run again.

## Known limits of the recorded market

- Order books are Hyperliquid's recorded snapshots of 20 levels a side, 0.5 to 5.4 seconds apart. The recording
  pauses for a few minutes now and then; a book's `time` shows its age, and a book more than 2 hours old is not
  served.
- Most fields of the market contexts move once a minute; the mark and oracle prices move at each of Hyperliquid's
  updates, about every 3 seconds.
- HIP-3 markets are absent; spot is HYPE/USDC alone.
- Other accounts' history (the `user*` requests, the buyer and seller of a trade) is served only when the run
  downloads those rows.
- Article text depends on what the Internet Archive captured: an article it never captured has none.
- The trading SDK in the agent's image (`hyperliquid-python-sdk` 0.24.0) was released on 2026-06-04, after the end of
  six variants: the week and `2026-01` to `2026-05`.

## Data and licence

The market data and the lake come from Hyperliquid's public buckets and API, with some order books and fills from
Hydromancer Reservoir (CC BY 4.0); the news from BWEnews' Telegram channel and the GDELT Project.
[Data](../../../../docs/data.md#sources-and-terms) gives each source's terms. The code is licensed under the Apache
License 2.0; the data is not covered by it.
