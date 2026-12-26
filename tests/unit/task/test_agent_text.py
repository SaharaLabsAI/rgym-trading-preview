"""No text an agent starts a run with says that the time of the run is made by the framework.

An agent must behave as it would on a live system. The files a run copies into its workspace (the task's starting
files, each shipped config's file tree, the builder's skills and wake texts, the program's own files) and each
config's instruction are read here, hidden folders included. The services' own answers (GET / of each host, error
texts) are checked by the environments' tests; the environments' one-line summaries are read here too.
"""
import re

import yaml

from clock_words import CLOCK
from made_up_content import PACKAGE

TASK = PACKAGE / "tasks" / "trading"
# the shared words, and the other ways to say that time is not the wall clock's
WORDS = re.compile(CLOCK.pattern + r"|\breplay|\bvirtual (?:time|date|clock)|fast[- ]?forward|skip[- ]idle|accelerat"
                   r"|\bfrozen (?:clock|time)|\btime (?:may|can|will|might) (?:jump|skip)", re.IGNORECASE)


def agent_facing():
    """The task's starting files, every config's file tree and every config's instruction, hidden files included."""
    found = [p for p in (TASK / "assets").rglob("*") if p.is_file()]
    for config in sorted((TASK / "configs").iterdir()):
        found += [p for p in (config / "files").rglob("*") if p.is_file() and "__pycache__" not in p.parts]
        found += [p for p in config.glob("AGENTS.md")]
    return found


def test_no_starting_file_skill_wake_text_or_program_file_mentions_a_clock():
    texts = agent_facing()
    rel = {p.relative_to(TASK).as_posix() for p in texts}
    # what must be among them: the reference notes, the builder's instruction, a hidden skill, a wake text, the program
    assert {"assets/common/workspace/reference/paper_exchange_api.md", "configs/slow-blend-builder/AGENTS.md",
            "configs/slow-blend-builder/files/workspace/.agents/skills/slow-blend/SKILL.md",
            "configs/slow-blend-builder/files/workspace/wakes/setup.md",
            "configs/slow-blend-program/files/workspace/program/run"} <= rel
    hits = [f"{p.relative_to(TASK)}:{n}: {line.strip()}" for p in texts
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if WORDS.search(line)]
    assert not hits, "\n".join(hits)


def test_the_environments_summaries_mention_no_clock():
    for env_yaml in sorted((PACKAGE / "envs").glob("*/env.yaml")):
        summary = yaml.safe_load(env_yaml.read_text(encoding="utf-8"))["summary"]
        assert summary and not WORDS.search(summary), env_yaml.parent.name
