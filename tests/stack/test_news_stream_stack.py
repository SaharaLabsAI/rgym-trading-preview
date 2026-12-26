"""The news stream's stack test: the news environment alone (a world file, no task, no grade), run by `rgym run` in
Docker under skip-idle, on a GDELT index built from the 17 committed fixture rows with the shipped writer and on
made-up BWEnews posts (tests/support/made_up_market.py). A program in place of an agent
(tests/stack/fixtures/news_stream) subscribes to both sources at 2026-06-01 00:00 UTC, records each item's arrival on
its container's clock while time passes to 00:30, then lists the same span over REST.

It asserts that every item arrived at its first-seen time (never before it, less than a second after), oldest first
and once; that the stream delivered exactly what the listing returns for the span, item for item; that those items
are the ones the shipped sources give from the fixture rows and the made-up posts (two GDELT bursts and two posts),
counted here, not pinned; that a post's item is unknown one second before its time and served at it; and that the
run's status counts no dropped hold, no timer error and no stream failure. No article text is fetched: that needs the
Internet Archive (test_article_probe.py).

    pytest -m docker tests/stack/test_news_stream_stack.py

Images: stack_runs.NEWS_IMAGES. Wall time: a few minutes.
"""
from __future__ import annotations

import json
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest

from made_up_market import gdelt_files, news_in, stack_copy
from stack_runs import NEWS_IMAGES, NEWS_STREAM, news_config, rgym

pytestmark = pytest.mark.docker

CONFIG = json.loads((NEWS_STREAM / "files" / "workspace" / "program" / "config.json").read_text())
NS = 10 ** 9
TOL_NS = NS                 # an item arrives less than this after its time on the program's clock


def _ns(iso: str) -> int:
    t = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return (t - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(microseconds=1) * 1000


def _kind(rows: list[dict], kind: str) -> list[dict]:
    return [r for r in rows if r.get("kind") == kind]


def test_the_stream_delivers_each_item_at_its_time_and_agrees_with_rest(require_images, purge_at_end, recs, tmp_path):
    require_images(NEWS_IMAGES)
    copy = stack_copy(tmp_path / "copy", market=False)
    cfg = news_config(copy)
    runs, name = copy.root / "runs", f"ns-{uuid.uuid4().hex[:10]}"
    purge_at_end(lambda *args: rgym(copy, *args), runs, name)
    r = rgym(copy, "--runs-dir", str(runs), "run", str(cfg), "--yes", "--name", name, "--poll", "10", timeout=3600)
    log = runs / name / "artifacts" / "cron-logs" / "program.log"
    out = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
    assert r.returncode == 0, f"exit {r.returncode}\n{r.stderr[-6000:]}\n--- program.log\n{out[-3000:]}"
    rows = recs(out)
    assert _kind(rows, "done") and not _kind(rows, "error"), out[-4000:]

    (sub,) = _kind(rows, "subscribed")
    assert sub["msg"]["type"] == "subscribed" and sorted(sub["msg"]["sources"]) == sorted(CONFIG["news_sources"]), sub
    hi = _ns(CONFIG["window"]["to"])
    got = [(m["msg"]["item"], _ns(m["msg"]["item"]["seen_at"]), m["t_ns"]) for m in _kind(rows, "message")]
    assert got and all(m["msg"].get("type") == "news" for m in _kind(rows, "message")), rows[:5]
    early = [(it["id"], it["seen_at"]) for it, seen, t in got if t < seen]
    late = [(it["id"], it["seen_at"], (t - seen) / NS) for it, seen, t in got if t - seen >= TOL_NS]
    assert not early and not late, {"before their time": early, "a second or more after it": late}
    assert all(seen > sub["t_send_ns"] for _, seen, _ in got), "an item from before the subscription was pushed"
    ids = [it["id"] for it, _, _ in got]
    assert len(ids) == len(set(ids)) and [s for _, s, _ in got] == sorted(s for _, s, _ in got)

    pushed = [it for it, seen, _ in got if sub["t_ack_ns"] < seen <= hi]
    (pull,) = _kind(rows, "pull")
    assert all(p["status"] == 200 for p in pull["pages"]), pull["pages"]
    listed = [it for p in pull["pages"] for it in p["body"]["items"] if sub["t_ack_ns"] < _ns(it["seen_at"]) <= hi]
    assert pushed == listed, {"pushed only": sorted({i["id"] for i in pushed} - {i["id"] for i in listed}),
                              "listed only": sorted({i["id"] for i in listed} - {i["id"] for i in pushed})}

    expected = news_in(sub["t_ack_ns"], hi, root=copy.artifacts["news.gdelt"])    # the shipped sources, here
    assert [it["id"] for it in pushed] == [it["id"] for it in expected]
    bursts = Counter(it["seen_at"] for it in pushed if it["source"] == "gdelt")
    in_window = {s for s in gdelt_files().values() if sub["t_ack_ns"] < s <= hi}
    assert len(bursts) == len(in_window) >= 2 and sum(it["source"] == "bwenews" for it in pushed) >= 2, bursts

    checks = {c["name"]: c for c in _kind(rows, "check")}
    before, at = checks["item_before"], checks["item_at"]
    assert before["t_end_ns"] < at["at_ns"] <= at["t_ns"], (before, at)
    assert before["status"] == 404 and at["status"] == 200 and at["body"]["id"] == "bwenews:900003", (before, at)

    st = json.loads(rgym(copy, "--runs-dir", str(runs), "status", name, "--json").stdout)
    # no hold dropped, no timer error, no stream failure; a null count is one the run did not read, not a zero
    assert st["push"] and all(v == 0 for v in st["push"].values()), st["push"]
    print(f"{name}: {len(pushed)} items, bursts {dict(bursts)}, delays ms "
          f"{[round((t - s) / 1e6, 3) for _, s, t in got]}")
