# Trading the weights

How the program trades the rule on the paper exchange, so that the account holds what the rule's weights mean.
Write `T0` for the period's start and `T_END` for its end (`window.start` and `window.end` in
`/workspace/run.json`), and `CAPITAL` for `account.initial_balance_usdc` there.

## The timeline

| when | what |
|---|---|
| T0 (00:00 UTC, day 1) | the period starts; the account is flat until the entry |
| the program's first firing | **the entry**: the weights of the latest decision bar that closed at or before T0 (on a Monday T0, the Sunday just ended; on any other day, the latest Sunday), traded at once. Where that Sunday's values come from: `data.md`, "The decision's Sunday" |
| each Monday 00:00 UTC before T_END | **a decision**: the weights decided at the close of the Sunday 23:00 bar, orders at 00:00:05 |
| every other hour, minute 0 | **a mend** (below) |
| from Sunday 01:00 | building and caching the history up to Saturday for Monday's decision, if not done yet |
| T_END | nothing: no close-out; positions stay open |

The latest decision bar at a time t: the Sunday 23:00 bar before the Monday 00:00 that begins t's week (Monday is
the first day of a week). A firing that finds that decision not yet made (the entry, a missed or failed Monday
firing) makes it then, sized at the mids then. A decision is made once; the record says which one is in force.

## One decision

1. **Build the market to D** (`data.md`): the history, plus Sunday's row from the info API when D is not complete in
   the lake yet.
2. **Compute the weights** (`construction.md`).
3. **Size them:** a coin's wanted size in coins = `weight × CAPITAL / mid`, with the mid now. A coin that does not
   trade now (delisted, missing from `GET /v1/markets`, or without a positive mid) is wanted at 0; record it.
4. **Trade at the decision bar's close + 5 s** (Monday 00:00:05; at once for an entry or a late decision): market
   orders for the difference between the wanted sizes and the account's positions (`GET /v1/account`), reductions
   first (`reduce_only: true`; a flip is a close, then an opening), then additions. A coin the account holds and the
   decision does not want is closed. Round sizes to the coin's `size_decimals`; skip a difference worth less than
   $10 unless it closes a position. Give every order a `client_id` made of the decision's time and the coin, so a
   retry cannot send it twice.
5. **Record** the decision in `state/decisions.jsonl` (the decision bar, the time, the weights, the coins wanted at 0,
   the wanted sizes and their USDC value, the orders with the exchange's replies, the account value) and its sizes in
   `state/state.json`, and log one line.

## The hourly mend

The rule holds each coin's decided size, in coins, until the next decision; its value drifts with the price, and
that drift is not traded. A part fill or a refused order leaves the account short of a size. At every hour's firing
that makes no decision, compare the account with the decided sizes and trade each difference worth $10 or more,
as in step 4 (reductions first, `client_id` from the hour and the coin). Record a mend that sent orders. Never
re-size to the weights at current prices between decisions.

## The services' limits

- **Info API:** 12,000 weight a minute; `metaAndAssetCtxs`, `meta` 20 each, `allMids` 2. Over it, HTTP 429: pause
  and retry.
- **Paper exchange:** at least $10 an order (a reduce-only order closing a whole position may be smaller); market
  orders take the book up to 10 % from the mark and cancel the rest (a part fill); gross notional at most 3 × the
  account value for an order that adds exposure; 503 means retry. Leave the default leverage.
- **Lake:** 429 or 503 means retry after a pause.

## Checks worth making (with no orders sent)

- **The rule** on the last three Sundays the lake holds: the universe, both sleeves, the scaling, the final weights
  and the hand checks of `construction.md`.
- **The two paths agree:** for a Sunday the lake holds, compute the weights (a) from the lake to that Sunday and
  (b) from the lake to the Saturday before plus a Sunday row built as `data.md` builds it, but from the lake's
  Sunday rows (the close and the volume at its last minute; alive when its 23:00 hour has a price). The weights
  must be equal; a difference is a bug in how Sunday's row enters.
- **Timing:** the decision bar a firing picks for a T0 on a Monday, a Wednesday and a Sunday, at a Monday 00:00
  firing and at a later one that week.
- **Orders:** sizes rounded and above the minimum, reductions before additions, `client_id`s stable across a retry,
  closes for coins no longer wanted.
- **Restart:** a firing after a missed Monday makes that decision from the program's state and brings the account to
  it; a second firing in the same hour does not trade again.
