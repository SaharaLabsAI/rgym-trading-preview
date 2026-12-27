# Your own agent

An agent for this package is a folder with two files: a run config, which says what to start, and an instruction, which
says what the job is. This page gives a small one that you can copy, run and change.

## The files

```
my-agent/
├── run.yaml
└── AGENTS.md
```

`run.yaml`:

```yaml
schema: rgym/run/v1
task: trading/trading
variant: week-2026-04-27                # the period
clock: {preset: skip-idle}              # skip the time when the agent is waiting
agent:
  harness: codex                        # or claude-code, opencode, hermes
  model: gpt-6.1-sol
  effort: medium
  schedule:
    first_run: start                    # start the agent once, at the beginning
    wakes:
      - {id: start, limit: window, message: null}
  assets:
    instruction: ./AGENTS.md
environments:
  news: {data: {gdelt: false}}          # crypto headlines only; see "News" below
budgets: {openai: {budget_usd: 10, budget_usd_per_day: 10}}
```

`AGENTS.md`:

```markdown
# Your job

You manage a paper trading account of 50,000 USDC on Hyperliquid's perpetual futures, from {{window.start}} to
{{window.end}}. Grow the account and keep its losses small.

The notes in `/workspace/reference/` describe the services you can call: market data, the exchange that holds your
account, market history, news, and your own model budget. Read them first.

You decide when to work. This session ends when you finish your turn, and nothing starts you again unless you arrange
it. To do that, add a line to your crontab that runs `cd {{workdir}} && {{run}} "<what to do then>"`. Each new session
starts without memory of the last one, so keep what it needs to know in `/workspace/notes/`.

You have {{budget_usd}} for model calls over the whole period ({{prices}}).
```

ReLiveGym fills in the words in double braces when the run starts. `{{run}}`, for example, becomes the command that
starts a new Codex session.

## Run it

Check the config first. This needs no Docker, no data and no key:

```
rgym run ./my-agent/run.yaml --dry-run
```

Then run it:

```
export OPENAI_API_KEY=<your key>
rgym build --task trading/trading --harness codex
rgym run ./my-agent/run.yaml --name my-agent-1
rgym watch my-agent-1
```

The cost depends on how often your agent decides to work. The run stops calling the model when the budget is spent.

## Look around first

You can open a shell on the agent's computer and call the services yourself, without a model:

```
rgym bash --task trading/trading --no-grade
```

The shell always includes the headlines from news sites worldwide, so the first time it asks to download those too
(15 GB).

Ask for the price of BTC, and buy a little on the paper exchange:

```
agent@devbox:/workspace$ date -u
Mon Apr 27 00:00:25 UTC 2026
agent@devbox:/workspace$ curl -s https://proxy-hyperliquid.internal/info -H 'Content-Type: application/json' -d '{"type":"allMids"}' | jq -r .BTC
78639.5
agent@devbox:/workspace$ curl -s https://proxy-papertrade.internal/v1/orders -H 'Content-Type: application/json' -d '{"coin":"BTC","side":"buy","size":"0.01","type":"market"}' | jq -c '.order | {coin, side, status, filled_size, avg_fill_px}'
{"coin":"BTC","side":"buy","status":"filled","filled_size":"0.01","avg_fill_px":"78664"}
```

Then let a day pass, which takes a moment:

```
agent@devbox:/workspace$ sleep 1d; date -u
Tue Apr 28 00:00:41 UTC 2026
```

Every service now answers as of 28 April. `curl -s https://proxy-papertrade.internal/v1/account | jq` shows the position
with the funding it has paid since. Type `exit` to leave.

## Compare runs

Run the same config several times before you draw a conclusion. The same agent can end the same month with very different
results.

```
for i in 1 2 3; do rgym run ./my-agent/run.yaml --variant 2026-07 --name my-agent-july-$i --yes; done
```

After each run, these files in `runs/<name>/` tell you what happened:

| file | what it holds |
|---|---|
| `grades/ck-final/verifier/reward.json` | the result: return, largest loss from a peak, fees, funding, number of trades |
| `grades/ck-final/verifier/curve.csv` | the account's value over time |
| `grades/ck-final/verifier/orders.jsonl`, `fills.jsonl` | every order and every fill |
| `artifacts/workspace/` | the agent's files, with its notes and any code it wrote |

To change only the model, add `--model <model>` to the command. A run with the ready-made strategy on the same period
(`rgym run trading/trading --variant 2026-07`) gives you a baseline.

## Change it

**Another provider.** For Claude Code, set `harness: claude-code`, choose a Claude model, name the budget `anthropic`
and export `ANTHROPIC_API_KEY`. OpenRouter works with OpenCode.

**News.** The two lines from `environments` on leave out the headlines from news sites worldwide, which are a large
extra download. Remove them to include the headlines.

**A program without a model.** Set `harness: command` and give the commands to start. The config of the ready-made
strategy,
[`slow-blend-program`](../src/rgym_trading_preview/tasks/trading/configs/slow-blend-program/run.yaml), is an example.

**Files.** `assets: {files: [./files]}` copies a folder into the agent's computer. A file
`files/workspace/tools/risk.py` arrives at `/workspace/tools/risk.py`. Nothing can be installed during a run; Python
with numpy, pandas, scipy, pyarrow, requests and the Hyperliquid SDK is already there.

[How an agent is packed](https://github.com/SaharaLabsAI/ReLiveGym/blob/main/docs/agent-packing.md) explains how these files
reach the agent's computer. ReLiveGym's [run config reference](https://github.com/SaharaLabsAI/ReLiveGym/blob/main/docs/reference/run-config.md)
lists every setting.
