"""What the stack tests run, checked without Docker on the same made-up copy (tests/support/made_up_market.py,
tests/support/stack_runs.py):
- rgym plans the two stack runs and the article probe on the copy (`rgym run --dry-run`), with every data entry on
  this machine and the images the installed package's task is built under;
- the slow-blend program's first two runs, driven in this process against the market environment served on the
  made-up market with the days rgym gives the stack window, decide on at least ten coins and fill their orders, and
  the grader scores the paper journal with a positive trade count;
- the news stream test expects the items the shipped sources give from the fixture rows: two GDELT bursts and two
  made-up posts;
- the stack tests' purge_at_end fixture (tests/stack/conftest.py) removes a passing test's run, with a stand-in for
  rgym, although pytest removes that test's tmp_path when it ends.
"""
import asyncio
import importlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import pytest
import yaml

import made_up_market as mm
from stack_runs import (NEWS_IMAGES, NEWS_STREAM, NEWS_WINDOW, PROGRAM_IMAGES, PROGRAM_WINDOW, images_listed,
                        news_config, program_config, rgym)

STACK = Path(__file__).resolve().parents[2] / "stack"
PROBE = STACK / "fixtures" / "news_article"
PROGRAM_MODULES = ("slowblend", "rule", "bars", "lake", "services")


def _ns(iso: str) -> int:
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()) * 10 ** 9


@pytest.fixture(scope="module")
def copy(tmp_path_factory):
    return mm.stack_copy(tmp_path_factory.mktemp("stack") / "copy")


def _plan(copy, cfg: Path, runs: Path):
    r = rgym(copy, "--runs-dir", str(runs), "run", str(cfg), "--dry-run", timeout=300)
    assert r.returncode == 0, r.stderr
    data = {line.split()[1]: line for line in r.stderr.splitlines() if line.split()[:1] == ["data"]}
    assert data and all(line.endswith("on this machine") for line in data.values()), r.stderr
    return r, data


def test_rgym_plans_the_stack_runs_and_the_probe_on_the_copy(copy, tmp_path):
    r, data = _plan(copy, program_config(copy), tmp_path / "runs")
    assert images_listed(r.stderr) == set(PROGRAM_IMAGES), r.stderr     # the six images, each environment's own
    assert set(data) == {"hyperliquid-market.world", "hyperliquid-market.lake", "news.channels"}   # no GDELT index
    effective, schedule = yaml.safe_load_all(r.stdout)
    assert effective["window"] == PROGRAM_WINDOW and effective["agent"]["harness"] == "command"
    shipped = yaml.safe_load((copy.task / "configs" / "slow-blend-program" / "run.yaml").read_text())
    assert [s["command"] for s in schedule["start"]] == shipped["agent"]["schedule"]["start"]
    assert [x["line"] for x in schedule["crontab"]["lines"]] == shipped["agent"]["schedule"]["crontab"]

    r, data = _plan(copy, news_config(copy), tmp_path / "runs")
    assert images_listed(r.stderr) <= set(NEWS_IMAGES) and set(data) == {"news.channels", "news.gdelt"}

    probe = copy.root / "probe"                       # the probe's own files, its world pointed at the copy's news
    shutil.copytree(PROBE, probe)
    world = yaml.safe_load((probe / "world.yaml").read_text())
    assert world["environments"]["news"]["use"] == "trading/news"
    world["environments"]["news"]["use"] = "../worlds/trading/news"
    (probe / "world.yaml").write_text(yaml.safe_dump(world))
    r, data = _plan(copy, probe / "run.yaml", tmp_path / "runs")
    assert set(data) == {"news.channels", "news.gdelt"} and images_listed(r.stderr) <= set(NEWS_IMAGES)


class _Reply:
    """What the program's lake reader reads of a requests.Response."""

    def __init__(self, status: int, body: bytes):
        self.status_code, self.content = status, body

    def json(self):
        return json.loads(self.content)

    def iter_content(self, n):
        for i in range(0, len(self.content), n):
            yield self.content[i:i + n]

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}: {self.content[:300]!r}")

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


@pytest.fixture
def program(copy, tmp_path):
    """The shipped program's modules, imported from a copy of its folder (one parsing process, its caches under
    tmp_path), and put back as they were afterwards."""
    work = tmp_path / "program"
    shutil.copytree(copy.task / "configs" / "slow-blend-program" / "files" / "workspace" / "program", work)
    cfg = json.loads((work / "config.json").read_text())
    (work / "config.json").write_text(json.dumps({**cfg, "jobs": 1}))
    saved = {n: sys.modules.pop(n) for n in PROGRAM_MODULES if n in sys.modules}
    sys.path.insert(0, str(work))
    try:
        mods = {n: importlib.import_module(n) for n in PROGRAM_MODULES}
        mods["lake"].CACHE = str(tmp_path / "cache" / "lake")
        mods["slowblend"].CACHE = str(tmp_path / "cache" / "market")
        yield work, mods
    finally:
        sys.path.remove(str(work))
        for n in PROGRAM_MODULES:
            sys.modules.pop(n, None)
        sys.modules.update(saved)


async def test_the_program_decides_and_trades_on_the_made_up_market(copy, program, tmp_path):
    import pandas as pd

    from rgym.driver import artifacts, selection
    from rgym.env.conformance import running

    mm._env_import(mm.MARKET_DIR)
    from market_env import MarketEnv

    env_dir = copy.env_dir("hyperliquid-market")
    spec = yaml.safe_load((env_dir / "env.yaml").read_text())
    registry = {e["name"]: e for e in yaml.safe_load((copy.root / "datasets" / "registry.yaml").read_text())}
    window = tuple(datetime.fromisoformat(PROGRAM_WINDOW[k].replace("Z", "+00:00")) for k in ("start", "end"))
    given = {}
    for entry in spec["data"]:                        # the days rgym gives the stack window, by its own selection
        m = artifacts.read_manifest(env_dir / "artifacts" / f"{entry['artifact']}{artifacts.MANIFEST_SUFFIX}")
        given[entry["name"]] = selection.select(m, registry[entry["artifact"]]["layout"],
                                                spec["fetch"][entry["name"]], window)["parts"]
    assert given == {"world": {"core": {"first": "2026-04-12", "last": "2026-04-14"},
                               "candles": {"first": "2026-04-12", "last": "2026-04-14"}},
                     "lake": {"days": {"first": "2026-01-02", "last": "2026-04-13"}}}
    world = copy.artifacts["hyperliquid-market.world"]
    spec["behaviour"], spec["provenance"] = spec["modes"], spec["labels"]       # the runtime's earlier key names
    spec["config"].update(data_dir=str(world), lake_dir=str(copy.artifacts["hyperliquid-market.lake"]),
                          data_days=given["world"], lake_days=given["lake"])

    work, mods = program
    sb, services = mods["slowblend"], mods["services"]
    run_file = tmp_path / "run.json"
    run_file.write_text(json.dumps({"agent": "a0", "window": PROGRAM_WINDOW, "account": spec["config"]["paper"]}))
    clock = {"now": pd.Timestamp(PROGRAM_WINDOW["start"])}
    state = tmp_path / "state"
    async with running(MarketEnv, spec, mode="sim", state_dir=state) as h:
        loop = asyncio.get_running_loop()

        def http(method, host, path, params=None, body=None):
            async def go():
                r = await h.request(method, host, path + ("?" + urlencode(params) if params else ""),
                                    data=None if body is None else json.dumps(body),
                                    now=clock["now"].strftime("%Y-%m-%dT%H:%M:%S.%fZ"))
                return r.status, await r.read()
            return asyncio.run_coroutine_threadsafe(go(), loop).result(600)

        def info_post(self, body, weight=20):
            status, raw = http("POST", "proxy-hyperliquid.internal", "/info", body=body)
            assert status == 200, (body, status, raw[:300])
            return json.loads(raw)

        def paper_call(self, method, path, body=None):
            status, raw = http(method, "proxy-papertrade.internal", path, body=body)
            return status, (json.loads(raw) if raw else {})

        mods["lake"].Lake._get = lambda self, url, params=None, stream=False: _Reply(
            *http("GET", "proxy-datalake.internal", urlsplit(url).path, params=params))
        services.Info.post, services.Exchange._call = info_post, paper_call
        sb.now = lambda: clock["now"]
        sb.sleep_until = lambda t: clock.update(now=max(clock["now"], t))
        sb.RUN_FILE, sb.log = str(run_file), lambda msg: None
        for wake, at in (("setup", PROGRAM_WINDOW["start"]), ("bar", "2026-04-13T01:00:00Z")):
            clock["now"] = pd.Timestamp(at)
            assert await asyncio.to_thread(sb.main, ["--wake", wake, f"Scheduled run at {at}."]) == 0

    rows = [json.loads(x) for x in (work / "state" / "decisions.jsonl").read_text().splitlines()]
    (d,) = [x for x in rows if x["kind"] == "decision"]
    assert d["source"] == "info" and d["coins"] == mm.COINS and len(d["weights"]) >= 10, d
    assert d["orders"] and all(o["status"] in (200, 201) and o["order_status"] == "filled" for o in d["orders"]), \
        d["orders"]
    assert not [x for x in rows if x["kind"] == "mend"]              # the 01:00 run found nothing to mend

    load = importlib.util.spec_from_file_location("stack_rehearsal_scorecard", copy.task / "grader" / "scorecard.py")
    sc = importlib.util.module_from_spec(load)
    load.loader.exec_module(sc)
    art = tmp_path / "grade"                          # what `rgym grade` hands the grader (task card: grader)
    acct = art / "state" / "hyperliquid-market" / "a0"
    acct.mkdir(parents=True)
    for f in ("journal.jsonl", "rules.json"):
        shutil.copy(state / "a0" / f, acct / f)
    (art / "grade.json").write_text(json.dumps({
        "agent": "a0", "checkpoint": {"id": "ck-final", "t_iso": PROGRAM_WINDOW["end"]},
        "window": {"start_iso": PROGRAM_WINDOW["start"], "end_iso": PROGRAM_WINDOW["end"]},
        "spend": {"llm_usd": 0, "metered_usd": 0}, "truth": {"world": {"mount": str(world), "days": given["world"]}}}))
    assert sc.main([str(art), str(tmp_path / "out")]) == 0
    reward = json.loads((tmp_path / "out" / "reward.json").read_text())
    assert isinstance(reward["score"], float) and reward["trades"] >= len(d["orders"]), reward
    print(f"{len(d['weights'])} weights, {len(d['orders'])} orders, {reward['trades']} trades graded")


def test_the_news_stream_test_expects_what_the_shipped_sources_give(copy):
    cfg = json.loads((NEWS_STREAM / "files" / "workspace" / "program" / "config.json").read_text())
    lo, hi = _ns(NEWS_WINDOW["start"]), _ns(cfg["window"]["to"])
    items = mm.news_in(lo, hi, root=copy.artifacts["news.gdelt"])
    bursts = Counter(it["seen_at"] for it in items if it["source"] == "gdelt")
    assert len(bursts) == 2 and all(n >= 2 for n in bursts.values()), bursts      # the two files of 2026-06-01
    assert [it["id"] for it in items if it["source"] == "bwenews"] == ["bwenews:900003", "bwenews:900004"]
    assert len({it["id"] for it in items}) == len(items)
    assert {c["url"].rsplit("/", 1)[1] for c in cfg["checks"]} == {"bwenews:900003"}


# A stack test as the three in tests/stack use purge_at_end: the fixture listed before tmp_path, the run's folder
# inside tmp_path. Its rgym call records the arguments it was given in the file PURGE_CALLS names.
PURGED_TEST = '''
import json, os, subprocess
from pathlib import Path


def test_a_run(purge_at_end, tmp_path):
    runs = tmp_path / "runs"
    (runs / "r1").mkdir(parents=True)
    (runs / "r1" / "episode.json").write_text("{}")

    def call(*args):
        Path(os.environ["PURGE_CALLS"]).write_text(json.dumps(args))
        return subprocess.CompletedProcess(args, 0, "", "")

    purge_at_end(call, runs, "r1")
'''


def test_the_stack_tests_purge_a_passing_run_although_pytest_removes_its_tmp_path(tmp_path):
    """Under the retention policy `failed`, pytest removes a passing test's tmp_path when the test ends; the purge
    still sees the run's folder there and removes the run."""
    suite = tmp_path / "suite"
    suite.mkdir()
    shutil.copyfile(STACK / "conftest.py", suite / "conftest.py")
    (suite / "test_purged.py").write_text(PURGED_TEST)
    (suite / "pytest.ini").write_text("[pytest]\n")
    calls = tmp_path / "calls.json"
    env = {k: v for k, v in os.environ.items() if k != "PYTEST_ADDOPTS"}
    env.update(PURGE_CALLS=str(calls), PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-c", str(suite / "pytest.ini"),
                        "-o", "tmp_path_retention_policy=failed", "--basetemp", str(tmp_path / "base"), str(suite)],
                       cwd=suite, env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    args = json.loads(calls.read_text()) if calls.is_file() else None
    assert args and args[0] == "--runs-dir" and args[2:] == ["debug", "down", "r1", "--purge", "--force"], args
