# slow-blend-builder

A Codex agent that writes the slow-blend program itself from a written specification, tests it, puts it on its crontab
and stops. It is started again only if the program raises an alert.

```
export OPENAI_API_KEY=<your key>
rgym build --task trading/trading --harness codex
rgym run trading/trading --config slow-blend-builder
```

[The slow-blend builder](../../../../../../docs/slow-blend-builder.md) follows a run from start to end and shows how to
check the result.

- **Files:** `AGENTS.md`, the job, is installed as `/workspace/AGENTS.md` with the period filled in. Under
  `files/workspace/` are the two messages that start the agent (`wakes/setup.md` and `wakes/debug.md`) and the skills
  `slow-blend` and `scheduled-program` (`.agents/skills/`). There is no strategy code.
- **Sessions:** `setup` starts once, at the beginning, and may take up to 3 hours. `debug` is on the crontab at minute
  30 of every hour. Before the agent ends its first session, it guards that line so that it runs only while
  `/workspace/program/ALERT` exists. Every session starts without memory of the last.
- **Model:** `gpt-6.1-sol` at effort `xhigh`. `--model` and `--effort` change them.
- **Budget:** 50 USD of model calls in total and per day. `--budget` changes it.
- **How to judge a run:** compare its weekly weights in `/workspace/program/state/decisions.jsonl` with those of
  `slow-blend-program` on the same period, and look for missed decisions and alerts. The account's return is not the
  measure.
