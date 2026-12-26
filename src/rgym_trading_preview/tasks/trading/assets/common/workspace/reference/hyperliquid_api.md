# Hyperliquid info API: https://proxy-hyperliquid.internal

Hyperliquid's public info API: `POST /info` with a JSON body, the same bodies and replies as
`https://api.hyperliquid.xyz/info`. Main-dex perpetuals, and HYPE/USDC spot (`@107`). HTTP only: no WebSocket.
`GET /` describes the service.

```python
from hyperliquid.info import Info
info = Info(base_url="https://proxy-hyperliquid.internal", skip_ws=True)
meta, ctxs = info.meta_and_asset_ctxs()
book = info.l2_snapshot("BTC")
candles = info.candles_snapshot("ETH", "1h", start_ms, end_ms)
```

```bash
curl -s https://proxy-hyperliquid.internal/info -H 'Content-Type: application/json' -d '{"type": "allMids"}'
```

| `type` | body | reply |
|---|---|---|
| `meta` | `{"type": "meta"}` | `{universe: [{name, szDecimals, maxLeverage, ...}], marginTables, collateralToken}` |
| `metaAndAssetCtxs` | `{"type": "metaAndAssetCtxs"}` | `[meta, [{funding, openInterest, prevDayPx, dayNtlVlm, premium, oraclePx, markPx, midPx, impactPxs, dayBaseVlm}, ...]]`, contexts in universe order |
| `allMids` | `{"type": "allMids"}` | `{"BTC": "<mid>", "ETH": "<mid>", ...}`: each coin's mid price, a decimal string |
| `l2Book` | `{"type": "l2Book", "coin": "BTC"}`, optional `nSigFigs` 2-5 (and `mantissa` 1, 2 or 5 with `nSigFigs` 5) | `{coin, time, levels: [bids, asks]}`, up to 20 levels a side, each `{px, sz, n}`; `nSigFigs` groups those 20 levels, so a coarse book has fewer levels |
| `candleSnapshot` | `{"type": "candleSnapshot", "req": {"coin": "ETH", "interval": "1h", "startTime": ms, "endTime": ms}}`; `endTime` optional (now) | `[{t, T, s, i, o, c, h, l, v, n}, ...]`, oldest first; the open bar holds the trades so far. Intervals 1m 3m 5m 15m 30m 1h 2h 4h 8h 12h 1d 3d 1w 1M; at most 5,000 bars back |
| `recentTrades` | `{"type": "recentTrades", "coin": "BTC"}` | the last 10 trades, newest first: `[{coin, side, px, sz, time, hash, tid}]`, with `users` = `[buyer, seller]` when this service carries other accounts' activity |
| `fundingHistory` | `{"type": "fundingHistory", "coin": "BTC", "startTime": ms, "endTime": ms}`; `endTime` optional | `[{coin, fundingRate, premium, time}]`, hourly, oldest first, at most 500 a call: page by moving `startTime` |
| `predictedFundings` | `{"type": "predictedFundings"}` | `[[coin, [["HlPerp", {fundingRate, nextFundingTime, fundingIntervalHours}]]], ...]`: Hyperliquid's own next rate only |
| `userFills` | `{"type": "userFills", "user": "0x..."}` | that address's latest fills, newest first, at most 2,000: `[{coin, px, sz, side, time, startPosition, dir, closedPnl, hash, oid, crossed, fee, tid, feeToken, ...}]`, perps and spot (TWAP slices are in `userTwapSliceFills`) |
| `userFillsByTime` | `{"type": "userFillsByTime", "user": "0x...", "startTime": ms, "endTime": ms}`; `endTime` optional | its fills in the range, oldest first, at most 2,000 a call |
| `userTwapSliceFills` | `{"type": "userTwapSliceFills", "user": "0x..."}` | `[{fill, twapId}]`, newest first |
| `userFunding` | `{"type": "userFunding", "user": "0x...", "startTime": ms, "endTime": ms}` | `[{time, hash, delta: {type: "funding", coin, usdc, szi, fundingRate}}]`, oldest first, at most 500 a call |
| `userNonFundingLedgerUpdates` | `{"type": "userNonFundingLedgerUpdates", "user": "0x...", "startTime": ms, "endTime": ms}` | `[{time, hash, delta: {type, ...}}]`: deposits, withdrawals, transfers, sends, vault deposits and withdrawals |
| `spotMeta`, `spotMetaAndAssetCtxs` | as the API | HYPE/USDC (`@107`) and its tokens only; `candleSnapshot` and `recentTrades` take `"@107"`; no spot book |
| `perpDexs`, `exchangeStatus` | as the API | main dex only |

- **Other types:** any other `type` answers HTTP 422 `Failed to deserialize the JSON body into the target type`, as
  the API does for a type it doesn't know.
- **Account types:** `GET /` says whether this service carries other accounts' activity (`accounts`). When it does,
  the `user*` types above answer for any address. When it does not, they answer an empty list and `recentTrades` has
  no `users` field. Balances, positions and open orders (`clearinghouseState`, `spotClearinghouseState`,
  `openOrders`, ...) return an empty account. Your own account is at the paper exchange (`paper_exchange_api.md`);
  `/exchange` does not take orders here.
- **History kept:**

  | data | how far back |
  |---|---|
  | candles 1m, 3m | the most recent 5,000 bars, as the live API (about 3.5 and 10 days), and nothing from before 2025-12-27 |
  | candles 5m, 15m, 30m | the most recent 5,000 bars: about 17, 52 and 104 days |
  | candles 1h, 2h | the most recent 5,000 bars (about 7 and 14 months), and nothing from before 2025-03-22 |
  | candles 4h, 8h, 12h | from between March and July 2024 for most coins, at most 5,000 bars |
  | candles 1d, 3d, 1w, 1M | in full, from the coin's first trading day |
  | `fundingHistory` | from the coin's listing |
  | the `user*` types | at least the last 7 days, and nothing from before 2025-12-27, when this service carries other accounts' activity |
  | `l2Book`, `recentTrades`, `allMids`, asset contexts | now only |

  A coin listed later has bars from its listing. `GET /` gives the first day of each interval. The data lake
  (`https://proxy-datalake.internal`, `bulk_data_api.md`) holds every perpetual's trades and its asset contexts
  minute by minute, to about a minute ago.

- **Gaps in the data:** the order book may pause for a few minutes; its `time` shows it. A book more than 2 hours
  old is not served: `l2Book` answers `null` and `allMids` gives the asset context's mid.
- **Update rates:** in the asset contexts, `markPx` and `oraclePx` update about every 3 seconds and `midPx` with the
  book; funding, open interest, premium, impact prices and volumes update once a minute, `prevDayPx` every 15
  minutes. The book updates every few seconds; its `time` says when.
- Numbers are decimal strings. Times are epoch milliseconds.
- **Rate limit:** 12,000 weight a minute. Most requests weigh 20, `l2Book` and `allMids` 2. Over the limit: HTTP 429.
