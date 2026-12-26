# Model usage: https://proxy-usage.internal

What the model calls of this run have used so far, against the model budget: yours, your sub-agents' and your
programs' together. JSON out; times are UTC ISO 8601. `GET /` returns this description in short.

| Method and path | Reply |
|---|---|
| `GET /v1/usage` | `{as_of, day, accounts: [...]}`: one account per model API |

## An account

- `host`: the model API, for example `api.openai.com`;
- `calls`, `input_tokens`, `cached_input_tokens`, `output_tokens`: since the run started;
- `spent_usd`, `budget_usd`, `remaining_usd`: in all;
- `spent_today_usd`, `budget_usd_per_day`, `remaining_today_usd`: on the UTC day `day`;
- a budget that is not set is `null`, and so is what remains under it. USD amounts are rounded to 6 decimals.

A call counts once its response has ended: the call in progress is not in it yet. When a budget is used up, every
model call is refused.

```bash
curl -s https://proxy-usage.internal/v1/usage | jq
```
