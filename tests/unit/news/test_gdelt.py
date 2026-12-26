"""The `gdelt` news source (envs/news/gdelt.py): a tiny index written with the shipped writer (gdelt.create_index and
gdelt.add_rows, the functions a program that builds an index for this reader must use) from the English rows of 17
real rows of GDELT's Article List in three files (tests/fixtures/news/gdelt/, carved unchanged from 20260601000100,
20260601001600 and 20260602003200; one URL is listed in the first and the third; one is an author page), each file's
rows at the first-seen time its real upload time gives. Checked: the first-seen rule (upload time included), the
non-article rule, the visibility cut, the query operators, the filters, both time sorts with the (seen_ns, id) cursor,
relevance with an offset, get(), between() and next_seen_after(), and that the source's description reads as a
vendor's; on synthetic indexes (seen times and words made up for the test, never served): the day tables behind
past-only relevance with more than 20,000 instants, and both time sorts over the fast-field range path against brute
force."""
import hashlib
import json
import os
import random
import re
import shutil
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import pytest

import gdelt
from clock_words import CLOCK
from sources import ITEM_KEYS, And, Not, Or, Phrase, Query, Term

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "news" / "gdelt"
NAMES = ["20260601000100", "20260601001600", "20260602003200"]
# the files' upload times: the generation number of each file's object in GDELT's public bucket (µs)
UPLOAD_US = {"20260601000100": 1780272188254479, "20260601001600": 1780273089348395,
             "20260602003200": 1780360449753371}


def _ns(s: str) -> int:
    return int(datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()) * 10**9


# upload (rounded up to the second) + 60 s: each file came 128-130 s after its minute, so later than minute + 3 min
A, B, C = _ns("2026-06-01T00:04:09Z"), _ns("2026-06-01T00:19:10Z"), _ns("2026-06-02T00:35:10Z")


def _id(url: str) -> str:
    return "gdelt:" + hashlib.sha256(url.encode()).hexdigest()[:16]


def _rows(name: str) -> list[dict]:
    return [json.loads(line) for line in (FIX / f"{name}.gal.jsonl").read_text().splitlines()]


def _url(fragment: str) -> str:
    return next(r["url"] for n in NAMES for r in _rows(n) if fragment in r["url"])


def ids(*fragments: str) -> set[str]:
    return {_id(_url(f)) for f in fragments}


FILE_A = ("yellen-urges", "morgan-stanley-flags", "scmp.com", "island.lk")     # and greg-moran, an author page
FILE_B = ("jdnews", "netflix", "status-quo", "custodia")
FILE_C = ("woai", "fox5dc", "gdnonline", "theusnews")
ALL = FILE_A + FILE_B + FILE_C


def seen_of(name: str) -> int:
    """A fixture file's first-seen time, from its name and its upload time."""
    return gdelt.seen_ns_of_file(name, UPLOAD_US[name])


def build(path, names):
    """An index of the given fixture files, written with the shipped writer: each file's English rows (the index
    holds English rows only) with the file's first-seen time, the files oldest first as add_rows asks. Returns the
    writer's counts and, by reason, the rows it left out."""
    index = gdelt.create_index(path)
    writer = index.writer(50_000_000, 1)
    seen: set[int] = set()
    counts, dropped = Counter(), Counter()
    for name in sorted(names, key=seen_of):
        rows = [{"seen_ns": seen_of(name), **gdelt.gal_fields(r)} for r in _rows(name) if r.get("lang") == "en"]
        counts["rows_en"] += len(rows)
        counts.update(gdelt.add_rows(writer, rows, seen, on_drop=lambda _r, why: dropped.update([why])))
    writer.commit()
    writer.wait_merging_threads()
    return dict(counts), dropped


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """The three fixture files in one index."""
    d = tmp_path_factory.mktemp("gdelt")
    totals, dropped = build(d / "index", NAMES)
    return d, totals, dropped


@pytest.fixture(scope="module")
def g(built):
    return gdelt.GdeltIndex(built[0] / "index")


def q(expr=None, *, hi=C, lo=None, sort="newest", limit=50, after=None, offset=0, domains=None, langs=None):
    return Query(expr=expr, sources=frozenset({"gdelt"}), domains=domains, langs=langs, lo_ns=lo, hi_ns=hi,
                 sort=sort, limit=limit, after=after, offset=offset)


def found(g, expr=None, **kw) -> set[str]:
    return {h.item["id"] for h in g.search(q(expr, **kw))}


def test_the_index_holds_each_english_row_once_at_its_first_sighting(built, g):
    d, totals, dropped = built
    assert sum(len(_rows(n)) for n in NAMES) == 17
    assert {n: seen_of(n) for n in NAMES} == dict(zip(NAMES, (A, B, C)))
    assert totals == {"rows_en": 14, "added": 12, "duplicate": 1, "untitled": 0, "non_article": 1}
    assert {k: dropped[k] for k in sorted(gdelt.NON_ARTICLE)} == {"home": 0, "hub": 1}
    assert sum(seen_of(n) // 10**9 - gdelt.file_minute_s(n) > gdelt.SEEN_DELAY_S for n in NAMES) == 3
    assert g.num_docs == 12
    assert g.get(_id(_url("greg-moran")), C) is None                  # an author page: left out
    yellen = g.get(_id(_url("yellen-urges")), C)                       # listed again a day later: kept at the first
    assert yellen["seen_at"] == "2026-06-01T00:04:09Z"
    assert list(yellen) == list(ITEM_KEYS)
    assert (yellen["source"], yellen["text"], yellen["links"], yellen["lang"]) == ("gdelt", None, [], "en")
    assert (yellen["domain"], yellen["outlet"]) == ("northernpen.ca", "Northern Pen")
    assert yellen["summary"] and yellen["url"] == _url("yellen-urges")
    assert g.get(_id(_url("gdnonline")), C)["summary"] is None        # GAL has no description for it
    assert [gdelt.url_shape(_url(f)) for f in ("greg-moran", "gdnonline", "island.lk")] == \
        ["hub", "article", "article"]
    # a front page is home; a permalink on the root path (/?p=) is not; a dated path under a listing is an article
    assert [gdelt.url_shape(u) for u in ("https://x.test", "https://x.test/", "https://x.test/?p=13484",
                                         "https://x.test/?page_id=7", "https://x.test/tag/bitcoin/",
                                         "https://x.test/category/nation/2026/06/01/assembly-dissolved",
                                         "https://x.test/author/1977/jane-doe/")] == \
        ["home", "home", "article", "article", "hub", "article", "hub"]


def test_nothing_is_visible_before_its_first_seen_time(g):
    for hi, visible in ((A - 1, ()), (A, FILE_A), (B - 1, FILE_A), (B, FILE_A + FILE_B), (C, ALL)):
        for sort in ("newest", "oldest"):
            hits = g.search(q(hi=hi, sort=sort))
            assert {h.item["id"] for h in hits} == ids(*visible)
            assert all(h.seen_ns <= hi for h in hits)
        assert found(g, Term("rate"), hi=hi, sort="relevance") == ids(*visible) & ids("island.lk", "jdnews",
                                                                                      "status-quo")
    fox = _id(_url("fox5dc"))
    assert g.get(fox, C - 1) is None and g.get(fox, C)["seen_at"] == "2026-06-02T00:35:10Z"
    assert g.get("gdelt:0000000000000000", C) is None and g.get("bwenews:1", C) is None
    assert [g.next_seen_after(t) for t in (0, A - 1, A, B, C)] == [A, A, B, C, None]
    assert {i["id"] for i in g.between(A - 1, A)} == ids(*FILE_A)
    batch = g.between(A, C)                                              # (A, C]: files B and C
    assert {i["id"] for i in batch} == ids(*FILE_B, *FILE_C)
    assert [(_ns(i["seen_at"]), i["id"]) for i in batch] == sorted((_ns(i["seen_at"]), i["id"]) for i in batch)
    assert g.between(C, C + 10**15) == [] and g.between(B, B) == []


def test_query_operators(g):
    assert found(g, Term("rate")) == ids("island.lk", "jdnews", "status-quo")     # whole words, no stemming:
    assert found(g, Term("rates")) == ids("fox5dc")                                 # "rates" is not "rate"
    assert found(g, Term("stocks")) == ids("gdnonline")
    assert found(g, Term("RATES")) == found(g, Term("rates"))
    assert found(g, Phrase(("smoking", "rate"))) == ids("jdnews")
    assert found(g, Phrase(("rate", "smoking"))) == set()                                  # order counts
    assert found(g, And((Term("rate"), Term("smoking")))) == ids("jdnews")
    assert found(g, Term("all")) == ids("jdnews") == found(g, Term("time"))              # "all-time": two words
    assert found(g, Term("u.s.")) == ids("jdnews", "theusnews")                            # one term, two tokens
    assert found(g, Phrase(("morgan", "stanley"))) == ids("morgan-stanley-flags", "scmp.com")
    assert found(g, Or((Term("netflix"), Term("dell")))) == ids("netflix", "morgan-stanley-flags")
    assert found(g, Term("fed")) == ids("custodia", "woai")
    assert found(g, And((Term("fed"), Not(Term("chair"))))) == ids("custodia")
    assert found(g, Not(Term("china"))) == ids(*ALL) - ids("yellen-urges", "scmp.com")
    assert found(g, Term("$")) == set()                                                    # nothing to find
    assert found(g, And((Term("$"), Not(Term("china"))))) == ids(*ALL) - ids("yellen-urges", "scmp.com")
    # the analyzer that turns words into terms is the index's own (tantivy's default: no stemmer)
    for word in ("Smoking", "rates", "Fed", "Reserve's", "U.S."):
        parsed = {g.searcher.doc(a).get_first("id") for _, a in
                  g.searcher.search(g.index.parse_query(f'"{word}"', ["title", "summary"]), 50).hits}
        assert found(g, Term(word.lower())) == parsed, word


def test_filters(g):
    yahoo = ids("morgan-stanley-flags", "netflix", "custodia")
    assert found(g, domains=frozenset({"finance.yahoo.com"})) == yahoo
    assert found(g, Or((Term("rate"), Term("rates"))), domains=frozenset({"economictimes.indiatimes.com",
                                                                          "fox5dc.com"})) == ids("status-quo", "fox5dc")
    assert found(g, domains=frozenset()) == set()
    assert found(g, langs=frozenset({"en"})) == ids(*ALL)
    assert found(g, langs=frozenset({"it"})) == set()                    # only English rows are indexed
    assert found(g, langs=frozenset({"en", "it"})) == ids(*ALL)
    assert g._base(q(langs=frozenset({"en"}))) == g._base(q())          # "en" costs no clause: every document is
    assert found(g, lo=B) == ids(*FILE_B, *FILE_C) and found(g, lo=B + 1, hi=C - 1) == set()
    assert found(g, lo=C + 1, hi=C) == set()


def _pages(g, sort, limit, **kw):
    out, after = [], None
    while True:
        page = g.search(q(sort=sort, limit=limit, after=after, **kw))
        assert len(page) <= limit + 1
        out += page[:limit]
        if len(page) <= limit:
            return out
        after = (page[limit - 1].seen_ns, page[limit - 1].item["id"])


def test_time_sorts_page_with_the_seen_ns_id_cursor(g):
    keys = sorted((s, i) for s, fs in ((A, FILE_A), (B, FILE_B), (C, FILE_C)) for i in ids(*fs))
    for sort, want in (("newest", keys[::-1]), ("oldest", keys)):
        for limit in (1, 2, 3, 50):
            assert [(h.seen_ns, h.item["id"]) for h in _pages(g, sort, limit)] == want, (sort, limit)
            assert all(h.score is None for h in _pages(g, sort, limit))
    # a cursor from another source's item at B: ids compare as strings ("bwenews:" < "gdelt:" < "zz")
    assert found(g, after=(B, "bwenews:1")) == ids(*FILE_A)
    assert found(g, after=(B, "zz:1")) == ids(*FILE_A, *FILE_B)
    assert found(g, sort="oldest", after=(B, "bwenews:1")) == ids(*FILE_B, *FILE_C)
    assert found(g, sort="oldest", after=(B, "zz:1")) == ids(*FILE_C)
    assert found(g, after=(A - 1, "gdelt:")) == set() and found(g, sort="oldest", after=(C, "zz")) == set()


def test_relevance_orders_by_score_then_newer_first_with_offset(g):
    full = g.search(q(Term("rate"), sort="relevance"))
    assert {h.item["id"] for h in full} == ids("island.lk", "jdnews", "status-quo")
    order = [(h.score, h.seen_ns, h.item["id"]) for h in full]       # score, then (seen_ns, id), all descending
    assert order == sorted(order, reverse=True)
    paged = [h.item["id"] for off in (0, 2) for h in g.search(q(Term("rate"), sort="relevance", limit=2,
                                                                 offset=off))[:2]]
    assert paged == [h.item["id"] for h in full]
    assert g.search(q(Term("rate"), sort="relevance", offset=3)) == []
    excl = g.search(q(Not(Term("china")), sort="relevance", limit=3, offset=1))     # no score: newer first
    assert [h.score for h in excl] == [0.0] * 4 and [h.seen_ns for h in excl] == sorted(
        (h.seen_ns for h in excl), reverse=True)


def test_relevance_statistics_come_from_the_past_only(g, tmp_path):
    """BM25's idf counts documents; at hi = B the scores must be those of an index that never held file C (up to
    BM25's average field length, which stays the whole index's)."""
    build(tmp_path / "past", NAMES[:2])
    past = gdelt.GdeltIndex(tmp_path / "past")
    assert past.num_docs == 8
    for expr in (Or((Term("fed"), Term("rate"))), Or((Term("china"), Term("stock"), Term("smoking")))):
        now = g.search(q(expr, hi=B, sort="relevance"))
        then = past.search(q(expr, hi=B, sort="relevance"))
        assert [h.item["id"] for h in now] == [h.item["id"] for h in then]
        assert all(abs(a.score - b.score) <= 0.1 * b.score for a, b in zip(now, then))


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores mode bits")
def test_opens_from_a_read_only_directory(built, tmp_path):
    """The artifact is mounted read-only; tantivy would want to write its lock file there."""
    ro = tmp_path / "ro"
    shutil.copytree(built[0] / "index", ro)
    paths = [ro, *ro.iterdir()]
    try:
        for p in paths:
            p.chmod(0o555 if p.is_dir() else 0o444)
        g = gdelt.GdeltIndex(ro)
        assert g.opened_via is not None and g.num_docs == 12
        assert found(g, Term("fed")) == ids("custodia", "woai")
    finally:
        for p in paths:
            p.chmod(0o755 if p.is_dir() else 0o644)


def _forbidden():
    return [CLOCK, re.compile(r"virtual|\bjump|replay|episode|\bsim\b|real mode|archiv|first.seen|visib",
                              re.IGNORECASE)]


def test_the_description_reads_as_a_vendors(g):
    d = g.describe()
    assert set(d) == {"id", "name", "description", "languages", "updates"}
    assert d["id"] == "gdelt" and d["languages"] == ["en"]
    text = json.dumps(d)
    assert [p.pattern for p in _forbidden() if p.search(text)] == []


# ---- the first-seen rule ------------------------------------------------------------------------------------------

def test_a_late_upload_moves_the_first_seen_time():
    minute = _ns("2026-06-01T00:01:00Z")
    name = "20260601000100.gal.json.gz"
    assert gdelt.seen_ns_of_file(name, (minute + 100 * 10**9) // 1000) == minute + 180 * 10**9   # minute + 3 min
    assert gdelt.seen_ns_of_file(name, (minute + 150_200_000_000) // 1000) == minute + 211 * 10**9   # ceil + 60 s
    with pytest.raises(ValueError):
        gdelt.seen_ns_of_file(name, None)


# ---- synthetic indexes: the statistics behind past-only relevance, and the fast-field range path ------------------

T0 = _ns("2026-05-01T00:00:00Z")
MIN = 60 * 10**9
VOC = ["bitcoin", "fed", "rate", "cut", "china", "stock", "oil", "war", "tariff", "eth"]


def _index(path, rows, per_commit=None):
    idx = gdelt.create_index(path)
    seen: set[int] = set()
    for i in range(0, len(rows), per_commit or len(rows)):
        w = idx.writer(50_000_000, 1)
        gdelt.add_rows(w, rows[i:i + (per_commit or len(rows))], seen)
        w.commit()
        w.wait_merging_threads()
    return gdelt.GdeltIndex(path)


def test_day_tables_are_complete_with_more_than_20000_instants(tmp_path):
    """reload()'s statistics hold every document even when 120 days hold 21,000 distinct first-seen instants (GAL
    writes 1-3 files a quarter-hour); the counts as of any time match brute force; the idf factor is never negative."""
    rng = random.Random(1)
    rows = []
    for day in range(120):
        for i in range(175):
            t = T0 + day * 1440 * MIN + (i // 2 * 15 + 1 + i % 2) * MIN + 186 * 10**9
            rows.append({"seen_ns": t, "url": f"https://x.test/{len(rows)}", "lang": "en", "desc": "",
                         "title": "update " + " ".join(rng.choice(VOC) for _ in range(rng.randint(1, 4)))})
    g = _index(tmp_path / "many", rows)
    assert len({r["seen_ns"] for r in rows}) == 21_000 and g.num_docs == 21_000
    assert g._days_exact and len(g._cum) == 120 and g._cum[-1] == g.num_docs
    ts = sorted(r["seen_ns"] for r in rows)
    stems = [{t for t in gdelt.ANALYZER.analyze(r["title"])} for r in rows]
    for at in rng.sample(ts, 25) + [ts[0], ts[-1] - 1, T0 + 37 * 1440 * MIN]:
        assert g._count_upto(at) == sum(1 for t in ts if t <= at)
        for word in ("bitcoin", "rate"):
            want = sum(1 for r, s in zip(rows, stems) if r["seen_ns"] <= at and word in s)
            assert g._term_upto("title", word, at) == want, (word, at)
        assert g._idf_factor("title", ["update"], at) >= 0.0       # a word in every document
    # a time 1 ns before a midnight: the aggregation's float keys would put it in the next day; counted exactly
    edge = _index(tmp_path / "edge", [{"seen_ns": T0 + 1440 * MIN - 1, "url": "https://x.test/a", "title": "fed",
                                       "lang": "en"},
                                      {"seen_ns": T0 + 1440 * MIN, "url": "https://x.test/b", "title": "fed",
                                       "lang": "en"},
                                      {"seen_ns": T0 + 2 * 1440 * MIN, "url": "https://x.test/c", "title": "fed",
                                       "lang": "en"}])
    assert not edge._days_exact and list(edge._cum) == [1, 2, 3]
    assert [edge._term_upto("title", "fed", T0 + 1440 * MIN + k) for k in (-1, 0)] == [1, 2]


def test_time_sorts_match_brute_force_on_wide_ranges(tmp_path):
    """Twelve days over several segments: ranges wider than four days read the fast field, narrower ones the inverted
    index; both time sorts with filters and cursors (another source's ids too), relevance pages through score ties,
    between() and next_seen_after() agree with brute force."""
    rng = random.Random(7)
    rows = []
    for day in range(12):
        for qh in range(96):
            if rng.random() < 0.5:
                continue
            t = T0 + day * 1440 * MIN + (qh * 15 + rng.choice((1, 2, 3))) * MIN + 186 * 10**9
            for _ in range(rng.randint(1, 4)):
                dom = rng.choice(["a.com", "b.org", "c.net"])
                rows.append({"seen_ns": t, "url": f"https://{dom}/{len(rows)}", "domain": dom, "lang": "en",
                             "title": " ".join(rng.choice(VOC) for _ in range(rng.randint(1, 3))), "desc": ""})
    g = _index(tmp_path / "wide", rows, per_commit=700)
    assert g.searcher.num_segments > 1
    docs = [(r["seen_ns"], gdelt.item_id(r["url"]), r, {t for t in gdelt.ANALYZER.analyze(r["title"])})
            for r in rows]

    def match(e, ts):
        if isinstance(e, Term):
            return all(t in ts for t in gdelt.ANALYZER.analyze(e.text))
        if isinstance(e, Or):
            return any(match(p, ts) for p in e.parts)
        if isinstance(e, Not):
            return not match(e.part, ts)
        return all(match(p, ts) for p in e.parts)

    for _ in range(250):
        hi = T0 + rng.randint(-1, 13 * 1440) * MIN + rng.choice((0, 1, 186 * 10**9))
        lo = None if rng.random() < 0.5 else hi - rng.randint(0, 9 * 1440) * MIN
        expr = rng.choice([None, Term(rng.choice(VOC)), And((Term(rng.choice(VOC)), Not(Term(rng.choice(VOC))))),
                           Or((Term(rng.choice(VOC)), Term(rng.choice(VOC))))])
        dom = None if rng.random() < 0.7 else frozenset(rng.sample(["a.com", "b.org", "c.net"], 2))
        desc, after = rng.random() < 0.5, None
        if rng.random() < 0.6:
            s, i, _r, _t = rng.choice(docs)
            after = (s, rng.choice([i, "bwenews:1", "zz", "gdelt:%016x" % rng.getrandbits(64)]))
        limit = rng.choice([1, 5, 20, 100])
        want = sorted(((s, i) for s, i, r, ts in docs if s <= hi and (lo is None or s >= lo)
                       and (dom is None or r["domain"] in dom) and (expr is None or match(expr, ts))), reverse=desc)
        if after is not None:
            want = [k for k in want if (k < after if desc else k > after)]
        got = g.search(q(expr, hi=hi, lo=lo, sort="newest" if desc else "oldest", limit=limit, after=after,
                         domains=dom))
        assert [(h.seen_ns, h.item["id"]) for h in got] == want[:limit + 1]
    inst = sorted({s for s, *_ in docs})
    for _ in range(60):
        t0 = rng.choice(inst) - rng.choice((0, 1, 5 * MIN))
        t1 = t0 + rng.choice((0, 1, 15 * MIN, 1440 * MIN))
        assert [x["id"] for x in g.between(t0, t1)] == [i for s, i in sorted((s, i) for s, i, *_ in docs
                                                                              if t0 < s <= t1)]
        assert g.next_seen_after(t0) == next((s for s in inst if s > t0), None)
    for word in ("fed", "oil"):                      # few distinct scores: pages cut through ties
        hi = T0 + 8 * 1440 * MIN
        full = g.search(q(Term(word), hi=hi, sort="relevance", limit=400))
        keys = [(h.score, h.seen_ns, h.item["id"]) for h in full]
        assert keys == sorted(keys, reverse=True) and len(full) > 50
        paged = [h.item["id"] for off in range(0, 49, 7)
                 for h in g.search(q(Term(word), hi=hi, sort="relevance", limit=7, offset=off))[:7]]
        assert paged == [h.item["id"] for h in full[:49]]
