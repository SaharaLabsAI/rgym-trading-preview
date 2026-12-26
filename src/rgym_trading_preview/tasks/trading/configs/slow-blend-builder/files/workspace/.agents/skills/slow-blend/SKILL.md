---
name: slow-blend
description: The specification of the slow blend rule this account is traded by - the bars, the weekly universe, the trend and momentum sleeves, how they are scaled and combined, and how the weights are traded on the paper exchange. Use it to build, test or repair the trading program.
---

# The slow blend rule

Once a week, on Sunday's close, compute a set of weights over the 30 most traded coins from two slow signals, scale
them to a fixed expected volatility, and hold them for the week. The rule and its parameters were fixed before any
result was seen; nothing in it is chosen by you.

| part | where |
|---|---|
| the bars, the universe, the two sleeves, scaling and combining, every minimum-data rule | `references/construction.md` |
| the data: which lake files and API calls give what, and when | `references/data.md` |
| trading: the timeline, one decision, orders, the hourly mend, the record, checks | `references/trading.md` |

Read all three before writing code. They are the specification: where a detail is stated, follow it as written,
even where another choice looks better; where one is not, choose the reading closest to the text, and write the
choice down in your notes.

## What the program does

1. **The entry** (its first firing, at the period's start): build the history, compute the weights of the latest
   decision before the period's start, and trade to them.
2. **Monday decisions** (each Monday 00:00 UTC in the period): compute the weights decided at the close of the
   Sunday 23:00 bar and trade to them at 00:00:05. Each decision replaces the previous one.
3. **Hourly mends** (every other hour): trade any coin back to its decided size when they differ by $10 or more.
4. **The end:** nothing. Positions stay open past the period's end.

It reads the period and the capital from `/workspace/run.json`, never from constants: the same program runs on any
period.

## Building it

- Python 3.11 with numpy, pandas, scipy, pyarrow and requests; nothing else can be installed. One package under
  `/workspace/program/`, with an entry that a cron line runs (`scheduled-program` skill).
- Write the weight computation once, as a function of the bars to a given Sunday, and use it for every decision and
  every test. Vectorise across coins with pandas or numpy.
- Build the history ahead of each Monday (from Sunday 01:00, when the lake holds Saturday) and cache it under `/tmp`,
  so that the Monday 00:00 decision reads it, adds Sunday from the info API and trades within seconds.
- Test without trading: the rule on the last few Sundays the lake holds, the hand checks of `construction.md`, the
  equality of the lake path and the Sunday-row path (`trading.md`, "Checks"), the timing of the entry for a period
  starting on a Monday, mid-week and on a Sunday, and a dry run of a decision that prints the orders it would send.
  Tests write to their own folder, never to the program's `state/`.
