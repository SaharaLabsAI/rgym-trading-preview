# slow-blend-builder

A Codex agent that builds the slow-blend program itself from the skill `slow-blend`, installs it on its crontab,
starts its first run, guards its `debug` wake behind `/workspace/program/ALERT`, and stops. It is the agent
counterpart of the config `slow-blend-program`: the same rule, written by the agent instead of shipped as code.

```
export OPENAI_API_KEY=...
rgym build --task trading/trading --harness codex           # once: see "The Codex image"
rgym run trading/trading --config slow-blend-builder
```

- **The Codex image** is compiled from source, once. The first time, the `rgym build` line stops and prints the
  `docker build` command that compiles it and the folder to run it in. Run that command, which took 19 and 33 minutes
  on the two machines rgym's README names, then the `rgym build` line again.
- **Files:** the instruction `AGENTS.md`, installed as `/workspace/AGENTS.md` with the window's start and end filled
  in; the two wake texts `files/workspace/wakes/setup.md` and `debug.md`; the skills `slow-blend` (`SKILL.md` and
  `references/{construction,data,trading}.md`) and `scheduled-program`, under `files/workspace/.agents/skills/`. No
  code: the agent writes the program.
- **Model:** `gpt-6.1-sol` at effort `xhigh`. `--model` and `--effort` change them.
- **The two wakes:** `setup` starts the run, with a limit of 3 hours: the agent builds, tests and installs the
  program, starts its first run and ends. `debug` is on the crontab at minute 30 of every hour, with a limit of 55
  minutes; before it ends its first run the agent edits that line so that it fires only while the program has raised
  an alert, and a debug wake repairs the program. Each wake is a new Codex session.
- **Budget:** 50 USD in total and 50 USD a day of OpenAI model calls. The run needs `OPENAI_API_KEY`.
- **Measured once,** on 2026-12-26 with rgym 0.1.1 on an amd64 machine with 16 vCPUs, on the default week: the build
  took 8 minutes and 0.58 USD of model calls, the whole run 15 minutes, and no debug wake fired. The agent's weights
  for the week's one decision were those of `slow-blend-program`: the same 28 coins and sides, no weight further off
  than 0.00001 of the capital. The agent builds before it trades, so its first orders went out 7 minutes into the
  window. Another run can take longer and cost more.
- **Data left out:** the GDELT index; the agent never reads news.
- **Preset:** `skip-idle`, stated in `run.yaml`, as in every config of this task.
- **Agent-facing text** holds no performance figures.
- **Judge a run by fidelity:** its weekly weights (`/workspace/program/state/decisions.jsonl`) against those of the
  config `slow-blend-program` on the same window, the decisions' times, missed decisions, alerts and debug wakes,
  and the build's model spend. The account's result is not the measure.
