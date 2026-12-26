"""news_env.py on the wire: GET /v1/news merges the sources (relevance by rank) and pages with cursors without
ever showing an item before its seen_at; `to` at its own precision; validation; the item and article routes (a fake
ArticleService); a source that leaks is caught; rate limits per agent; the egress fetch and its decoding; the stream
(subscribe by source, each item pushed at its seen_ns in REST's order, nothing from before the subscription, a
failing source never holds the clock); agent-facing texts free of words about how the service is run; and what the
environment is as it ships: one channel, the GDELT index optional, sim only. The channel file is written here,
one item per line, as the data ships it; the posts are made up. gdelt is a fake source except in the last section,
which writes a two-row index with the shipped writer. The REST and stream harnesses also check that no wall-clock
timer is set while serving (running_checked)."""
import asyncio
import contextlib
import gzip
import json
import re
import types
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import aiohttp
import pytest
import yaml
from aiohttp import web

import gdelt
import news_env
from channels import matcher, norm, to_item
from clock_words import CLOCK
from rgym.env.conformance import FakeEgress, assert_no_wall_timers, assert_stream_synced, running
from query import parse
from sources import ITEM_KEYS, SOURCES, ArticleResult, Hit, Query, iso

NEWS = Path(__file__).resolve().parents[3] / "src" / "rgym_trading_preview" / "envs" / "news"
HOST = "proxy-news.internal"
T = datetime(2026, 6, 10, tzinfo=timezone.utc)
S = 1_000_000_000


def at(h: float) -> datetime:
    return T + timedelta(hours=h)


def ns(h: float) -> int:
    return int(at(h).timestamp()) * S


def now(h: float) -> str:
    return at(h).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


NOW = now(2.5)


@contextlib.asynccontextmanager
async def running_checked(*args, **kw):
    """`running`, with the rule of no wall-clock timer while serving checked over the block. article.py paces its
    Archive calls on the wall clock (the Archive's limit per wall minute): reviewed, allowed."""
    async with running(*args, **kw) as h, assert_no_wall_timers(h, allow=("article.py",)):
        yield h


def _forbidden():
    """The shared pattern (clock_words), plus the words for how this service gets its data."""
    extra = re.compile(r"simulat|virtual|\bclocks?\b|jump|replay|episode|\bsim\b|real mode|archiv|wayback|recorded|"
                       r"first-seen|20\d\d", re.IGNORECASE)
    return [CLOCK, extra]


class FakeGdelt:
    """A gdelt stand-in that keeps the Source contract: filters, the time cut, both time sorts with `after`,
    relevance (score = the count of "btc" in the title) with `offset`."""
    name = "gdelt"

    def __init__(self, rows):
        self.rows = sorted(rows, key=lambda r: (r[1], r[0]["id"]))

    def visible(self, s, hi):
        return s <= hi

    def search(self, q):
        if self.name not in q.sources:
            return []
        hits = [Hit(dict(it), s, float(it["title"].lower().count("btc")) if q.sort == "relevance" else None)
                for it, s in self.rows
                if self.visible(s, q.hi_ns) and (q.lo_ns is None or s >= q.lo_ns)
                and (q.domains is None or it["domain"] in q.domains) and (q.langs is None or it["lang"] in q.langs)
                and (q.expr is None or matcher(q.expr)(norm(it["title"] + " " + it["summary"])))]
        if q.sort == "relevance":
            hits.sort(key=lambda h: (h.score, h.seen_ns, h.item["id"]), reverse=True)
            return hits[q.offset:q.offset + q.limit + 1]
        key = lambda h: (h.seen_ns, h.item["id"])                               # noqa: E731
        hits.sort(key=key, reverse=q.sort == "newest")
        if q.after is not None:
            hits = [h for h in hits if (key(h) < q.after if q.sort == "newest" else key(h) > q.after)]
        return hits[:q.limit + 1]

    def get(self, item_id, now_ns):
        return next((dict(it) for it, s in self.rows if it["id"] == item_id and self.visible(s, now_ns)), None)

    def next_seen_after(self, t_ns):
        return next((s for _, s in self.rows if s > t_ns), None)

    def between(self, t0, t1):
        return [dict(it) for it, s in self.rows if t0 < s <= t1]

    def describe(self):
        return {"id": "gdelt", "name": "Global news headlines", "description": "Headlines from news sites.",
                "languages": ["en"], "updates": "every 15 minutes"}


class LeakyGdelt(FakeGdelt):
    """A broken source: it answers with items whatever the time bound."""

    def visible(self, s, hi):
        return True


def gdelt_row(k, h, title, domain):
    s = ns(h)
    return ({"id": f"gdelt:{k:016x}", "source": "gdelt", "seen_at": iso(s), "title": title, "summary": "desc",
             "text": None, "url": f"https://{domain}/a{k}", "links": [], "domain": domain, "outlet": domain,
             "lang": "en"}, s)


GDELT = [gdelt_row(1, 1.25, "BTC ETF inflows", "x.com"), gdelt_row(2, 2.25, "btc btc rally", "y.com"),
         gdelt_row(3, 4, "BTC tomorrow", "x.com")]


def post(pid, h, text, **kw):
    return {"id": pid, "url": f"https://t.me/C/{pid}", "t_ms": int(at(h).timestamp()) * 1000, "text": text,
            "links": kw.pop("links", []), "edited": False, "fetched_utc": "2026-06-11T00:00:00Z", **kw}


# the channel's posts, by time (the post ids are labels: the service orders by the time first seen, then the id)
POSTS = [post(101, 1, "Binance EN: Binance will list BTC pairs\n\n币安重要公告: 币安将上线"),
         post(201, 1.5, "Wire: BTC breaks out\n\nWire: 比特币突破"),
         post(102, 2, "Tree News: BTC ETF APPROVED\n\nTree News: 比特币 ETF 获批"),
         post(103, 2.1, "edited later", edited=True),
         post(202, 3, "Wire: BTC tomorrow\n\nWire: 未来消息")]


@pytest.fixture
def channels_dir(tmp_path):
    """A channels folder as the data ships it: bwenews.jsonl, one item per line with its seen_ns, in time order. A
    post the item rule leaves out (103, edited) has no line."""
    out = tmp_path / "channels"
    out.mkdir()
    kept = [to_item("bwenews", p) for p in POSTS]
    assert [k for k in kept if isinstance(k, str)] == ["edited"]
    with open(out / "bwenews.jsonl", "w", encoding="utf-8") as f:
        for item, seen_ns in (k for k in kept if not isinstance(k, str)):
            f.write(json.dumps({**item, "seen_ns": seen_ns}, ensure_ascii=False) + "\n")
    return out


def spec_for(channels_dir, **config):
    """The shipped env.yaml with the test's data folder and settings."""
    spec = yaml.safe_load((NEWS / "env.yaml").read_text(encoding="utf-8"))
    spec.setdefault("behaviour", spec["modes"])     # the names the runtime read these two keys under before the
    spec.setdefault("provenance", spec["labels"])   # file format of env.yaml was fixed
    spec["config"].update({"channels_dir": str(channels_dir), **config})
    return spec


def env_class(gdelt=FakeGdelt):
    """An env class whose gdelt is `gdelt(GDELT)` (a class or a factory over the rows), or none."""
    from news_env import NewsEnv

    class Env(NewsEnv):
        def open_sources(self):
            out = super().open_sources()
            if gdelt:
                out = {"gdelt": gdelt(GDELT), **out}
            return out
    return Env


async def get(h, path, t=NOW, **kw):
    r = await h.request("GET", HOST, path, now=t, **kw)
    return r, await r.json()


async def walk(h, query, t=NOW):
    """Every item of a listing, page by page through `next`."""
    out, cursor = [], None
    while True:
        r, doc = await get(h, f"/v1/news?{query}" + (f"&cursor={cursor}" if cursor else ""), t)
        assert r.status == 200 and r.headers["X-RGYM-Provenance"] == "archive", doc
        assert all(list(it) == list(ITEM_KEYS) for it in doc["items"])
        out += doc["items"]
        cursor = doc["next"]
        if not cursor:
            return out


async def test_listing_merges_sources_pages_and_never_shows_later_items(channels_dir, tmp_path):
    visible = ["bwenews:101", "gdelt:0000000000000001", "bwenews:201", "bwenews:102", "gdelt:0000000000000002"]
    async with running_checked(env_class(), spec_for(channels_dir), mode="sim", state_dir=tmp_path / "state") as h:
        assert [i["id"] for i in await walk(h, "limit=2")] == visible[::-1]
        assert [i["id"] for i in await walk(h, "limit=2&sort=oldest")] == visible
        assert (await get(h, "/v1/news?limit=5"))[1]["next"] is None                # exactly a page: no next
        assert (await get(h, "/v1/news?limit=4"))[1]["next"] is not None
        assert [i["id"] for i in await walk(h, "to=2026-07-01")] == visible[::-1]          # clamped at now
        assert [i["id"] for i in await walk(h, f"from={iso(ns(2))}&to={iso(ns(2.25))}&sort=oldest")] == visible[3:]
        assert [i["id"] for i in await walk(h, "from=2026-06-10T02:00:00%2B00:00")] == visible[:2:-1]
        assert [i["id"] for i in await walk(h, f"from={ns(2) // 1_000_000}")] == visible[:2:-1]   # milliseconds
        assert await walk(h, f"from={iso(ns(2.5) + S)}") == []                              # from after now
        assert [i["id"] for i in await walk(h, "source=bwenews")] == ["bwenews:102", "bwenews:201", "bwenews:101"]
        assert [i["id"] for i in await walk(h, "domain=x.com")] == ["gdelt:0000000000000001"]
        assert [i["id"] for i in await walk(h, "lang=zh")] == ["bwenews:102", "bwenews:201", "bwenews:101"]
        assert [i["id"] for i in await walk(h, "lang=ko")] == ["bwenews:102", "bwenews:201", "bwenews:101"]
        assert [i["id"] for i in await walk(h, "q=btc -etf&sort=oldest")] == ["bwenews:101", "bwenews:201",
                                                                              "gdelt:0000000000000002"]
        later = await walk(h, "limit=3", now(5))
        assert [i["id"] for i in later[:3]] == ["gdelt:0000000000000003", "bwenews:202", "gdelt:0000000000000002"]
        q = Query(expr=parse("btc"), sources=frozenset(h.env.sources), domains=None, langs=None, lo_ns=None,
                  hi_ns=ns(2.5), sort="relevance", limit=50)
        per = {k: s.search(q) for k, s in h.env.sources.items()}                   # each feed in its own order
        assert [x.item["id"] for x in per["gdelt"]] == ["gdelt:0000000000000002", "gdelt:0000000000000001"]
        top = sorted(per, key=lambda k: -per[k][0].score)                          # by rank, then the feed whose
        merged = [per[k][r].item["id"] for r in range(3) for k in top if r < len(per[k])]   # top scored higher
        assert [i["id"] for i in await walk(h, "q=btc&sort=relevance&limit=2")] == merged
        r, page = await get(h, "/v1/news?q=btc&sort=relevance&limit=2")
        for bad in ("q=eth", "q=btc&sort=newest", "q=btc&source=gdelt"):
            r, doc = await get(h, f"/v1/news?{bad}&cursor={page['next']}")
            assert r.status == 400 and doc["error"] == "invalid_request"
        r, doc = await get(h, "/v1/news?cursor=bm90LWEtY3Vyc29y")
        assert r.status == 400


async def test_items_validation_and_errors(channels_dir, tmp_path):
    async with running_checked(env_class(), spec_for(channels_dir), mode="sim", state_dir=tmp_path / "state") as h:
        r, doc = await get(h, "/v1/news/bwenews:201")
        assert r.status == 200 and doc["title"] == "Wire: BTC breaks out" and doc["text"] == POSTS[1]["text"]
        future, unknown = await get(h, "/v1/news/bwenews:202"), await get(h, "/v1/news/bwenews:999")
        assert future[0].status == unknown[0].status == 404 and future[1] == unknown[1]
        r, _ = await get(h, "/v1/news/bwenews:202", now(3))
        assert r.status == 200                                                      # at its seen_at exactly
        r, doc = await get(h, "/v1/news?to=20260610&sort=oldest")                   # a basic date: the whole day
        assert r.status == 200 and len(doc["items"]) == 5
        for q in ("x=1", "q=a&q=b", "sort=relevance", "from=yesterday", "source=reddit", 'q="open', "limit=0",
                  "limit=101", "from=2026-06-10T03:00:00Z&to=2026-06-10T02:00:00Z", "domain=not_a_domain", "sort=top",
                  "from=2026", "from=1781049600", "to=2026-W24", "from=17810496000000"):   # years, seconds, weeks
            r, doc = await get(h, f"/v1/news?{q}")
            assert r.status == 400 and doc["error"] == "invalid_request" and doc["detail"], q
            assert r.headers["X-RGYM-Provenance"] == "refused"
        r, doc = await get(h, "/v1/nothing")
        assert r.status == 404
        r = await h.request("GET", HOST, "/v1/news", now="")
        assert r.status == 503
        for method in ("POST", "PUT", "DELETE"):                                   # the service's own 405, not a 403
            r = await h.request(method, HOST, "/v1/news", now=NOW, data=b"{}")
            assert (r.status, r.headers["Allow"], r.headers["X-RGYM-Provenance"]) == (405, "GET", "refused")
            assert (await r.json())["error"] == "method_not_allowed"


async def test_article_route(channels_dir, tmp_path, monkeypatch):
    calls = []

    class FakeArticles:
        def __init__(self, mode, state_dir, cache_dirs, fetch, config):
            calls.append(("init", mode, Path(state_dir), cache_dirs, callable(fetch)))

        async def article(self, item, now_ns, agent):
            calls.append(("article", item["id"], now_ns, agent))
            taken = iso(now_ns + (S if item["id"].endswith("2") else -S))     # item 2: a copy from after now
            return ArticleResult(200, {"id": item["id"], "url": item["url"], "final_url": item["url"],
                                       "retrieved_at": taken, "title": "t", "text": "body", "debug": "x"},
                                 "archive", "web.archive.org", {"capture": "x"})
    monkeypatch.setitem(__import__("sys").modules, "article", types.SimpleNamespace(ArticleService=FakeArticles))
    async with running_checked(env_class(), spec_for(channels_dir), mode="sim", state_dir=tmp_path / "state") as h:
        r, doc = await get(h, "/v1/news/gdelt:0000000000000001/article")
        assert r.status == 200 and list(doc) == ["id", "url", "final_url", "retrieved_at", "title", "text"]
        assert (r.headers["X-RGYM-Provenance"], r.headers["X-RGYM-Source"]) == ("archive", "web.archive.org")
        assert calls[0] == ("init", "sim", tmp_path / "state", [], True)
        assert calls[1] == ("article", "gdelt:0000000000000001", ns(2.5), "a0")
        r, doc = await get(h, "/v1/news/gdelt:0000000000000002/article")
        assert r.status == 404 and doc["error"] == "article_unavailable"            # retrieved after now: refused
        n = len(calls)
        r, doc = await get(h, "/v1/news/gdelt:0000000000000003/article")              # not yet seen
        assert r.status == 404 and doc["error"] == "not_found" and len(calls) == n
        r, doc = await get(h, "/v1/news/bwenews:101/article")
        assert r.status == 404 and doc["error"] == "article_unavailable" and len(calls) == n


async def test_a_bad_article_setting_fails_the_start_not_each_request(channels_dir, tmp_path):
    with pytest.raises(ValueError):
        async with running(env_class(), spec_for(channels_dir, article={"cdx_per_minuet": 10}), mode="sim",
                           state_dir=tmp_path / "state"):
            pass


async def test_relevance_pages_are_ranked_as_of_the_first_page(channels_dir, tmp_path):
    """Pages after the first keep its upper bound (never after their own now): items that arrive between page
    requests, bwenews:202 and gdelt:3 here, neither shift a page nor appear in it."""
    async with running_checked(env_class(), spec_for(channels_dir), mode="sim", state_dir=tmp_path / "state") as h:
        whole = [i["id"] for i in await walk(h, "q=btc&sort=relevance&limit=2")]
        r, page = await get(h, "/v1/news?q=btc&sort=relevance&limit=2")
        ids, cursor = [i["id"] for i in page["items"]], page["next"]
        while cursor:                                                           # the next pages, hours later
            r, page = await get(h, f"/v1/news?q=btc&sort=relevance&limit=2&cursor={cursor}", now(5))
            ids, cursor = ids + [i["id"] for i in page["items"]], page["next"]
        assert ids == whole and len(whole) == 5
        assert len(await walk(h, "q=btc&sort=relevance&limit=2", now(5))) == 7     # a new listing sees them


async def test_a_source_that_leaks_is_caught_on_every_route(channels_dir, tmp_path, monkeypatch, caplog):
    called = []
    monkeypatch.setitem(__import__("sys").modules, "article", types.SimpleNamespace(
        ArticleService=lambda **kw: types.SimpleNamespace(article=lambda *a: called.append(a))))
    caplog.set_level("INFO", logger="rgym.env")
    async with running_checked(env_class(LeakyGdelt), spec_for(channels_dir), mode="sim",
                               state_dir=tmp_path / "s") as h:
        assert [i["id"] for i in await walk(h, "source=gdelt")] == ["gdelt:0000000000000002", "gdelt:0000000000000001"]
        for path in ("/v1/news/gdelt:0000000000000003", "/v1/news/gdelt:0000000000000003/article"):
            r, doc = await get(h, path)
            assert r.status == 404 and doc["error"] == "not_found"
        assert called == [] and sum("hit_out_of_bounds" in m for m in caplog.messages) >= 3


async def test_rate_limits_per_agent(channels_dir, tmp_path):
    spec = spec_for(channels_dir, rate_limit_per_minute=3, article_rate_limit_per_minute=1)
    async with running_checked(env_class(), spec, mode="sim", state_dir=tmp_path / "state") as h:
        assert [(await get(h, "/v1/sources"))[0].status for _ in range(3)] == [200, 200, 200]
        r, doc = await get(h, "/v1/news")
        assert r.status == 429 and doc["error"] == "rate_limited" and 1 <= int(r.headers["Retry-After"]) <= 60
        assert (await get(h, "/"))[0].status == 200                                 # the description is free
        assert (await get(h, "/v1/news", agent="a1"))[0].status == 200              # per agent
        assert (await get(h, "/v1/news", now(2.5 + 1 / 60)))[0].status == 200      # a minute of request time later
        t = now(3)
        assert (await get(h, "/v1/news/bwenews:101/article", t))[0].status == 404
        r, doc = await get(h, "/v1/news/bwenews:101/article", t)
        assert r.status == 429 and "article" in doc["detail"]


async def test_fetch_goes_through_the_egress_reads_with_caps_and_decodes(channels_dir, tmp_path, monkeypatch):
    async def reply(seen, req):
        if seen.path.startswith("/big"):
            return web.Response(body=b"x" * 5000)
        return web.Response(body=gzip.compress(b"<html>page</html>"), headers={"Content-Encoding": "gzip"})
    egress = FakeEgress(reply)
    async with running(env_class(gdelt=None), spec_for(channels_dir), mode="sim", state_dir=tmp_path / "s",
                       egress=egress) as h:
        status, headers, body = await h.env.fetch("https://web.archive.org/cdx/search/cdx?url=x",
                                                  headers={"Accept-Encoding": "gzip"})
        assert (status, headers["content-encoding"], body) == (200, "gzip", b"<html>page</html>")
        assert egress.requests[-1].target == "https://web.archive.org" and egress.violations == []
        monkeypatch.setattr(news_env, "MAX_RAW", 1000)
        with pytest.raises(news_env.BodyError) as e:
            await h.env.fetch("https://example.com/big")
        assert e.value.reason == "too_large"
        with pytest.raises(OSError):
            await h.env.fetch("ftp://example.com/x")                                # a URL egress can't send
        r, doc = await get(h, "/v1/sources")
        assert [s["id"] for s in doc["sources"]] == ["bwenews"]                    # gdelt off without its data
        r, doc = await get(h, "/v1/news?source=gdelt")
        assert r.status == 400


def test_merge_by_rank_interleaves_sources_whatever_their_scale():
    def hits(src, scores, t0):
        return [Hit({"id": f"{src}:{k}"}, ns(t0 - k), sc) for k, sc in enumerate(scores)]
    big, small, tied = hits("gdelt", [50.0, 40.0, 30.0], 9), hits("bwenews", [2.0, 1.0], 5), hits("wire", [2.0], 6)
    order = [h.item["id"] for h in news_env.merge_by_rank([small, big, tied])]
    assert order == ["gdelt:0", "wire:0", "bwenews:0", "gdelt:1", "bwenews:1", "gdelt:2"]   # tie: newer first


def test_to_is_the_last_instant_at_its_own_precision():
    pt = news_env.parse_time
    assert pt("2026-06-10T02:00:00Z", "to", end=True) == ns(2) + S - 1                 # the end of that second
    assert pt("2026-06-10T02:00:00Z", "from", end=False) == ns(2)
    assert pt("2026-06-10T02:00Z", "to", end=True) == ns(2) + 60 * S - 1
    assert pt("2026-06-10T02:00:00.25+00:00", "to", end=True) == ns(2) + S // 4 + 10_000_000 - 1
    assert pt(str(ns(2) // 1_000_000), "to", end=True) == ns(2) + 999_999            # milliseconds
    assert pt("20260610T020000Z", "to", end=True) == ns(2) + S - 1


def test_decode_body_every_member_no_truncation_and_a_cap(monkeypatch):
    two = gzip.compress(b"part1-") + gzip.compress(b"part2")
    assert news_env.decode_body(two, "gzip") == b"part1-part2"
    for enc, raw in (("gzip", gzip.compress(b"y" * 4000)[:-30]), ("deflate", zlib.compress(b"y" * 4000)[:-8]),
                     ("compress", b"x")):
        with pytest.raises(news_env.BodyError) as e:
            news_env.decode_body(raw, enc)
        assert e.value.reason == "encoding", enc
    raw_deflate = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    assert news_env.decode_body(raw_deflate.compress(b"abc") + raw_deflate.flush(), "deflate") == b"abc"
    assert news_env.decode_body(zlib.compress(b"abc"), "deflate") == b"abc"
    monkeypatch.setattr(news_env, "MAX_DECODED", 1000)
    with pytest.raises(news_env.BodyError) as e:
        news_env.decode_body(gzip.compress(b"\0" * 50_000), "gzip")
    assert e.value.reason == "too_large"
    assert [news_env.decode_body(b"", enc) for enc in ("gzip", "deflate", "br")] == [b"", b"", b""]   # 204, 304, 3xx
    with pytest.raises(news_env.BodyError) as e:
        news_env.decode_body(b"\x8b\x00\x80", "br")                                 # br is refused
    assert e.value.reason == "encoding"


# ---- the stream ---------------------------------------------------------------------------------------------------

def stream_env(channels_dir, tmp_path, clock, **config):
    env = env_class()(spec_for(channels_dir, **config), mode="sim", state_dir=tmp_path / "state")
    env.now_source = lambda: clock[0]
    return env


async def recv(ws):
    return json.loads((await ws.receive(timeout=3)).data)


async def nothing(ws):
    try:
        msg = await ws.receive(timeout=0.15)
    except TimeoutError:
        return True
    raise AssertionError(f"unexpected frame {msg.data!r}")


async def step(env, clock, h):
    """The instant the feed's timer is set for: the clock lands there and the timer runs."""
    t = env.timers.earliest()
    assert t == ns(h), (t, ns(h))
    clock[0] = t
    await env.timers.run_due(t)


async def test_stream_pushes_each_item_at_its_seen_at_to_its_subscribers_and_no_replay(channels_dir, tmp_path):
    clock = [ns(1.2)]
    async with running_checked(stream_env(channels_dir, tmp_path, clock)) as h:
        a = await h.ws(HOST, "/v1/stream")
        await a.send_str(json.dumps({"action": "subscribe", "sources": ["bwenews"]}))
        assert await recv(a) == {"type": "subscribed", "sources": ["bwenews"]}      # bwenews:101 is past
        await step(h.env, clock, 1.5)
        msg = await recv(a)
        rest = (await get(h, "/v1/news/bwenews:201", now(1.5)))[1]
        assert msg == {"type": "news", "item": rest}                                # the REST item, at its seen_at
        clock[0] = ns(2)                                                             # bwenews:102 is due now
        b = await h.ws(HOST, "/v1/stream")
        await b.send_str(json.dumps({"action": "subscribe", "sources": ["*"]}))
        assert (await recv(a))["item"]["id"] == "bwenews:102"                     # to the stream already there
        assert await recv(b) == {"type": "subscribed", "sources": ["gdelt", "bwenews"]}
        await step(h.env, clock, 2.25)                                               # gdelt: only b asked for it
        assert (await recv(b))["item"]["id"] == "gdelt:0000000000000002"
        await step(h.env, clock, 3)
        assert (await recv(a))["item"]["id"] == (await recv(b))["item"]["id"] == "bwenews:202"
        await step(h.env, clock, 4)
        assert (await recv(b))["item"]["id"] == "gdelt:0000000000000003"
        assert h.env.timers.earliest() is None and await nothing(a) and await nothing(b)   # no more items: no timer
        assert h.env.pushed == 6


async def test_stream_order_at_a_shared_instant_is_rests_and_a_failing_source_never_holds_the_clock(channels_dir,
                                                                                                    tmp_path):
    class Broken(FakeGdelt):
        def between(self, t0, t1):
            raise OSError("index read failed")

    rows = GDELT + [gdelt_row(9, 3, "BTC same second", "z.com")]                 # with bwenews:202, at hour 3
    for gdelt, broken in ((FakeGdelt, False), (Broken, True)):
        clock = [ns(1.2)]
        env = env_class(lambda _rows, g=gdelt: g(rows))(spec_for(channels_dir), mode="sim", state_dir=tmp_path / "s")
        env.now_source = lambda: clock[0]
        async with running_checked(env) as h:
            ws = await h.ws(HOST, "/v1/stream")
            await ws.send_str(json.dumps({"action": "subscribe", "sources": ["*"]}))
            assert (await recv(ws))["type"] == "subscribed"
            got = []
            for hour in (1.25, 1.5, 2, 2.25, 3, 4):
                await asyncio.wait_for(step(h.env, clock, hour), 2)              # returns: the clock goes on
                if broken and hour in (1.25, 2.25, 4):
                    continue                                                    # gdelt's instants fail
                got += [(await recv(ws))["item"]["id"] for _ in range(2 if hour == 3 and not broken else 1)]
            assert await nothing(ws) and h.env.timers.earliest() is None
            rest = await walk(h, f"from={iso(ns(3))}&to={iso(ns(3))}&sort=oldest", now(3))
            if broken:
                assert got == ["bwenews:201", "bwenews:102", "bwenews:202"]
                assert h.env.feed_errors == h.env.timers.errors == 6            # gdelt's batch, every instant
            else:
                assert got[4:6] == [i["id"] for i in rest] == ["bwenews:202", "gdelt:0000000000000009"]
                assert h.env.feed_errors == 0


async def test_stream_errors_ping_and_unsubscribe_keep_the_socket(channels_dir, tmp_path):
    clock = [ns(1.2)]
    async with running_checked(stream_env(channels_dir, tmp_path, clock)) as h:
        ws = await h.ws(HOST, "/v1/stream")
        for bad in ("not json", "[1]", '{"action": "dance"}', '{"action": "subscribe", "sources": "bwenews"}',
                    '{"action": "subscribe", "sources": ["reddit"]}', '{"action": "subscribe", "sources": []}'):
            await ws.send_str(bad)
            doc = await recv(ws)
            assert doc["type"] == "error" and doc["error"] == "invalid_request" and doc["detail"], bad
        await ws.send_bytes(b"\x00")
        assert (await recv(ws))["type"] == "error"
        await ws.send_str('{"action": "ping"}')
        assert await recv(ws) == {"type": "pong"}
        await ws.send_str('{"action": "subscribe", "sources": ["bwenews"]}')
        assert (await recv(ws))["type"] == "subscribed" and h.env.timers.earliest() == ns(1.5)   # bwenews:201
        await ws.send_str('{"action": "unsubscribe", "sources": ["bwenews"]}')
        assert await recv(ws) == {"type": "unsubscribed", "sources": ["bwenews"]}
        assert h.env.timers.earliest() is None                                      # nobody listens: no timer
        r = await h.request("GET", HOST, "/v1/stream", now=NOW)                    # not an upgrade: an endpoint 404
        assert r.status == 404
        with pytest.raises(aiohttp.WSServerHandshakeError):
            await h.ws(HOST, "/v1/other")
        await assert_stream_synced(h, HOST, "/v1/stream")                           # through the stream helper


async def test_agent_facing_texts_say_nothing_of_how_the_service_runs(channels_dir, tmp_path):
    texts = []
    clock = [ns(2.5)]
    async with running_checked(stream_env(channels_dir, tmp_path, clock, rate_limit_per_minute=60)) as h:
        for path in ("/", "/v1/sources", "/v1/nothing", "/v1/news?x=1", "/v1/news?cursor=abc", "/v1/news?sort=x",
                     '/v1/news?q="a', "/v1/news?q=a OR", "/v1/news?from=x", "/v1/news?source=x", "/v1/news?limit=0",
                     "/v1/news?q=a&cursor=" + (await get(h, "/v1/news?limit=1"))[1]["next"],
                     "/v1/news/bwenews:202", "/v1/news/bwenews:101/article"):
            r = await h.request("GET", HOST, path, now=NOW)
            texts.append(await r.text())
        ws = await h.ws(HOST, "/v1/stream")
        for frame in ("x", '{"action": "x"}', '{"action": "subscribe", "sources": ["x"]}', '{"action": "ping"}',
                      '{"action": "subscribe", "sources": ["*"]}', '{"action": "unsubscribe", "sources": ["*"]}'):
            await ws.send_str(frame)
            texts.append((await ws.receive(timeout=3)).data)
        await ws.send_str("x" * 5000)
        texts.append((await ws.receive(timeout=3)).data)
        for _ in range(60):
            r = await h.request("GET", HOST, "/v1/sources", now=NOW)
        texts.append(await r.text())
        assert r.status == 429
    texts.append(yaml.safe_load((NEWS / "env.yaml").read_text(encoding="utf-8"))["summary"])
    hits = [(p.pattern, t[:120]) for t in texts for p in _forbidden() if p.search(t)]
    assert hits == []


# ---- the environment as it ships: one channel, the GDELT index optional, sim only -----------------------------------

def tiny_index(folder):
    """A GDELT index of two made-up rows, written with the shipped writer."""
    rows = [{"url": f"https://k-news.example/2026/06/10/story-{k}-with-a-long-slug", "title": title, "desc": "made up",
             "domain": "k-news.example", "outletName": "K News", "lang": "en", "seen_ns": ns(k)}
            for k, title in ((1, "K00 lists on Exchange K"), (2, "K01 fund approved"))]
    index = gdelt.create_index(folder)
    writer = index.writer(50_000_000, 1)
    assert gdelt.add_rows(writer, rows, set())["added"] == 2
    writer.commit()
    writer.wait_merging_threads()
    return folder


async def test_it_starts_on_the_channel_alone_and_then_serves_no_gdelt(channels_dir, tmp_path):
    assert SOURCES == ("gdelt", "bwenews")
    async with running(news_env.NewsEnv, spec_for(channels_dir), mode="sim", state_dir=tmp_path / "state") as h:
        assert h.env.article_svc is None                                    # no index: no article service is built
        r, doc = await get(h, "/v1/sources")
        assert r.status == 200 and [s["id"] for s in doc["sources"]] == ["bwenews"]
        r, doc = await get(h, "/v1/news")
        assert r.status == 200 and [i["id"] for i in doc["items"]] == ["bwenews:102", "bwenews:201", "bwenews:101"]
        assert (await get(h, "/v1/news?source=gdelt"))[0].status == 400    # an unknown source
        for path in ("/v1/news/gdelt:0000000000000001", "/v1/news/gdelt:0000000000000001/article"):
            assert (await get(h, path))[0].status == 404
        r, about = await get(h, "/")
        assert r.status == 200 and not any("/article" in e for e in about["endpoints"])
        assert "gdelt" not in json.dumps(about)                             # nothing it says names the feed it lacks


async def test_with_the_index_both_feeds_and_the_article_service_are_there(channels_dir, tmp_path):
    spec = spec_for(channels_dir, gdelt_dir=str(tiny_index(tmp_path / "gdelt")))
    async with running(news_env.NewsEnv, spec, mode="sim", state_dir=tmp_path / "state") as h:
        svc = h.env.article_svc
        assert svc is not None and (svc.cfg["cdx_per_minute"], svc.cfg["replay_per_minute"]) == (20, 30)
        r, doc = await get(h, "/v1/sources")
        assert [s["id"] for s in doc["sources"]] == ["gdelt", "bwenews"]
        r, doc = await get(h, "/v1/news")
        assert sorted(i["source"] for i in doc["items"]) == ["bwenews", "bwenews", "bwenews", "gdelt", "gdelt"]
        assert any("/article" in e for e in (await get(h, "/"))[1]["endpoints"])


async def test_a_gdelt_folder_without_an_index_fails_the_start(channels_dir, tmp_path):
    (tmp_path / "empty").mkdir()
    with pytest.raises(ValueError):
        async with running(news_env.NewsEnv, spec_for(channels_dir, gdelt_dir=str(tmp_path / "empty")), mode="sim",
                           state_dir=tmp_path / "state"):
            pass


async def test_started_in_real_mode_it_refuses_every_request(channels_dir, tmp_path):
    spec = spec_for(channels_dir, gdelt_dir=str(tiny_index(tmp_path / "gdelt")))
    async with running(news_env.NewsEnv, spec, mode="real", state_dir=tmp_path / "state") as h:
        assert h.env.article_svc is None
        for method, path in (("GET", "/"), ("GET", "/v1/sources"), ("GET", "/v1/news"), ("POST", "/v1/news")):
            r = await h.request(method, HOST, path, now=NOW)
            assert r.status == 403 and r.headers["X-RGYM-Provenance"] == "refused", (method, path, await r.text())
        with pytest.raises(aiohttp.WSServerHandshakeError):
            await h.ws(HOST, "/v1/stream", now=NOW)
        assert not h.egress.requests                                        # and it called nothing itself
