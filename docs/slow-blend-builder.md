# The slow-blend builder

In this example, an agent is given a trading strategy in writing. It writes the program that trades it, tests the
program, puts it on a schedule and leaves. After that the program works alone, and the agent is woken only when the
program reports a problem.

You could hand over many kinds of work this way. The agent does the part that needs thought once, and a cheap program
does the part that repeats.

## Run it

```
export OPENAI_API_KEY=<your key>
rgym build --task trading/trading --harness codex
rgym run trading/trading --config slow-blend-builder --name builder-week
```

This uses Codex with the model `gpt-6.1-sol` on the default week, 27 April to 4 May 2026. The config stops the run at
$50 of model calls. The run described below used $0.58.

## The strategy

The strategy is called the slow blend. It changes its positions once a week:

1. **Choose the coins.** Take the 30 coins that traded the most over the last 30 days.
2. **Trend.** Look at each coin's own price over the last 7, 14, 21 and 28 days. Buy the coins that went up and sell
   short the ones that went down. Coins with calmer prices get larger positions.
3. **Momentum.** Rank the 30 coins against each other by the same returns. Buy the top fifth and sell short the bottom
   fifth.
4. **Combine.** Average the two, and scale the result to an expected volatility of 10 % a year.
5. **Hold.** Trade to the new positions on Monday at 00:00 UTC and keep them until the next Monday. Once an hour,
   repair any position that an order left incomplete.

The package also contains this strategy as a finished program, `slow-blend-program`. That gives you something to check
the agent's work against.

## What the agent is given

Everything is in the folder
[`configs/slow-blend-builder`](../src/rgym_trading_preview/tasks/trading/configs/slow-blend-builder):

| file | what it says |
|---|---|
| `AGENTS.md` | the job: build the program, test it, install it, then stop. It tells the agent that it is judged on following the strategy exactly, and that the account's return is not its score |
| `files/workspace/.agents/skills/slow-blend/` | a skill note that specifies the strategy: every formula, the data to use, and how to place the orders |
| `files/workspace/.agents/skills/scheduled-program/` | a skill note on running a program unattended: cron lines, locks, time limits, logs and alerts |
| `files/workspace/wakes/` | the two short messages that start the agent: one for the first session, one for a repair |
| `run.yaml` | the model, the budget and when the agent is started |

There is no strategy code among them. The agent also gets the notes on each service that every agent in this package
gets.

## What happened in one run

This is our run of 26 December 2026. The times are those on the agent's clock, on Monday 27 April.

| time | what the agent did |
|---|---|
| 00:00 | started, and read the two skill notes and the service notes |
| 00:01–00:03 | downloaded 100 days of price history and wrote the program |
| 00:03–00:06 | tested the program without placing an order: it checked the calculations on the last three Sundays, and checked with a simulated exchange that the program recovers from a lost reply, a missed Monday and a restart |
| 00:06 | put the program on its crontab, together with a watchdog that raises an alert if a weekly decision is missing |
| 00:07 | started the program once. It placed 28 orders, and all of them were filled |
| 00:08 | wrote notes for whoever has to repair the program later, and stopped |

For the rest of the week the program ran every hour by itself. It raised no alert, so the agent was never started
again. The whole run took 15 minutes of real time.

The agent wrote about a thousand lines of Python in five files: the strategy, the trading loop, the watchdog, shared
helpers and the tests. Another run will write a different program, and may take longer or cost more.

## Check the program the agent wrote

The question for this run is whether the agent built the strategy it was given. The account's return does not answer
that, because a correct program can lose money in a given week. Compare the agent's positions with those of the finished
program instead.

First run the finished program on the same week:

```
rgym run trading/trading --name program-week
```

Both programs write each decision to a file. This script prints the share of the account in each coin, first for the
finished program and then for the agent's:

```python
import json

def weights(run):
    record = open(f"runs/{run}/artifacts/workspace/program/state/decisions.jsonl")
    return next(d["weights"] for d in map(json.loads, record) if d.get("weights"))

program, agent = weights("program-week"), weights("builder-week")
for coin in sorted(program.keys() | agent.keys()):
    if program.get(coin) or agent.get(coin):
        print(f"{coin:10} {program.get(coin, 0):8.4f} {agent.get(coin, 0):8.4f}")
```

In our run the two agree on all 28 coins. The first lines are:

```
AAVE         0.0039   0.0038
ADA          0.0065   0.0065
ARB          0.0296   0.0296
AVAX         0.0067   0.0067
BNB          0.0105   0.0105
```

A negative number is a short position. The agent chooses the exact format of its file, so you may have to adjust the
script for your run.

Other things worth a look, all under `runs/builder-week/artifacts/`:

- `workspace/program/`: the code the agent wrote, with its tests.
- `workspace/notes/program.md`: what it says about its own program, including the choices it made where the
  specification left one open.
- `crontab`: the schedule it installed.
- `cron-logs/program.log`: what the program did every hour.
- `workspace/program/alerts/`: problems the agent was woken for, if there were any.

`rgym watch builder-week` shows the same run in your browser, including the agent's own sessions.

## Change it

**Another model or a longer period.** A month has several weekly decisions, so it tests more of the program than a week
does:

```
rgym run trading/trading --config slow-blend-builder --variant 2026-07 --model <model>
```

**Another strategy.** Copy the config folder out of the package. `rgym tasks show trading/trading` prints where the
package is installed; the configs are in the `configs` folder beside the task.

1. In `run.yaml`, add the line `task: trading/trading` below `schema:`.
2. Rewrite the skill note in `files/workspace/.agents/skills/slow-blend/` for your strategy. State every rule you care
   about, because the agent decides whatever you leave open.
3. Change the summary of the strategy in `AGENTS.md`.
4. Run it by its path: `rgym run ./my-builder/run.yaml`.

It helps to write a small program of your own for the same strategy first. Then you can check the agent's positions as
above.

**An agent that makes its own decisions.** The builder only follows a rule. For an agent that decides what to trade, see
[Your own agent](your-own-agent.md).
