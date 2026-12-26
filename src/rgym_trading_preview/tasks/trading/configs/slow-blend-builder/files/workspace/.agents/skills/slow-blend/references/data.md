# The data

Where each input of `construction.md` comes from. Notes on the services: `/workspace/reference/bulk_data_api.md`
(the lake) and `/workspace/reference/hyperliquid_api.md` (the info API).

## The lake's contexts

- Dataset `contexts`: a row per coin and recorded minute. Columns used: `time` (ms, UTC), `mid_px`, `mark_px`,
  `day_ntl_vlm`, `open_interest`. Values can be missing (null; NaN in pandas).
- Read it with the data API: `GET /v2/data?dataset=contexts&start=<day>&end=<day>&columns=time,mid_px,mark_px,
  day_ntl_vlm,open_interest` gives every coin's rows of those days in one reply (parquet, read with
  `pyarrow.parquet`), by day, then coin, then time, with a `coin` column. Every coin's month is about 10 million
  rows: ask for a month or less per request, not for a coin at a time.
- `GET /v1/coins?dataset=contexts` lists the coins with their first and last day. Delisted coins are in the lake:
  include every coin with rows in the span.
- **When rows appear:** each about a minute after its minute, so a day is complete about a minute after midnight UTC.
  The lake's **last complete day** is `last_day` in `GET /v2/datasets`. All through Sunday it is Saturday, and at a
  Monday 00:00 decision it still is: Sunday's last rows are not in the lake yet.
- **Read complete days only:** give `end=<last_day>`. Without `end` a reply also holds today's rows so far.

## The history

- Read the **100 days** that end with the lake's last complete day (for a Monday 00:00 decision: with Saturday).
  The rule's windows need 61 days of closes and 31 closes for the universe; with 100 days every window and the
  31-closes test are settled the same way as on a longer history.
- That is about 230 coins × 100 days, a few hundred MB: fetch it in four or so requests (a month or less each),
  turn each reply into hourly and daily bars right away, and keep the bars under `/tmp` (a past day's rows never
  change). Each week then asks only for the days since.
- Build it ahead: the firings from Sunday 01:00 on can build and cache everything up to Saturday, so Monday's
  decision only adds Sunday. For the entry at the period's start, build it then: the entry waits for it.

## The decision's Sunday

One rule for every decision, the entry included: Sunday comes from the lake when it is complete there, and from the
info API when it is not. `last_day` says which, when the program makes the decision:

- **`last_day` is that Sunday or later:** read it all from the lake (the history to the lake's last complete day),
  without the info API. So it is for an entry on a Tuesday or later, and for a decision made late.
- **`last_day` is the Saturday before,** as at every decision made at Monday 00:00, an entry at a Monday start
  included: read the history to Saturday from the lake and Sunday's row from the info API.

**Sunday's row from the info API** is made of `metaAndAssetCtxs` (`POST /info {"type": "metaAndAssetCtxs"}`), read at
the decision, before the history is loaded if that may take time:
- for each coin of `meta.universe` that is not `isDelisted`: the close = `midPx` when above zero, else `markPx`
  when above zero (no row without either); the volume = `dayNtlVlm`; the open interest = `openInterest`;
- a coin with a positive `midPx` is alive in the decision bar B; one without is not;
- coins with no day in your history get no row (they cannot have 31 closes).

These are the values just after Sunday's last minute, where the lake's rows of Sunday will end.

## Mids, the exchange's markets and the account

- `GET /v1/markets` on the paper exchange: the coins it trades, their `size_decimals` and `mark_px`;
  `GET /v1/account`: positions and value.
- `allMids` and `meta` on the info API: a coin trades now when it is listed (not `isDelisted`) and has a positive
  mid. Sizes use those mids.
