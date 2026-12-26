"""The article probe: the one shipped feature no other test runs, article text from the Internet Archive through the
gate (the news environment's only egress, web.archive.org), run as tests/stack/fixtures/news_article/run.yaml.

It needs the real news data: the installed package's manifests for its two news artifacts, and both artifacts on this
machine (the BWEnews feed and the GDELT index, 14.9 GB, fetched with `rgym data fetch NAME`). Without them it is
skipped, naming what is missing. It makes some tens of requests to web.archive.org from this machine's address and
calls no model.

It passes when the service lists `gdelt`, at least one article answers 200 with text, the gate refused none of the
environment's requests, and the run's record holds the environment's requests to web.archive.org over http (the
capture index) and over https (the captures). It prints each answer's status and duration on the run's clock: a
request that waits for the Archive's per-minute limit shows there.

    pytest -m docker tests/stack/test_article_probe.py
"""
from __future__ import annotations

import json
import os
import subprocess
import uuid
from collections import Counter
from pathlib import Path

import pytest
import yaml

from stack_runs import NEWS_IMAGES, PROVIDER_KEYS, rgym_command

pytestmark = pytest.mark.docker

PROBE = Path(__file__).resolve().parent / "fixtures" / "news_article"


def _rgym(*args: str, cwd: Path, timeout: float = 600) -> subprocess.CompletedProcess:
    """rgym with this machine's own data folder (the real data is where `rgym data fetch` put it), no provider key."""
    env = {k: v for k, v in os.environ.items() if k not in PROVIDER_KEYS}
    return subprocess.run([*rgym_command(), *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)


def _news_env_dir() -> Path:
    import rgym_trading_preview
    return Path(rgym_trading_preview.ENVS_DIR) / "news"


def test_article_text_comes_through_the_gate(require_images, purge_at_end, recs, jsonl, tmp_path):
    env_dir = _news_env_dir()
    spec = yaml.safe_load((env_dir / "env.yaml").read_text(encoding="utf-8"))
    absent = [e["artifact"] for e in spec["data"]
              if not (env_dir / "artifacts" / f"{e['artifact']}.rgym-artifact.json").is_file()]
    if absent:
        pytest.skip(f"the installed package has no manifest for {', '.join(absent)}: the probe runs on the published "
                    "news data")
    runs = tmp_path / "runs"
    plan = _rgym("--runs-dir", str(runs), "run", str(PROBE / "run.yaml"), "--dry-run", cwd=tmp_path)
    assert plan.returncode == 0, plan.stderr[-4000:]
    data = [line.split() for line in plan.stderr.splitlines() if line.split()[:1] == ["data"]]
    assert {d[1] for d in data} == {"news.channels", "news.gdelt"}, plan.stderr
    missing = [d[1] for d in data if not " ".join(d).endswith("on this machine")]
    if missing:
        names = {f"news.{e['name']}": e["artifact"] for e in spec["data"]}
        pytest.skip("the news data is not on this machine: " + "; ".join(f"rgym data fetch {names[m]}" for m in missing))
    require_images(NEWS_IMAGES)

    name = f"ap-{uuid.uuid4().hex[:10]}"
    purge_at_end(lambda *args: _rgym(*args, cwd=tmp_path), runs, name)
    r = _rgym("--runs-dir", str(runs), "run", str(PROBE / "run.yaml"), "--yes", "--name", name, "--poll", "10",
              cwd=tmp_path, timeout=3 * 3600)
    run_dir = runs / name
    log = run_dir / "artifacts" / "cron-logs" / "program.log"
    out = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
    assert r.returncode == 0, f"exit {r.returncode}\n{r.stderr[-6000:]}\n--- program.log\n{out[-3000:]}"
    rows = recs(out)
    assert not [x for x in rows if x["kind"] == "error"], out[-4000:]
    (sources,) = [x for x in rows if x["kind"] == "sources"]
    assert sources["status"] == 200 and "gdelt" in sources["ids"], sources
    answers = [x for x in rows if x["kind"] == "article"]
    assert any(a["status"] == 200 and (a["text_len"] or 0) > 0 for a in answers), answers

    ledger = [row for p in sorted((run_dir / "artifacts" / "ledger").glob("ledger*.jsonl")) for row in jsonl(p)]
    refused = [x for x in ledger if x.get("ev") == "refused" and x.get("env") == "news"]
    assert not refused, refused[:5]
    schemes = {(x.get("upstream") or {}).get("scheme") for x in ledger
               if x.get("ev") == "http" and x.get("env") == "news" and x.get("host") == "web.archive.org"}
    assert {"http", "https"} <= schemes, schemes
    print(f"{name}: statuses {dict(Counter(a['status'] for a in answers))}; seconds on the run's clock "
          f"{[round((a['t_end_ns'] - a['t_ns']) / 1e9, 1) for a in answers]}")
    print(json.dumps([{k: a[k] for k in ("id", "status", "tries", "text_len", "error")} for a in answers], indent=1))
