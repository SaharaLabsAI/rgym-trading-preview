"""The article cache (envs/news/article.py, "The cache"): read-only layers answer without the Archive, the run's
own layer comes first (a run resumed from a checkpoint keeps what it served), a capture list the run fetched soon
after the time it serves is provisional and looked up again while one from a read-only layer never is, and a
malformed record is no record. A read-only layer here is the layer an earlier run wrote. The fake Archive answers
from made-up pages (tests/fixtures/news/article/); a list "cut to its first row" stands for an earlier lookup made
before the later capture was indexed."""
import asyncio
import json
from pathlib import Path

import article as A
from fake_archive import INDEX, S, FakeArchive, cdx_rows, item, ns

FAST = {"cdx_per_minute": 600000, "replay_per_minute": 600000}
H = 3600 * S


def service(d, fetch, cache_dirs=(), wall_ns=None, **cfg):
    kw = {"wall": (lambda: wall_ns / S)} if wall_ns is not None else {}
    return A.ArticleService("sim", Path(d) / "state", list(cache_dirs), fetch, {**FAST, **cfg}, **kw)


def first_row_only(name):
    """The fixture's CDX answer of `name` cut to its first row."""
    data = cdx_rows(name)
    return 200, {"content-type": "application/json"}, json.dumps(data[:2]).encode()


def layer(d):
    return Path(d) / "state" / "articles"


def list_of(d, name):
    return json.loads(A.Layer(layer(d), writable=False, name="x").captures_path(
        A.capture_key(INDEX[name]["url"])).read_text())


class Down:
    """No network at all."""

    def __init__(self):
        self.calls = 0

    async def __call__(self, url, **kw):
        self.calls += 1
        raise OSError("no network")


async def test_cache_layers_answer_without_the_archive(tmp_path):
    await service(tmp_path / "ep1", FakeArchive()).article(item("release"), ns("20260611040000"), "x")
    await service(tmp_path / "ep2", FakeArchive()).article(item("story"), ns("20261112000000"), "x")
    down = Down()
    svc = service(tmp_path / "ep3", down, cache_dirs=[layer(tmp_path / "ep1"), layer(tmp_path / "ep2")])
    r = await svc.article(item("release"), ns("20260611040000"), "x")
    assert r.status == 200 and r.provenance == "archive" and r.detail["cdx"] == r.detail["text"] == "cache0"
    assert r.body["retrieved_at"] == "2026-06-11T03:28:14Z" and down.calls == 0
    assert len(list((layer(tmp_path / "ep3") / "texts").rglob("*.json"))) == 1     # the text the agent saw, kept
    r = await svc.article(item("release"), ns("20260611010000"), "x")                # another capture: not cached
    assert r.status == 503 and down.calls == 1


async def test_a_resumed_run_keeps_its_own_capture_list(tmp_path):
    """Run A looked the release up when only its first capture was listed; a newer read-only layer lists both.
    Resumed with that layer mounted, A still serves its own capture; a new run gets the later one."""
    await service(tmp_path / "A", FakeArchive(script=[("cdx", first_row_only("release"))])).article(
        item("release"), ns("20260611010000"), "x")
    await service(tmp_path / "B", FakeArchive()).article(item("release"), ns("20260611040000"), "x")
    down = Down()
    r = await service(tmp_path / "A", down, cache_dirs=[layer(tmp_path / "B")]).article(
        item("release"), ns("20260611040000"), "x")
    assert (r.status, r.body["retrieved_at"], r.detail["cdx"]) == (200, "2026-06-11T00:49:42Z", "episode")
    r = await service(tmp_path / "C", down, cache_dirs=[layer(tmp_path / "B")]).article(
        item("release"), ns("20260611040000"), "x")
    assert (r.status, r.body["retrieved_at"], r.detail["cdx"]) == (200, "2026-06-11T03:28:14Z", "cache0")
    assert down.calls == 0


async def test_a_list_fetched_soon_after_now_is_provisional(tmp_path):
    """Looked up at 06:00 for 01:00, the list is provisional: within the hour it answers as it is; after that it is
    looked up again (a failed lookup leaves it), and the later capture appears. A list fetched days later is final."""
    t0, wall = ns("20260611010000"), ns("20260611060000")
    fake = FakeArchive(script=[("cdx", first_row_only("release")), ("cdx", 503)])
    svc = service(tmp_path / "p", fake, wall_ns=wall)
    it = item("release")
    assert (await svc.article(it, t0, "x")).body["retrieved_at"] == "2026-06-11T00:49:42Z"
    assert (await svc.article(it, t0 + H // 2, "x")).status == 200 and fake.kinds().count("cdx") == 1
    assert list_of(tmp_path / "p", "release")["answered_ns"] == t0 + H // 2
    r = await svc.article(it, t0 + H, "x")                              # the look-up fails: the list stays
    assert (r.status, r.body["retrieved_at"]) == (200, "2026-06-11T00:49:42Z") and fake.kinds().count("cdx") == 2
    r = await svc.article(it, ns("20260611040000"), "x")
    assert (r.status, r.body["retrieved_at"], r.detail["cdx"]) == (200, "2026-06-11T03:28:14Z", "refreshed")
    rec = list_of(tmp_path / "p", "release")
    assert (len(rec["rows"]), rec["lookups"], rec["first_now"]) == (2, 2, "2026-06-11T01:00:00Z")
    assert not A.list_final(rec)

    fake = FakeArchive(script=[("cdx", first_row_only("release"))])
    svc = service(tmp_path / "f", fake, wall_ns=ns("20261114000000"))
    await svc.article(it, t0, "x")
    r = await svc.article(it, ns("20260611040000"), "x")
    assert (r.body["retrieved_at"], fake.kinds().count("cdx")) == ("2026-06-11T00:49:42Z", 1)   # frozen
    assert A.list_final(list_of(tmp_path / "f", "release"))


async def test_a_list_from_a_read_only_layer_is_never_looked_up_again(tmp_path):
    """The layer's list was provisional for the time asked (looked up at 06:00 for 01:00, first row only). Two twins
    mounting it, asked hours later, both serve its capture with no network call; so does one of them restarted
    without the layer (its copy is marked frozen)."""
    await service(tmp_path / "e1", FakeArchive(script=[("cdx", first_row_only("release"))]),
                  wall_ns=ns("20260611060000")).article(item("release"), ns("20260611010000"), "x")
    art = layer(tmp_path / "e1")
    down = Down()
    for twin in ("A", "B"):
        svc = service(tmp_path / twin, down, cache_dirs=[art])
        r = await svc.article(item("release"), ns("20260611040000"), "x")
        assert (r.status, r.body["retrieved_at"], r.detail["cdx"]) == (200, "2026-06-11T00:49:42Z", "cache0")
    r = await service(tmp_path / "A", down).article(item("release"), ns("20260611090000"), "x")
    assert (r.status, r.body["retrieved_at"], r.detail["cdx"]) == (200, "2026-06-11T00:49:42Z", "episode")
    assert down.calls == 0
    rec = list_of(tmp_path / "A", "release")
    assert rec["frozen"] is True and rec["answered_ns"] == ns("20260611090000")


async def test_requests_sharing_a_first_lookup_each_record_their_now(tmp_path):
    """Two requests, at T1 and T1 + 30 h, share one lookup made 60 h after T1: final for T1, not for the later one.
    Both answer from it (no second lookup), and the list records the later now, so it stays provisional."""
    t1 = ns("20260611010000")
    fake = FakeArchive()
    fake.gate = asyncio.Event()
    svc = service(tmp_path, fake, wall_ns=t1 + 60 * H)
    tasks = [asyncio.create_task(svc.article(item("release"), t, "x")) for t in (t1, t1 + 30 * H)]
    await asyncio.sleep(0.05)
    fake.gate.set()
    rs = await asyncio.gather(*tasks)
    assert [r.body["retrieved_at"] for r in rs] == ["2026-06-11T00:49:42Z", "2026-06-11T03:28:14Z"]
    rec = list_of(tmp_path, "release")
    assert fake.kinds().count("cdx") == 1 and rec["answered_ns"] == t1 + 30 * H and not A.list_final(rec)


async def test_malformed_records_are_no_records(tmp_path):
    """A capture list with a wrong version type or rows that aren't lists of strings: the service looks the URL up
    as if there were none (no error)."""
    pr = INDEX["release"]["url"]
    h = A.capture_key(pr)
    for i, bad in enumerate(({"v": "two", "truncated": True, "rows": []}, {"v": 2, "rows": [["2026"], None, 5]})):
        lay = A.Layer(layer(tmp_path / f"m{i}"), writable=True, name="m")
        lay.write(lay.captures_path(h), {"url": pr, "answer": 200, "fetched_wall": 2e9, **bad})
        fake = FakeArchive()
        r = await service(tmp_path / f"m{i}", fake).article(item("release"), ns("20260611040000"), "x")
        assert r.status == 200 and fake.kinds().count("cdx") == 1
