"""The task's files as rgym reads them: which days of the market data and the lake a run is given (the registry's
layouts with the market environment's `fetch`), the run file the programs read, and the grader's truth. Everything
is computed by rgym's own code (rgym.driver.selection, rgym.driver.artifacts, rgym.manifest) on made-up manifests,
the committed made-up fixtures and a copy of the content bound to made-up artifacts. No Docker, no data.
"""
from datetime import date, datetime, timedelta, timezone

import pytest
import yaml

from made_up_content import PACKAGE, content_copy
from rgym import manifest
from rgym.driver import artifacts, selection

FIXTURES = PACKAGE.parents[1] / "tests" / "fixtures" / "market"
ENV = yaml.safe_load((PACKAGE / "envs" / "hyperliquid-market" / "env.yaml").read_text(encoding="utf-8"))
REGISTRY = {e["name"]: e for e in yaml.safe_load((PACKAGE / "datasets" / "registry.yaml").read_text(encoding="utf-8"))}
ARTIFACT = {e["name"]: e["artifact"] for e in ENV["data"]}        # data entry -> artifact name
LAYOUT = {entry: REGISTRY[name]["layout"] for entry, name in ARTIFACT.items()}
WEEK = (datetime(2026, 4, 27, tzinfo=timezone.utc), datetime(2026, 5, 4, tzinfo=timezone.utc))


def made_up_manifest(paths):
    """A manifest of made-up rows for `paths`, in the shape rgym's pack writes (the bytes are never read here)."""
    return {"files": [{"path": p, "size": 1, "sha256": "0" * 64} for p in sorted(paths)]}


def days(first: date, last: date):
    while first <= last:
        yield first
        first += timedelta(days=1)


@pytest.mark.parametrize("entry, folder", [("world", "world_two_coins_users"),
                                           ("lake", "lake_store_tiny/from_trades")])
def test_the_layouts_cover_the_committed_fixture_artifacts_and_fetch_names_every_stream(entry, folder):
    """The fixtures were written by the same builders as the public data: every file is a base file or a day file
    of the registry's layout, and every stream they hold belongs to a part of the environment's fetch."""
    base, by_stream, problems = selection.classify(artifacts.pack(FIXTURES / folder), LAYOUT[entry])
    assert not problems and base and by_stream
    parts = ENV["fetch"][entry]
    named = {s for p in parts.values() if p["streams"] != "*" for s in p["streams"]}
    assert set(by_stream) <= named or any(p["streams"] == "*" for p in parts.values())
    assert not selection.fetch_problems(parts)


def test_the_week_variant_is_given_the_days_of_the_fetch_rule():
    """Core streams from the day before the window through the day that holds its end (the grade reads it); the
    1-minute candles and the lake from the first day through the window's last day; other accounts' rows only when
    a run config switches them on, seven days back."""
    streams = [s for p in ENV["fetch"]["world"].values() for s in p["streams"]]
    world = made_up_manifest(["meta.json", "build.json", "api/candles_1h.jsonl.zst"]
                             + [f"{s}/{d:%Y%m%d}.{ext}" for s in streams for d in days(date(2026, 1, 1), date(2026, 5, 10))
                                for ext in ("jsonl.zst", "idx.json")])
    got = selection.select(world, LAYOUT["world"], ENV["fetch"]["world"], WEEK)
    assert got["parts"] == {"core": {"first": "2026-04-26", "last": "2026-05-04"},
                            "candles": {"first": "2026-01-01", "last": "2026-05-03"}}
    assert {"meta.json", "build.json", "api/candles_1h.jsonl.zst"} <= {r["path"] for r in got["files"]}
    on = selection.select(world, LAYOUT["world"], ENV["fetch"]["world"], WEEK, {"accounts": True})
    assert on["parts"]["accounts"] == {"first": "2026-04-20", "last": "2026-05-03"}

    lake = made_up_manifest(["store.json", "catalogs/2026-05-10.json"]
                            + [f"{s}/{d:%Y-%m-%d}.parquet" for s in ("contexts", "funding", "klines_1h")
                               for d in days(date(2026, 1, 1), date(2026, 5, 10))])
    got = selection.select(lake, LAYOUT["lake"], ENV["fetch"]["lake"], WEEK)
    assert got["parts"] == {"days": {"first": "2026-01-01", "last": "2026-05-03"}}


def test_the_run_file_carries_the_window_and_the_paper_account(tmp_path):
    """/workspace/run.json, which both forms of the baseline read: the agent's id, the window, and the market
    environment's paper-account settings as `account`."""
    content_copy(tmp_path)
    exp = manifest.load_run(manifest.task_config(tmp_path / "tasks" / "trading", "slow-blend-program"),
                            keys_required=False, env={})
    payload = manifest.run_file_payload(exp)
    assert payload["window"] == {"start": "2026-04-27T00:00:00Z", "end": "2026-05-04T00:00:00Z"}
    assert payload["account"] == ENV["config"]["paper"]
    assert payload["agent"]


def test_the_grader_reads_the_market_data_the_run_was_served(tmp_path):
    content_copy(tmp_path)
    task = manifest.load_task(tmp_path / "tasks" / "trading")
    (truth,) = task.truth
    assert (truth["name"], truth["env"], truth["data"]) == ("world", ["hyperliquid-market"], "world")
    assert truth["mount"] == "/artifacts/truth/world"
    assert [c.env for c in task.commitments] == ["hyperliquid-market"]
