---
name: scheduled-program
description: How a program runs on its own in this sandbox - crontab lines, locks, time limits, logs, alerts and the guarded debug wake, and testing without placing orders. Use it to install, check or repair the trading program's schedule.
---

# A program on the crontab

## The crontab

- The crontab is yours: `crontab -l` shows it, `crontab <file>` replaces it. Edit a copy and install it:
  `crontab -l > /tmp/crontab.new`, edit `/tmp/crontab.new`, `crontab /tmp/crontab.new`, then `crontab -l` to check.
- Keep its first lines, `SHELL=/bin/bash` and `PATH=/usr/local/bin:/usr/bin:/bin`, and the `debug` line that starts
  you (AGENTS.md says how it must be guarded). Change nothing else in the `debug` line.
- Each line is five time fields (minute, hour, day of month, month, day of week; UTC) and a command run by bash, from
  your home folder, with only those variables set: `cd /workspace` first and use full paths. A `%` in a command is a
  line break to cron: write `\%`, or keep such commands in a script.

## The program's lines

One line per kind of firing, each with its own lock, a time limit and the log:

```
0 * * * * cd /workspace && flock -n /home/agent/.program.lock timeout -s INT -k 60 3540 /usr/bin/python3 /workspace/program/run.py --firing hourly >>/home/agent/cron-logs/program.log 2>&1
```

- `flock -n <lock>`: a firing that starts while the previous one still holds the lock exits at once (status 1, or
  the code given with `-E`). Use your own lock file, never `/home/agent/.codex-cron.lock` (Codex's).
- `timeout -s INT -k 60 <seconds>`: at the limit the firing gets SIGINT (`KeyboardInterrupt` in Python), and SIGKILL
  60 s later. Choose a limit below the time to the line's next firing.
- The log `/home/agent/cron-logs/program.log` is collected with the run. Start each firing's output with a line
  saying what it is and when; end it with its outcome.
- One hourly line at minute 0 is enough for this rule: its firing makes the decision when one is due (the entry, a
  Monday, a missed one), otherwise mends, and on Sundays from 01:00 builds Monday's history. The entry's firing, which
  builds the history first, takes minutes; the others take seconds.
- A process left running after its firing works but costs: detach it (`start_new_session=True`, no inherited file
  descriptors beyond 0-2, or it keeps the `flock` lock and every later firing skips), and make sure it exits before
  the period ends.

## Quick decisions

A decision's orders go out when its computing ends, into the market as it is then: keep a Monday decision to a few
seconds (the history cached under `/tmp` the day before, only Sunday's row fetched at the decision).

## Alerts

The program raises an alert by writing `/workspace/program/ALERT` (appending when it already exists): the UTC time,
what failed, the firing, and where to look (log lines, a traceback). Ways to make that hold:
- the entry point catches every exception (and `KeyboardInterrupt`, the time limit's SIGINT) at the top, writes the
  alert, and exits non-zero;
- the code that sends orders raises an alert when the exchange refuses one the rule needs;
- a **watchdog**, its own cron line every 15 minutes, light (no pandas), with its own short time limit: from the
  times in `trading.md`, it raises an alert when the entry, or the latest Monday decision, should have been made more
  than 15 minutes ago and is not in `state/decisions.jsonl`. It catches a program that crashed hard, hung, or never
  started.
- an alert is raised once per fault, not once a minute: append to an open alert rather than writing a new one each
  time, and let the watchdog skip a fault the open alert already names.

The guarded `debug` line wakes you within the hour while `ALERT` exists.

## Testing without trading

- The paper exchange holds the account the run is judged on. A test may read it (`GET`), never change it: no `POST`
  or `DELETE` to `proxy-papertrade.internal` outside the program's real firings. Give the program a dry-run switch
  that builds the decision and prints the orders it would send, and use it.
- Tests write to their own folder (for example `/tmp/program-test/`), never to `/workspace/program/state/`: a test
  decision left there would be taken for a real one.
- Run a firing by hand as cron would, in a clean environment:
  `env -i HOME=/home/agent PATH=/usr/local/bin:/usr/bin:/bin bash -c '<the line's command>'`, with the dry-run switch
  on. Check its log lines and exit status. The entry's real firing is run the same way, without the switch.
- After installing the lines, check `crontab -l` once more: the header, the guarded `debug` line, and the program's
  lines, each with its lock, limit and log.
