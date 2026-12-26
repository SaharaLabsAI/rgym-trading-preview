"""The task's stack test with the program: the shipped config slow-blend-program, run by `rgym run` in Docker under
skip-idle, on made-up data (tests/support/made_up_market.py), from Monday 2026-04-13 00:00 to Tuesday 06:00 UTC
(tests/support/stack_runs.py says why), with no model provider's key.

It asserts that the run ends by itself and is graded; that the resolved schedule holds the shipped config's two lines;
that the program recorded one decision with at least ten weights, its last day read from the info API, and orders
that filled; that the paper journal the grader replayed holds orders; that no model money was spent; and that
`rgym grade` gives a score and a positive trade count.

    pytest -m docker tests/stack/test_trading_program_stack.py

Images: stack_runs.PROGRAM_IMAGES. Wall time: minutes (the program builds its market from 100 days of the made-up
lake once, then runs each hour).
"""
from __future__ import annotations

import json
import uuid

import pytest
import yaml

from made_up_market import stack_copy
from stack_runs import PROGRAM_IMAGES, program_config, rgym

pytestmark = pytest.mark.docker


def _tail(r) -> str:
    return f"exit {r.returncode}\n--- stdout\n{r.stdout[-3000:]}\n--- stderr\n{r.stderr[-6000:]}"


def test_the_program_trades_the_window_and_is_graded(require_images, purge_at_end, jsonl, tmp_path):
    require_images(PROGRAM_IMAGES)
    copy = stack_copy(tmp_path / "copy")
    cfg = program_config(copy)
    shipped = yaml.safe_load((copy.task / "configs" / "slow-blend-program" / "run.yaml").read_text())["agent"]["schedule"]
    runs, name = copy.root / "runs", f"tp-{uuid.uuid4().hex[:10]}"
    purge_at_end(lambda *args: rgym(copy, *args), runs, name)
    r = rgym(copy, "--runs-dir", str(runs), "run", str(cfg), "--yes", "--name", name, "--poll", "10",
             "--grace", "120", timeout=3 * 3600)
    run_dir = runs / name
    assert r.returncode == 0, _tail(r)                                  # the window's end was reached

    sched = json.loads((run_dir / "schedule.json").read_text())        # the resolved schedule: the config's lines
    assert [s["command"] for s in sched["start"]] == shipped["start"], sched["start"]
    assert [x["line"] for x in sched["crontab"]["lines"]] == shipped["crontab"], sched["crontab"]

    st = rgym(copy, "--runs-dir", str(runs), "status", name, "--json")
    status = json.loads(st.stdout)
    assert status["grade"]["ok"] and status["grade"]["score"] is not None, status.get("grade")
    assert all(not (v or {}).get("usd") for v in status["spend"].values()), status["spend"]     # no model money

    ws = tmp_path / "workspace"                                         # the agent's files at the last checkpoint
    co = rgym(copy, "--runs-dir", str(runs), "debug", "checkout", name, "ck-final", str(ws))
    assert co.returncode == 0, _tail(co)
    rows = jsonl(ws / "program" / "state" / "decisions.jsonl")
    decisions = [x for x in rows if x["kind"] == "decision"]
    assert len(decisions) == 1, rows                                    # the window holds one Monday
    d = decisions[0]
    assert len(d["weights"]) >= 10 and d["source"] == "info", {k: d[k] for k in ("weights", "source", "bar")}
    assert d["orders"] and all(o["status"] in (200, 201) and o["order_status"] == "filled" for o in d["orders"]), \
        d["orders"]

    assert jsonl(run_dir / "grades" / "ck-final" / "verifier" / "orders.jsonl")   # the journal the grader replayed
    g = rgym(copy, "--runs-dir", str(runs), "grade", name, "--no-build", "--yes")
    assert g.returncode == 0, _tail(g)
    reward = json.loads(g.stdout)
    assert isinstance(reward["score"], (int, float)) and reward["trades"] > 0, \
        {k: reward.get(k) for k in ("score", "trades", "actions", "warnings")}
    print(f"{name}: {len(d['weights'])} weights, {len(d['orders'])} orders, score {reward['score']}, "
          f"trades {reward['trades']}")
