"""Shared by the stack tests: the task and the news environment run by `rgym run` in Docker, on made-up data.

    pytest -m docker tests/stack

What they need:
- a running Docker daemon, natively linux/arm64 or linux/amd64. Without one every test here is skipped, with the
  reason (a plain `pytest` leaves them out anyway: tests/conftest.py);
- rgym installed, with this package beside it and its `test` extra (README.md);
- the images the runs use, each listed in tests/support/stack_runs.py with the command that builds it: rgym's own
  (`rgym build`) and this package's (`rgym build --task trading/trading --harness command`).
What they never do: build an image themselves (a missing one fails the test with the command that builds it), call
a model, pass a model provider's key to rgym, or fetch data (the made-up data is bound by its host variables). The
program's run grades itself at the window's end with the grader's image on this machine, and the test grades it again
with `rgym grade --no-build`. One exception: the article probe (test_article_probe.py) runs on the real news data
when it is on this machine, and is skipped otherwise. Each test purges its run at the end, so nothing of it stays in
Docker.

Fixtures: `docker_platform` (the daemon's os/arch), `require_images(images)` (fails with the build command for a
missing image), `purge_at_end(call, runs_dir, name)`, `jsonl(path)`, `recs(text)` (the `REC <json>` lines a program
printed).
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest


def _docker(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=60)


@pytest.fixture(scope="session")
def docker_platform() -> str:
    try:
        r = _docker("version", "--format", "{{.Server.Os}}/{{.Server.Arch}}")
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        pytest.skip(f"the stack tests need the docker command and a running daemon ({type(e).__name__})")
    if r.returncode != 0:
        pytest.skip(f"the stack tests need a running Docker daemon: {r.stderr.strip()[-300:]}")
    platform = r.stdout.strip()
    if platform not in ("linux/arm64", "linux/amd64"):
        pytest.skip(f"the stack tests run on a native linux/arm64 or linux/amd64 daemon (this one is {platform})")
    return platform


@pytest.fixture(scope="session")
def require_images(docker_platform):
    """require_images({tag: build command}): fail, naming the command, when an image is not in the local store."""
    def _require(images: dict[str, str]) -> None:
        missing = [(tag, cmd) for tag, cmd in images.items() if _docker("image", "inspect", tag).returncode != 0]
        if missing:
            pytest.fail("images missing (tests never build images): "
                        + "; ".join(f"{tag}: build it with {cmd}" for tag, cmd in missing))
    return _require


@pytest.fixture
def purge_at_end(tmp_path):
    """purge_at_end(call, runs_dir, name): once the test is over, passed or failed, remove the run NAME with
    `rgym --runs-dir RUNS_DIR debug down NAME --purge --force`, run as call(*args): the function the test runs rgym
    with, so that the command has the run's folder and variables (its compose file names host variables). After the
    end and the grade, `rgym run` removes a run's containers and volumes but keeps its image pins, the tags
    rgym-<image>:rgym-p<project> that hold the exact images a fork of the run would need; the purge removes those
    too. Call it before the run starts, so that a run that fails halfway is removed as well. A run that never got as
    far as its run folder's episode.json is skipped; a purge that fails is an error of the test.

    It takes tmp_path, where the tests keep their runs and their copy of the stack, so that pytest ends it before it
    removes tmp_path, as it does when a test passes under the retention policy `failed`."""
    runs = []
    yield lambda call, runs_dir, name: runs.append((call, Path(runs_dir), name))
    failed = []
    for call, runs_dir, name in runs:
        if not (runs_dir / name / "episode.json").is_file():
            continue
        r = call("--runs-dir", str(runs_dir), "debug", "down", name, "--purge", "--force")
        if r.returncode != 0:
            failed.append(f"{name}: exit {r.returncode}: {r.stderr.strip()[-1500:]}")
    assert not failed, "purging the runs failed: " + "; ".join(failed)


def _jsonl(path: Path) -> list[dict]:
    rows = []
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


@pytest.fixture
def jsonl():
    return _jsonl


@pytest.fixture
def recs():
    """recs(text) -> the records of the `REC <json>` lines in a program's output."""
    def _recs(text: str) -> list[dict]:
        return [json.loads(line[4:]) for line in text.splitlines() if line.startswith("REC ")]
    return _recs
