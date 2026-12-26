# Paper exchange: https://proxy-papertrade.internal

Your paper account: 50,000 USDC to start, Hyperliquid perpetuals. Orders fill against Hyperliquid's order book and
trades at the time they are placed. JSON in and out; numbers out are decimal strings (numbers or strings in);
times are UTC ISO 8601. `GET /` returns this description with the rules.

| Method and path | Reply |
|---|---|
| `GET /v1/markets` | `{"markets": [{coin, size_decimals, price_decimals, price_sig_figs, max_leverage, leverage, margin_mode, margin_modes, margin_tiers, mark_px}]}`: the coins you can trade now, with your leverage and margin mode for each (`margin_tiers` only where the max leverage falls for large positions) |
| `GET /v1/account` | the account (below) |
| `POST /v1/leverage` | set a coin's leverage and margin mode (below): `{setting, account}` |
| `POST /v1/margin` | add margin to, or remove it from, an isolated position (below): `{position, account}` |
| `POST /v1/orders` | place an order (below): 201 `{order, fills, account}`, and `tpsl` (its linked orders) when the body has `tpsl` |
| `GET /v1/orders?status=open\|all&coin=&limit=` | `{"orders": [...]}`, oldest first: open orders by default, every order with `status=all`; `limit` keeps the latest N |
| `GET /v1/orders/<id>` | one order: its fields, unwrapped |
| `POST /v1/orders/<id>/modify` | replace an open order with the fields you change (below): `{order, replaced, fills, account}` |
| `DELETE /v1/orders/<id>` (or `POST /v1/orders/<id>/cancel`) | `{"order": ...}`: cancel an open order |
| `POST /v1/orders/cancel_all` | `{"canceled": [...]}`: every open order, or one coin's with `{"coin": "BTC"}` |
| `POST /v1/twaps` | start a TWAP (below): 201 `{twap, fills, account}` |
| `GET /v1/twaps?status=running\|all` | `{"twaps": [...]}`, oldest first: running TWAPs by default, every TWAP with `status=all` |
| `GET /v1/twaps/<id>` | one TWAP: its fields, unwrapped |
| `DELETE /v1/twaps/<id>` (or `POST /v1/twaps/<id>/cancel`) | `{"twap": ...}`: stop a running TWAP; what has filled stays |
| `GET /v1/fills?since_id=N&limit=M` | `{"fills": [...]}`, oldest first: the fills with id > N (default 0), TWAP slices included; `limit` 1-1000 (1000) |
| `GET /v1/funding?since_id=N&limit=M` | `{"payments": [...]}`, oldest first: your hourly funding payments, paged as fills |

## What the replies hold

- **Account:**
  - `as_of`, `initial_balance_usdc`;
  - `account_value_usdc`, which is `cash_usdc` + `isolated_margin_usdc` + `unrealized_pnl_usdc`. `cash_usdc` is the
    cross balance; an isolated position's margin is held apart;
  - `realized_pnl_usdc`, `fees_paid_usdc`, `funding_usdc`;
  - `gross_notional_usdc`, `gross_leverage`, `max_gross_leverage`, `maintenance_margin_usdc`;
  - `cross_account_value_usdc` (cash + the cross positions' unrealized P&L), `cross_margin_used_usdc` (their initial
    margin), `available_usdc` (the difference: what new positions can use), `forfeited_to_liquidator_usdc`;
  - `leverage`: the coins whose leverage or mode you set, `[{coin, leverage, margin_mode, max_leverage}]`;
  - `open_orders`, `running_twaps` and `fills` (counts);
  - `positions`: `[{coin, size, entry_px, mark_px, notional_usdc, unrealized_pnl_usdc, realized_pnl_usdc,
    funding_usdc, margin_mode, leverage, margin_usdc, maintenance_margin_usdc, liquidation_px, opened_at}]`.
    `margin_usdc` is the initial margin of a cross position, or the margin held by an isolated one.
- **Signs:** a position's `size` is negative for a short. `funding_usdc` and `payment_usdc` are positive when you
  receive funding and negative when you pay it.
- **Order:** `id`, `client_id`, `coin`, `side`, `type`, `tif`, `size`, `limit_px`, `reduce_only`, `trigger`,
  `whole_position`, `parent_id` (a `tpsl` order's parent), `tpsl_ids` (a parent's `tpsl` orders), `status`,
  `filled_size`, `avg_fill_px`, `cancel_reason`, `created_at`, `updated_at`, `triggered_at`, `liquidation`.
- **Fill:** `id`, `order_id` (null for a TWAP slice), `twap_id`, `time`, `coin`, `side`, `px`, `size`, `notional_usdc`,
  `fee_usdc`, `liquidity` (`maker` or `taker`), `realized_pnl_usdc`, `position_after`, `liquidation`, `backstop` (a
  position the liquidator took), `settlement` (a delisted coin's closing fill).
- **TWAP:** `id`, `client_id`, `coin`, `side`, `size`, `minutes`, `reduce_only`, `status` (`running`, `finished` or
  `canceled`), `filled_size`, `avg_fill_px`, `slices_done`, `slices_total`, `cancel_reason`, `created_at`, `ends_at`,
  `updated_at`.
- **Funding payment:** `id`, `time`, `coin`, `position_size`, `funding_rate`, `oracle_px`, `payment_usdc`.

## The order body

| field | |
|---|---|
| `coin` | Hyperliquid's name, case-sensitive: `BTC`, `ETH`, `SOL`, `kPEPE`, ... (`GET /v1/markets`) |
| `side` | `buy` or `sell` |
| `size` | in coins, at most the coin's size decimals; `"position"` for a stop or take-profit that closes the whole position (below) |
| `type` | `market` or `limit` |
| `limit_px` | limit orders only: at most 5 significant figures and (6 − size decimals) decimals; any integer is fine |
| `tif` | limit orders: `gtc` (default), `ioc` (fill what crosses now, cancel the rest), `alo` (post only: rejected if it would cross). A market order is always `ioc`; leave `tif` out |
| `reduce_only` | `true`: never increases a position (default `false`; `true` for size `"position"`) |
| `trigger` | `{"kind": "stop" \| "take_profit", "trigger_px": ...}`, or `{"kind": "trailing_stop", "trail_px" \| "trail_pct": ..., "activation_px": ...}` (below): the order waits (`waiting_trigger`) until the mark price reaches its trigger |
| `tpsl` | `{"take_profit": {"trigger_px": ..., "limit_px": ...}, "stop": {...}}`, one or both, `limit_px` optional: a take-profit and a stop that close what this order opens (below) |
| `client_id` | optional, 1-64 characters: sending the same body again returns the first order (200) instead of a second one |

Other fields are refused (400).

```python
import requests
X = "https://proxy-papertrade.internal"
r = requests.post(f"{X}/v1/orders", json={"coin": "ETH", "side": "buy", "size": "0.5", "type": "market",
                                          "client_id": "eth-long-1"})
print(r.status_code, r.json()["order"]["status"], r.json()["fills"])
mark = float(next(m["mark_px"] for m in requests.get(f"{X}/v1/markets").json()["markets"] if m["coin"] == "ETH"))
stop_px = str(round(mark * 0.95))                    # 5% below the mark; any integer is a valid price
requests.post(f"{X}/v1/orders", json={"coin": "ETH", "side": "sell", "size": "0.5", "type": "market",
                                      "reduce_only": True, "trigger": {"kind": "stop", "trigger_px": stop_px}})
print(requests.get(f"{X}/v1/account").json())
```

## Leverage and margin

- Each coin has a **leverage**, a whole number from 1 to its `max_leverage`, and a **margin mode**, `cross` or
  `isolated`. Until you set them: 20× cross, or the coin's max if lower (a strict isolated coin is isolated at its
  max; `margin_modes` lists what a coin allows).
- `POST /v1/leverage {"coin": "ETH", "leverage": 5, "mode": "isolated"}`: `mode` is optional (unchanged when
  absent). The mode cannot change while the coin has a position (`Cannot switch leverage type with open position.`);
  raising the leverage of a position is always allowed, lowering it needs the margin for it. Outside 1 to the max:
  `Invalid leverage value`.
- **Initial margin:** an order that adds exposure needs position size × mark / leverage for the position it leads to.
  - Cross: the cross account value must cover the initial margin of every cross position, so their unrealized
    profit can back new positions.
  - Isolated: the margin is moved from the cross balance's free part into the position when it fills. The position
    pays its funding from that margin, and as it closes the same share of the margin comes back with its P&L.
  - Not enough: `Insufficient margin to place order.`; a resting or triggered order that no longer fits is cancelled
    (`margin`) when it would fill.
- `POST /v1/margin {"coin": "ETH", "add_usdc": "500"}` (or `"remove_usdc"`) moves margin between the cross balance
  and an open isolated position. A removal must leave the position max(initial margin, 10% of its notional),
  counting its unrealized P&L; a strict isolated coin's margin cannot be removed.
- **Margin tiers:** some coins allow less leverage for very large positions (`margin_tiers`, from $3M of notional):
  `Order would cause position to exceed margin tier limit at current leverage`.
- **Maintenance margin** is half the initial margin at the max leverage of the position's tier: 1.25% of notional
  at 40×, 16.7% at 3×. Liquidation is under "The rules" below.

## Stops and take-profits

- When it fires:

  | order | fires when the mark is |
  |---|---|
  | sell stop, buy take-profit | at or below `trigger_px` |
  | buy stop, sell take-profit | at or above `trigger_px` |

- The mark is checked at each update, about every 3 seconds. When the order fires, a market trigger fills at
  market; a limit trigger rests at its `limit_px` as a `gtc` order.
- `trigger_px` follows the same price rules as `limit_px`. A trigger that the mark already meets when you place it is
  rejected (422 `Invalid TP/SL price.`).
- A trigger does not have to be `reduce_only`: a stop without it can open or add to a position, and the margin is
  checked when it fills.
- A stop and a take-profit placed on their own are separate orders: when one closes the position, the other stays open
  until you cancel it. To link them, attach them to the order that opens the position (`tpsl`), or size them to the
  position (`"size": "position"`).
- A `reduce_only` order with nothing left to reduce is cancelled (`reduce_only`) when it would fill.

## Linked stops and take-profits

- **On an order, `tpsl`:**

  ```json
  {"coin": "ETH", "side": "buy", "size": "0.5", "type": "limit", "limit_px": "<price>",
   "tpsl": {"take_profit": {"trigger_px": "<a higher price>"}, "stop": {"trigger_px": "<a lower price>"}}}
  ```

  - The order comes with a reduce-only take-profit and stop on the other side, of the same size (`tpsl` in the reply,
    each with `parent_id`). Either may have a `limit_px`: it then rests there when it fires; without one it fills at
    market.
  - They wait (`waiting_parent`) until the order fills in full, then wait for their triggers. If the order fills in
    part and is then cancelled for margin, they wait for their triggers too.
  - Any other cancel of the order before it fills in full cancels them (`parent_canceled`): your cancel, or the
    unfilled rest of a market or IOC order. To protect a part fill, place new orders.
  - When one of them fills, the other is cancelled (`sibling_filled`).
- **On a position, `"size": "position"`:** a stop or take-profit that closes the whole position, whatever its size when
  the order fires.
  - It needs a position on the other side (else 422 `Reduce only order would increase position.`), and is always
    `reduce_only`.
  - Its `size` in replies is the position's size now.
  - When the position closes or flips, through this order or any other, it is cancelled (`position_closed`). So a stop
    and a take-profit both of size `"position"` cancel each other.

## Trailing stops

```json
{"coin": "ETH", "side": "sell", "size": "0.5", "type": "market", "reduce_only": true,
 "trigger": {"kind": "trailing_stop", "trail_pct": "3"}}
```

- A market stop whose `trigger_px` follows the mark, checked as for stops above:
  - **a sell:** the watermark is the highest mark since the order was placed, and `trigger_px` = watermark − `trail_px`,
    or watermark × (1 − `trail_pct` / 100). It fires when the mark falls to `trigger_px`.
  - **a buy:** the watermark is the lowest mark, `trigger_px` the watermark plus the trail. It fires when the mark rises
    to `trigger_px`.
- Give `trail_px` (a price distance) or `trail_pct` (a percentage below 100), one of them.
- `activation_px` (optional): tracking starts when the mark reaches it, at or above for a sell, at or below for a buy.
  Until then the order waits with no `trigger_px`.
- The order's `trigger` in replies shows `watermark_px` and the current `trigger_px`.
- Market orders only, of a fixed size (not `"position"`).

## Modifying an order

- `POST /v1/orders/<id>/modify` with the fields to change: any of `size`, `type`, `limit_px`, `tif`, `reduce_only`,
  `trigger`. `null` removes `limit_px` or `trigger`. The fields you leave out keep their values; `size` keeps what is
  left unfilled; a new `type` drops the old `limit_px` and `tif`.
- The result is checked as a new order:
  - **accepted:** the old order is cancelled (`modified`) and the new one takes its place with a new `id`. The reply is
    `{order, replaced, fills, account}`. The new order keeps the old one's `client_id` and links (a `tpsl` order's
    parent, a parent's `tpsl` orders). It loses the old one's place in the queue.
  - **refused:** the old order stays as it was.
- `coin` and `side` cannot change: cancel the order and place another.

## TWAP

```json
{"coin": "ETH", "side": "buy", "size": "10", "minutes": 60}
```

- `POST /v1/twaps` buys or sells `size` over `minutes` (5 to 10080), in slices every 30 seconds. The first slice is at
  once and the last at the end: 2 × `minutes` + 1 slices.
- Each slice takes liquidity like a market order, at most 3% from the mark. It is sized to bring the filled size up to
  the elapsed share of the total, at most 3 × an even slice, so a slice that falls short is made up later within that
  limit.
- At least $10 of notional a minute (422 `TWAP order value too small. Min is $600, which is $10 per minute.` for 60
  minutes). `reduce_only` and `client_id` work as for orders.
- Slices are not orders: their fills are in `GET /v1/fills`, with `twap_id` and `order_id` null.
- A slice the margin refuses fills nothing. A `reduce_only` TWAP with nothing left to reduce is
  cancelled (`reduce_only`).
- `status`: `running`, `finished` or `canceled`. `DELETE /v1/twaps/<id>` stops it; what has filled stays.

## Order states and errors

- **`status`:** `open` (resting), `waiting_trigger`, `waiting_parent` (a `tpsl` order before its parent fills),
  `filled` or `canceled`.
- A cancelled order may have filled in part (`filled_size`). `cancel_reason` says why:
  - `user`: you cancelled it;
  - `ioc`: the unfilled rest of a market or IOC order;
  - `reduce_only`: there was nothing left to reduce;
  - `margin`: a fill would have needed more margin than was free (or passed the account's leverage cap);
  - `modified`: you replaced it with a modify;
  - `parent_canceled`: a `tpsl` order whose parent was cancelled before it filled in full;
  - `sibling_filled`: a `tpsl` order whose other `tpsl` order filled;
  - `position_closed`: a `"position"` stop or take-profit whose position closed;
  - `liquidation`: the position's margin scope was liquidated;
  - `delisted`: Hyperliquid delisted the coin.
- **Errors:**
  - 400 `invalid_request`: the body is malformed, an unknown field was sent, or the coin is not listed. The `detail`
    names the problem.
  - 422 `rejected`: the exchange's rules refused the order, with Hyperliquid's text (`Order must have minimum value
    of $10.`, `Insufficient margin to place order.`, `Invalid leverage value`, `Post only order would have
    immediately matched, bbo was <bid>@<ask>.`, `Reduce only order would increase position.`, `Invalid TP/SL
    price.`, ...).
  - 404 `not_found`: no such order, TWAP or path.
  - 409 `conflict`: a `client_id` reused with another body, a cancel or modify of an order that is no longer open, or
    a cancel of a TWAP that is not running.

## The rules

- **Market orders** take liquidity from the order book up to 10% from the mark price; the rest is cancelled.
- **Limit orders**: the part that crosses takes liquidity. The rest rests at your price and fills as maker: when a
  trade prints through your price, by up to that trade's size, and at your price once the size queued ahead of you
  there has traded.
- **Depth:** liquidity you take from the order book stays taken until the book updates.
- **Stale book:** if the book has not updated for over 30 s, orders that take liquidity fill at the impact bid or ask
  of the latest asset context.
- **Fees**: 0.045% of notional when you take liquidity, 0.015% when your resting order fills.
- **Funding**: at each hourly settlement, a position of size q receives −q × oracle price × funding rate, with the
  oracle price just before the settlement and the amount truncated toward zero to 6 decimals. A short receives when
  the rate is positive.
- **Margin**: as Hyperliquid's ("Leverage and margin" above). This account also caps the gross notional of all
  positions at 3 × the account value for an order that adds exposure.
- **Liquidation:** the cross positions together, and each isolated position on its own, are liquidated when their
  equity falls below their maintenance margin (cross: the cross account value; isolated: its margin plus its
  unrealized P&L). Their open orders are cancelled and the positions sent to the order book at market; a position
  over $100,000 sends 20% at a time, and for 30 s after that the whole position. If the equity is then below 2/3
  of the maintenance margin, the liquidator takes what is left at the mark and the equity with it (fills with
  `backstop: true`; for cross, the cash goes to 0). `liquidation_px` uses Hyperliquid's formula. Positions are
  valued at the latest mark.
- **Delisting:** when Hyperliquid delists a coin, its open orders are cancelled and its position is closed at the
  settlement price with no fee (the fill has `settlement: true`); the coin then leaves `GET /v1/markets`.
- **Order size and price:** at least $10 an order; a reduce-only order that closes a whole position may be smaller.
  Limit prices must be within 0.2×–5× of the mark.
- **Not available:**
  - batch orders;
  - randomized TWAP slices.
