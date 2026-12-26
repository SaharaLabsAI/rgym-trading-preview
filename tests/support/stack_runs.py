"""The stack tests' runs, made as a user makes them: run configs written into a made-up copy of the content
(made_up_market.stack_copy), and rgym's command line run in the copy's root folder, so that rgym reads the copy's
registry (`./datasets`), with the copy's host variables, its own data folder and no model provider's key.

    program_config(copy) -> Path       the shipped slow-blend-program config with the stack window (PROGRAM_WINDOW)
    news_config(copy) -> Path          the news environment alone (a world file, no task, no grade) with the stream
                                       program of tests/stack/fixtures/news_stream (NEWS_WINDOW)
    rgym(copy, *args, timeout=...)     -> subprocess.CompletedProcess of `rgym <args>`
    images_listed(stderr)              the image tags a dry run lists
    PROGRAM_IMAGES, NEWS_IMAGES        the images each run needs, each with the command that builds it

The program's window is Monday 2026-04-13 00:00 to Tuesday 06:00 UTC: the program's first run takes Sunday's row from
the info API (the program reads a day from the lake once the next day is an hour old), and it reads Sunday from the
lake by its first hourly run, so both of its data paths run.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

from made_up_market import PREFIX, StackCopy

ROOT = Path(__file__).resolve().parents[2]
NEWS_STREAM = ROOT / "tests" / "stack" / "fixtures" / "news_stream"
PROGRAM_WINDOW = {"start": "2026-04-13T00:00:00Z", "end": "2026-04-14T06:00:00Z"}
NEWS_WINDOW = {"start": "2026-06-01T00:00:00Z", "end": "2026-06-01T01:00:00Z"}
# The model providers' key variables: a stack run starts with none of them set
PROVIDER_KEYS = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY")

BUILD_RGYM = "`rgym build`"
BUILD_TASK = f"`rgym build --task {PREFIX}/trading --harness command`"
PROGRAM_IMAGES = {
    "rgym-core:dev": BUILD_RGYM,
    "rgym-agent-base:dev": BUILD_RGYM,
    f"rgym-agent-{PREFIX}.trading-command:dev": BUILD_TASK,       # the task's layer on the agent base image
    f"rgym-world-{PREFIX}-hyperliquid-market:dev": BUILD_TASK,    # the market environment's image
    f"rgym-world-{PREFIX}-news:dev": BUILD_TASK,                  # the news environment's image
    f"rgym-grader-{PREFIX}.trading:dev": BUILD_TASK,              # the task's grader
}
NEWS_IMAGES = {k: v for k, v in PROGRAM_IMAGES.items()
               if k in ("rgym-core:dev", "rgym-agent-base:dev", f"rgym-world-{PREFIX}-news:dev")}


def program_config(copy: StackCopy, window: dict = PROGRAM_WINDOW) -> Path:
    """The task's shipped config `slow-blend-program` as a run config of the copy's task: the same schedule, files,
    clock and data, with `window` in place of the variant's."""
    cfg = yaml.safe_load((copy.task / "configs" / "slow-blend-program" / "run.yaml").read_text(encoding="utf-8"))
    assert cfg["agent"]["assets"]["files"] == ["./files"], cfg["agent"]["assets"]
    cfg = {"schema": cfg.pop("schema"), "name": "stack-program", "task": f"./tasks/{PREFIX}/trading", **cfg,
           "window": dict(window)}
    cfg["agent"]["assets"]["files"] = ["task:configs/slow-blend-program/files"]     # paths in a config are read
    out = copy.root / "stack-program.yaml"                                          # against its own folder
    out.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    return out


def news_config(copy: StackCopy, window: dict = NEWS_WINDOW) -> Path:
    """A world of the copy's news environment and the default one, and a run config of it: the command harness
    starts the stream program once (its files: tests/stack/fixtures/news_stream/files, copied beside the config)."""
    files = copy.root / "news-stream-files"
    if not files.exists():
        shutil.copytree(NEWS_STREAM / "files", files)
    world = {"schema": "rgym/world/v1",
             "environments": {"news": {"use": f"./worlds/{PREFIX}/news", "capture": {"store_bodies": "full"}},
                              "web": {"use": "web"}}}
    (copy.root / "stack-news-world.yaml").write_text(yaml.safe_dump(world, sort_keys=False), encoding="utf-8")
    cfg = {"schema": "rgym/run/v1", "name": "stack-news", "world_file": "./stack-news-world.yaml",
           "window": dict(window), "clock": {"preset": "skip-idle"},
           "agent": {"harness": "command",
                     "schedule": {"start": ["cd /workspace && program --wake stream "
                                            ">>/home/agent/cron-logs/program.log 2>&1"]},
                     "assets": {"files": ["./news-stream-files"]}}}
    out = copy.root / "stack-news.yaml"
    out.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    return out


def rgym_command() -> list[str]:
    """rgym's command line as installed beside this Python, else on PATH."""
    beside = Path(sys.executable).parent / "rgym"
    found = str(beside) if beside.is_file() else shutil.which("rgym")
    if found is None:
        raise FileNotFoundError("no rgym command beside this Python or on PATH: install rgym first (README.md)")
    return [found]


def run_env(copy: StackCopy) -> dict[str, str]:
    """The environment of an rgym command on the copy: this process's, with no provider key, the copy's host
    variables and a data folder of the copy's own."""
    env = {k: v for k, v in os.environ.items() if k not in PROVIDER_KEYS}
    env.update(copy.env)
    env["RGYM_DATA_ROOT"] = str(copy.root / "data-root")
    return env


def rgym(copy: StackCopy, *args: str, timeout: float = 600) -> subprocess.CompletedProcess:
    """`rgym <args>` in the copy's root folder (run_env), its output captured as text."""
    return subprocess.run([*rgym_command(), *args], cwd=copy.root, env=run_env(copy), capture_output=True,
                          text=True, timeout=timeout)


def images_listed(stderr: str) -> set[str]:
    """The image tags in the `image` lines a dry run prints, with the local tag `:dev` that rgym builds."""
    tags = set()
    for line in stderr.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "image":
            tags.add(parts[1] if ":" in parts[1] else parts[1] + ":dev")
    return tags
