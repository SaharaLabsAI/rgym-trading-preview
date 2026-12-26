"""Full text of a `gdelt` item (envs/news/article.py): the strict capture rule, what is kept and what is not (the
Archive's own answers against the gate's and transient ones), the back-off, the capture fetch's redirects and
Memento-Datetime, extraction, the settings, and the words of the answers. A fake Fetch (tests/support/fake_archive.py)
answers as the Internet Archive does, from made-up pages and capture lists (tests/fixtures/news/article/): `release`
is a press release with two captures, `story` a news article, `quotes` a page with no article in it, `withdrawn` a
publisher the index refuses to list. No network. The cache layers are in test_article_cache.py."""
import asyncio
import importlib.metadata
import json
import re

import pytest

import article as A
from clock_words import CLOCK
from fake_archive import GATE, INDEX, FakeArchive, capture, cdx_rows, item, ns

FAST = {"cdx_per_minute": 600000, "replay_per_minute": 600000}
PR, MC = INDEX["release"]["url"], INDEX["story"]["url"]


def service(tmp_path, fetch, mode="sim", cache_dirs=(), **kw):
    return A.ArticleService(mode, tmp_path / "state", list(cache_dirs), fetch, {**FAST, **kw.pop("cfg", {})}, **kw)


def kept(tmp_path, kind):
    return sorted((tmp_path / "state" / "articles" / kind).rglob("*.json"))


# ---- the strict rule ------------------------------------------------------------------------------------------------

async def test_strict_rule_at_its_boundary(tmp_path):
    """The release has captures at 00:49:42 and 03:28:14: before the first, nothing; at it, it; one nanosecond before
    the second, still the first. A capture after now is never fetched."""
    fake = FakeArchive()
    svc = service(tmp_path, fake)
    it = item("release")
    r = await svc.article(it, ns("20260611004941"), "a")
    assert (r.status, r.body, r.provenance) == (404, {"error": "article_unavailable"}, "refused")
    assert fake.kinds() == ["cdx"]
    r = await svc.article(it, ns("20260611004942"), "a")
    assert r.status == 200 and r.body["retrieved_at"] == "2026-06-11T00:49:42Z" and len(r.body["text"]) > 1000
    assert set(r.body) == {"id", "url", "final_url", "retrieved_at", "title", "text"} and r.body["final_url"] == PR
    assert (r.provenance, r.source) == ("archive", "web.archive.org")
    r = await svc.article(it, ns("20260611032814") - 1, "a")
    assert r.body["retrieved_at"] == "2026-06-11T00:49:42Z"
    r = await svc.article(it, ns("20260611032814"), "a")
    assert r.body["retrieved_at"] == "2026-06-11T03:28:14Z"
    assert fake.kinds() == ["cdx", "replay:20260611004942", "replay:20260611032814"]   # one CDX call in all


async def test_a_trailing_slash_variant_is_another_page(tmp_path):
    """The story's latest row (2026-11-09) is the URL with a trailing slash: another page."""
    fake = FakeArchive()
    r = await service(tmp_path, fake).article(item("story"), ns("20261112000000"), "a")
    assert r.status == 200 and r.body["retrieved_at"] == "2026-11-05T14:38:12Z" and r.body["final_url"] == MC
    assert fake.kinds() == ["cdx", "replay:20261105143812"]
    assert A.page_key("http://www.x.com:80/a/b?q=1") == A.page_key("https://x.com/a/b?q=1") != A.page_key(
        "https://x.com/a/b/?q=1")


def test_choose_skips_revisits_and_other_types():
    """The release's rows, plus the later capture re-labelled as a revisit and as a PDF: neither counts."""
    rows = cdx_rows("release")[1:]
    first, second = rows[0], rows[1]
    revisit = [second[0], second[1], "-", second[3], "warc/revisit", second[5]]
    pdf = [second[0], second[1], "200", second[3], "application/pdf", second[5]]
    assert A.choose([first, revisit, pdf], PR, "20260611040000").ts == first[0]
    assert A.choose([first, second], PR, "20260611040000").ts == second[0]


async def test_a_full_list_also_gets_its_newest_rows(tmp_path):
    """With room for 2 rows, the story's oldest two are the 14:34 capture and its http form; the second call
    (limit=-2) brings the 14:38 capture, the one to serve."""
    fake = FakeArchive()
    r = await service(tmp_path, fake, cfg={"cdx_limit": 2}).article(item("story"), ns("20261112000000"), "a")
    assert r.status == 200 and r.body["retrieved_at"] == "2026-11-05T14:38:12Z"
    assert [c.rsplit("limit=", 1)[1] for c in fake.calls[:2]] == ["2", "-2"]
    rec = json.loads(kept(tmp_path, "captures")[0].read_text())
    assert rec["truncated"] is True and [x[0] for x in rec["rows"]] == [x[0] for x in cdx_rows("story")[1:]]


# ---- what is kept ---------------------------------------------------------------------------------------------------

async def test_withdrawn_publisher_is_404_and_kept(tmp_path):
    """A publisher the index no longer lists: the index's own 403, 'This type of CDX query requires
    authorization.'"""
    fake = FakeArchive()
    svc = service(tmp_path, fake)
    for now in ("20260611000000", "20261101000000"):
        r = await svc.article(item("withdrawn"), ns(now), "a")
        assert (r.status, r.body, r.detail["reason"]) == (404, {"error": "article_unavailable"}, "withdrawn")
    assert fake.kinds() == ["cdx"]
    rec = json.loads(kept(tmp_path, "captures")[0].read_text())
    assert rec["answer"] == 403 and rec["rows"] == []


async def test_gate_refusals_and_other_4xx_on_the_index_are_503_and_not_kept(tmp_path):
    """And a 200 with an empty body: the index answers `[]` when there are no captures, so that is no answer."""
    fake = FakeArchive(script=[("cdx", (403, {GATE: "not_owned"}, b"Forbidden\n")),
                               ("cdx", (403, {GATE: "unknown_source"}, b"Forbidden\n")),
                               ("cdx", 408), ("cdx", (403, {}, b"Forbidden\n")),
                               ("cdx", (200, {"content-type": "application/json"}, b""))])
    svc = service(tmp_path, fake)
    for _ in range(5):
        r = await svc.article(item("release"), ns("20260611040000"), "a")
        assert (r.status, r.body) == (503, {"error": "unavailable"})
        assert kept(tmp_path, "captures") == []
    r = await svc.article(item("release"), ns("20260611040000"), "a")
    assert r.status == 200 and fake.kinds().count("cdx") == 6          # every refusal was asked again


async def test_capture_fetch_keeps_only_the_archives_own_gone(tmp_path):
    """A gate refusal or a 451 on the capture is 503 and not kept; the Archive's own 404 is 404 and kept."""
    fake = FakeArchive(script=[("replay", (403, {GATE: "egress_guard"}, b"Forbidden\n")), ("replay", 451),
                               ("replay", (404, {}, b"Not Found"))])
    svc = service(tmp_path, fake)
    it, now = item("release"), ns("20260611040000")
    assert [(await svc.article(it, now, "a")).status for _ in range(2)] == [503, 503]
    assert kept(tmp_path, "texts") == []
    r = await svc.article(it, now, "a")
    assert (r.status, r.detail["reason"]) == (404, "http_404")
    rec = json.loads(kept(tmp_path, "texts")[0].read_text())
    assert (rec["status"], rec["http"]) == ("gone", 404)
    assert (await svc.article(it, now, "a")).status == 404 and fake.kinds().count("replay:20260611032814") == 3


# ---- the back-off ---------------------------------------------------------------------------------------------------

async def test_429_and_the_gates_upstream_errors_back_off_at_once(tmp_path):
    clock = [1000.0]
    for i, answer in enumerate((429, (502, {GATE: "upstream_error"}, b"Bad Gateway\n"),
                                (504, {GATE: "upstream_timeout"}, b"Gateway Timeout\n"),
                                ConnectionRefusedError("refused"))):
        fake = FakeArchive(script=[("cdx", answer)])
        svc = service(tmp_path / str(i), fake, monotonic=lambda: clock[0])
        it, now = item("release"), ns("20260611040000")
        assert (await svc.article(it, now, "a")).status == 503
        clock[0] += 59
        assert (await svc.article(item("story"), ns("20261112000000"), "a")).status == 503
        assert len(fake.calls) == 1                                     # no call during the back-off
        clock[0] += 2
        assert (await svc.article(it, now, "a")).status == 200


async def test_two_failures_in_a_row_back_off(tmp_path):
    """A 5xx and a network error count together; any other answer of the Archive resets the count."""
    clock = [1000.0]
    pr_cdx = (200, {"content-type": "application/json"}, json.dumps(cdx_rows("release")).encode())
    fake = FakeArchive(script=[("cdx", 500), ("cdx", 503), ("cdx", OSError("ServerDisconnectedError: closed")),
                               ("cdx", pr_cdx), ("cdx", 500)])     # scripted answers go to the next CDX call
    svc = service(tmp_path, fake, monotonic=lambda: clock[0])
    pr, mc = (item("release"), ns("20260611040000")), (item("story"), ns("20261112000000"))
    assert (await svc.article(*pr, "a")).status == 503                 # 500: one
    assert (await svc.article(*pr, "a")).status == 503                 # 503: two in a row, back-off
    assert (await svc.article(*mc, "a")).status == 503 and len(fake.calls) == 2
    clock[0] += 61
    assert (await svc.article(*mc, "a")).status == 503                 # a network error: one
    assert (await svc.article(*pr, "a")).status == 200                 # an answer resets the count
    assert (await svc.article(*mc, "a")).status == 503                 # 500: one again, no back-off
    assert (await svc.article(*mc, "a")).status == 200
    assert len(fake.calls) == 8


async def test_a_call_that_would_wait_too_long_is_503_at_once(tmp_path):
    fake = FakeArchive()
    fake.gate = asyncio.Event()
    clock = [1000.0]

    async def sleep(s):
        clock[0] += s

    svc = service(tmp_path, fake, monotonic=lambda: clock[0], sleep=sleep,
                  cfg={"cdx_per_minute": 60, "cdx_burst": 1, "queue_max_s": 2})
    tasks = [asyncio.create_task(svc.article({"id": f"gdelt:{i}", "url": f"{PR}?v={i}"}, ns("20260611040000"), "a"))
             for i in range(5)]
    await asyncio.sleep(0.05)
    fake.gate.set()
    rs = await asyncio.gather(*tasks)
    full = [r for r in rs if r.status == 503 and r.detail.get("error") == "queue full"]
    assert full and len(fake.calls) == 5 - len(full) and all(r.status == 404 for r in rs if r not in full)


# ---- the capture fetch ----------------------------------------------------------------------------------------------

async def test_replay_redirects(tmp_path):
    """To another timestamp (the Archive's own move to the nearest capture): 404, the later capture never fetched,
    nothing kept. To this capture's URL with a slash added: followed once. To another page: 404."""
    early, late, now = "20260611004942", "20260611032814", ns("20260611010000")
    loc = "https://web.archive.org/web/{}id_/{}"
    fake = FakeArchive(script=[("replay", (302, {"location": loc.format(late, PR)}, b""))])
    svc = service(tmp_path / "a", fake)
    r = await svc.article(item("release"), now, "a")
    assert (r.status, r.detail["reason"]) == (404, "redirect") and fake.kinds() == ["cdx", "replay:" + early]
    assert (await svc.article(item("release"), now, "a")).status == 404 and len(fake.calls) == 2
    assert kept(tmp_path / "a", "texts") == []

    st, hd, body = capture("release", early)
    fake = FakeArchive(script=[("replay", (302, {"location": loc.format(early, PR + "/")}, b"")),
                               ("replay", (st, hd, body))])
    r = await service(tmp_path / "b", fake).article(item("release"), now, "a")
    assert r.status == 200 and r.body["final_url"] == PR + "/" and r.body["retrieved_at"] == "2026-06-11T00:49:42Z"
    assert fake.kinds() == ["cdx", "replay:" + early, "replay:" + early]

    other = "https://www.k-newswire.example/news-releases/some-other-release.html"
    for i, headers in enumerate(({"location": loc.format(early, other)}, {}, {"location": "http://[::1/x"})):
        fake = FakeArchive(script=[("replay", (302, headers, b""))])   # another page, no Location, a broken one
        r = await service(tmp_path / f"c{i}", fake).article(item("release"), now, "a")
        assert (r.status, r.detail["reason"]) == (404, "redirect") and len(fake.calls) == 2


async def test_the_replays_memento_datetime_must_name_the_capture(tmp_path):
    """The 00:49:42 capture answered with the 03:28:14 one's Memento-Datetime: 404, not kept. No header: 503."""
    early, now = "20260611004942", ns("20260611010000")
    st, hd, body = capture("release", early)
    later = {**hd, "memento-datetime": INDEX["release"]["captures"]["20260611032814"]["memento_datetime"]}
    bare = {k: v for k, v in hd.items() if k != "memento-datetime"}
    fake = FakeArchive(script=[("replay", (st, later, body))])
    svc = service(tmp_path / "a", fake)
    r = await svc.article(item("release"), now, "a")
    assert (r.status, r.detail["reason"]) == (404, "memento_mismatch") and kept(tmp_path / "a", "texts") == []
    fake = FakeArchive(script=[("replay", (st, bare, body))])
    svc = service(tmp_path / "b", fake)
    assert (await svc.article(item("release"), now, "a")).status == 503
    assert kept(tmp_path / "b", "texts") == []
    r = await svc.article(item("release"), now, "a")                   # the fixture's answer, with its header: kept
    assert r.status == 200 and json.loads(kept(tmp_path / "b", "texts")[0].read_text())["memento"] == early


# ---- extraction -----------------------------------------------------------------------------------------------------

async def test_extraction_failure_is_404_and_kept(tmp_path):
    """A stock-quote page that the news list names: a capture exists, but it has no article in it. Its later rows
    spell the query with a percent escape, which is another page, so the first row is the one chosen."""
    fake = FakeArchive()
    svc = service(tmp_path, fake)
    for _ in range(2):
        r = await svc.article(item("quotes"), ns("20260601000000"), "a")
        assert (r.status, r.body) == (404, {"error": "article_unavailable"})
        assert r.detail["capture"] == "20260124220921" and r.detail["reason"] in ("not_article", "short")
    assert fake.kinds() == ["cdx", "replay:20260124220921"]


class BodyError(OSError):
    """The shape of news_env.fetch's BodyError: an OSError with `reason` "too_large" or "encoding"."""

    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


async def test_a_body_that_wont_decode_is_no_network_error(tmp_path):
    """news_env.fetch's BodyError: 404 for this process, not kept, no back-off; a missing decoder (its reason, in
    whatever words) is 503."""
    fake = FakeArchive(script=[("replay", BodyError("encoding", "content-encoding gzip: Error -3 while decompressing")),
                               ("replay", BodyError("too_large", "decoded body over 33554432 bytes")),
                               ("replay", BodyError("decoder_missing", "content-encoding zstd: no zstd decoder"))])
    svc = service(tmp_path, fake)
    r1 = await svc.article(item("release"), ns("20260611010000"), "a")
    r2 = await svc.article(item("release"), ns("20260611040000"), "a")
    assert [(r.status, r.detail["reason"]) for r in (r1, r2)] == [(404, "encoding"), (404, "too_large")]
    assert (await svc.article(item("release"), ns("20260611010000"), "a")).status == 404   # remembered
    r3 = await svc.article(item("story"), ns("20261112000000"), "a")                        # no back-off
    assert r3.status == 503 and len(fake.calls) == 5 and kept(tmp_path, "texts") == []
    assert (await svc.article(item("story"), ns("20261112000000"), "a")).status == 200


async def test_a_kept_text_names_its_extraction_packages(tmp_path):
    await service(tmp_path, FakeArchive()).article(item("release"), ns("20260611040000"), "a")
    rec = json.loads(kept(tmp_path, "texts")[0].read_text())
    pk = rec["extractor"]["packages"]
    for name in ("trafilatura", "lxml", "lxml-html-clean", "justext", "htmldate", "courlan", "charset-normalizer"):
        assert pk[name] == importlib.metadata.version(name)
    assert rec["extractor"]["min_chars"] == A.DEFAULTS["min_chars"]


# ---- concurrency, settings ------------------------------------------------------------------------------------------

async def test_concurrent_requests_share_one_lookup(tmp_path):
    fake = FakeArchive()
    fake.gate = asyncio.Event()
    svc = service(tmp_path, fake)
    tasks = [asyncio.create_task(svc.article(item("release"), ns("20260611040000"), a)) for a in "ab"]
    await asyncio.sleep(0.05)
    fake.gate.set()
    rs = await asyncio.gather(*tasks)
    assert [r.status for r in rs] == [200, 200] and rs[0].body == rs[1].body
    assert fake.kinds() == ["cdx", "replay:20260611032814"]


def test_unknown_settings_are_refused(tmp_path):
    with pytest.raises(ValueError, match="cdx_per_minit"):
        service(tmp_path, FakeArchive(), cfg={"cdx_per_minit": 10})


def test_the_service_is_sim_only_with_the_archive_limits_as_defaults(tmp_path):
    with pytest.raises(ValueError):
        service(tmp_path, FakeArchive(), mode="real")
    with pytest.raises(ValueError):                                     # a setting of a reader that does not ship
        service(tmp_path, FakeArchive(), cfg={"live_max_redirects": 1})
    svc = A.ArticleService("sim", tmp_path / "state", [], FakeArchive(), {})
    assert (svc.cfg["cdx_per_minute"], svc.cfg["replay_per_minute"]) == (20, 30)


async def test_anything_unexpected_is_503(tmp_path, monkeypatch):
    def broken(*a, **kw):
        raise RuntimeError("a bug")

    monkeypatch.setattr(A, "choose", broken)
    r = await service(tmp_path, FakeArchive()).article(item("release"), ns("20260611040000"), "a")
    assert (r.status, r.body, r.detail["reason"]) == (503, {"error": "unavailable"}, "internal")


# ---- agent-facing text ----------------------------------------------------------------------------------------------

def _forbidden() -> re.Pattern:
    extra = r"virtual|replay|episode|wayback|archive|memento|\bsim\b|real mode|jump|capture"
    return re.compile(f"(?:{CLOCK.pattern})|{extra}", re.IGNORECASE)


async def test_answers_say_nothing_about_how_they_are_made(tmp_path):
    bad = _forbidden()
    svc = service(tmp_path, FakeArchive(script=[("cdx", 500), ("cdx", (403, {GATE: "not_owned"}, b"Forbidden\n"))]))
    bodies = [(await svc.article(item("withdrawn"), ns("20260611000000"), "a")).body for _ in range(3)]  # 503, 503, 404
    r = await svc.article(item("release"), ns("20260611040000"), "a")
    shown = [json.dumps(b) for b in bodies] + [json.dumps(sorted(r.body)), r.body["final_url"], r.body["retrieved_at"]]
    assert bodies[0] != bodies[2] and not [t for t in shown if bad.search(t)]
