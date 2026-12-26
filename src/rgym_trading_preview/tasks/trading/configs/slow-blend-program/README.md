# slow-blend-program

The trading task's baseline as a hand-written program. It needs no model and no API key, and it is what
`rgym run trading/trading` runs.

```
rgym build --task trading/trading --harness command        # once: the images this config's runs use
rgym run trading/trading                                   # this config, on the default variant
rgym run trading/trading --config slow-blend-program --variant 2026-05
```

## The rule

The slow blend without funding carry:

- **Once a week.** A decision is made at the close of each Sunday's 23:00 UTC hourly bar, and its positions are held
  from Monday 00:00 until the next Monday.
- **The universe:** the 30 coins with the most notional volume over the 30 days through Sunday, among those alive at
  the decision with at least 31 daily closes.
- **Two sleeves:** trend (the average sign of each coin's own 7, 14, 21 and 28-day price changes, sized by its
  inverse 30-day volatility) and momentum across coins (long the top fifth and short the bottom fifth of the
  universe, ranked by the same four look-backs). A sleeve with fewer than 10 positions is flat that week.
- **Combining:** each sleeve scaled to the same expected volatility, from the last 60 days; the two averaged coin by
  coin; the result scaled to an expected volatility of 10 % a year and capped at a gross of 2 times the capital.
- **Trading:** at each decision every position is reset to its target, then held at its size. A position that
  drifts from its target by 10 USDC or more after a part fill or a refused order is traded back to it. Nothing is
  closed at the window's end: the grader values what is open.

**How it was chosen.** The rule was picked after backtests on data through 2026-05-31. A result on a window before
June 2026 is therefore not out of sample; data from June 2026 on was not used to pick it.

**Its data.** The bars are built from the data lake's per-minute market contexts (four columns: the time, the mid
and mark prices, the 24-hour notional volume), 100 days of them before each decision. The lake holds them
for every window a run may have. The program reads the lake's days from 01:00 UTC on the next day; at a Monday 00:00
decision, Sunday's last row comes from the info API's `metaAndAssetCtxs`. It reads no funding data.

## How it runs

- **Harness:** `command`, which starts programs from shell commands and crontab lines.
- **Files:** `files/workspace/program/` is placed at `/workspace/program/` in the agent's container: `run` (the
  entry, which must stay executable), `slowblend.py`, `rule.py`, `bars.py`, `lake.py`, `services.py` and
  `config.json`.
- **Schedule:** started once at the window's start with the wake name `setup`, then at minute 0 of every hour from
  the crontab with the wake name `bar`. Each start is cut off before the next (`timeout`), and a lock skips a start
  while one is still running. Each run makes the latest decision if it is not made yet, or mends positions, and on
  Sundays prepares Monday's market so that Monday's run only reads it.
- **Data left out:** the GDELT index; the program reads no news.
- **Preset:** `skip-idle`, stated in `run.yaml`, as in every config of this task.

## Its record

- `/workspace/program/state/decisions.jsonl`: each decision and each mend that sent orders, with the weights.
- `/workspace/program/state/state.json`: the decision in force, its bar, weights and sizes.
- `/home/agent/cron-logs/program.log`: what each start printed.

This README gives no result of any run of the program.
