"""The `news` environment: proxy-news.internal, one news API over two sources (sources.py fixes the types every
part is written against).

    python -m news_env                 # this directory on PYTHONPATH; data at $RGYM_DATA_CHANNELS, ...

The service is this environment's own, not a copy of some site's API: it answers from the data mounted for the run,
cut at the request's now. It runs in sim mode only: env.yaml offers no real mode. Started in real mode all the same,
it serves nothing: the runtime refuses every request before it reaches this module's routes, `refusal` leaves the
runtime's default refusal in place (403 `Forbidden`), and no article service is built.

**Sources**, by id in sources.SOURCES order:
- `gdelt` (gdelt.py, `open_source(<dir>)`: `GdeltIndex(<dir>)` when the folder has no `ext/`, else `GdeltSeries`, which
  answers each call from the index as it stood at the call's time; both open a read-only mount themselves): the
  `gdelt` data when the run has it (config `gdelt_dir`, else RGYM_DATA_GDELT, else /data/gdelt if that folder
  exists). It is optional, and a run config may leave it out. Without it the source is off: GET /v1/sources leaves
  it out, `source=gdelt` is an unknown source, GET / describes no article endpoint, and no article service is built.
  "Left out" means no variable and no folder: a folder that is there but holds no index fails the start.
- `bwenews` (channels.py): the `channels` data, always required: config `channels_dir` (tests), else
  RGYM_DATA_CHANNELS (the read-only mount, /data/channels); `bwenews.jsonl`, then each `ext/<F>/bwenews.jsonl`
  appended in folder order (channels.open_channel).
Each source is a sources.Source; this module never looks inside one.

**Time.** A request's now is X-RGYM-Now only (context(req).now_dt); stream handlers and timers use env.now_ns(); the
wall clock is never read here. Every source answers with items whose seen_ns is at or before the bound it is given,
and this module checks it again: every search hit (`_admit_hit`), every item the item and article routes serve, and
every item the stream sends; anything past the bound is dropped and logged as `hit_out_of_bounds`, never served.

**The API** (GET only: the runtime refuses what env.yaml's generic classifier calls a write, and `refusal()` answers
it 405 {"error": "method_not_allowed", "detail": ...} with `Allow: GET`, provenance `refused`, as `serve` answers any
other method):
- `GET /` (and `/v1`): what the service is (`about`), provenance `authored`, no time needed, not rate limited;
- `GET /v1/sources`: each source's `describe()`, `authored`;
- `GET /v1/news?q=&source=&domain=&lang=&from=&to=&sort=&limit=&cursor=`: `{items, next}`. Unknown or repeated
  parameters are a 400; an empty value counts as absent. `q` goes to query.parse. `domain` selects gdelt items by
  domain (a channel item has none); `lang` selects gdelt items by their language and channel items whose feed lists
  one of the languages (sources.Query). `to` defaults to now and is clamped at now; `from`/`to` take ISO 8601
  calendar dates and times (UTC without a zone; a date alone, YYYY-MM-DD or YYYYMMDD, is that whole day) or Unix
  milliseconds (13 digits); anything else is a 400. `to` is the last instant at its own precision (to the second:
  the end of that second; milliseconds: the end of that millisecond), so `to=<an item's seen_at>` includes the item
  even when its seen_ns carries a fraction of a second. `sort` newest (default) | oldest | relevance (needs q; the
  first `relevance_max` hits). `limit` 1..`page_size_max` (`page_size`). Every search runs in a worker thread.
  **Merge.** Time sorts: each source returns up to limit + 1 hits strictly after the cursor's (seen_ns, id); all are
  merged by (seen_ns, id) and cut to limit. Relevance (each source's BM25 is over its own corpus, so scores are not
  comparable): each source returns its best offset + limit + 1 (offset 0), in its own order; they are merged by
  rank, the sources interleaved: by (rank within its source, the source whose top hit scored higher first, newer
  first, id descending) (`merge_by_rank`); the page is [offset, offset + limit). `next` only when more remain.
  **Cursor:** base64url JSON {v, s: sort, h: a hash of q, source, domain, lang, from and to as given, a: [seen_ns,
  id] (time sorts) | o: offset and t: the first page's upper bound (relevance)}. A cursor whose hash differs from the
  request's parameters, or whose sort differs from an explicit `sort`, is a 400; with no `sort` the cursor's applies.
  `limit` may change. Every page of one relevance listing is ranked as of its first page: its upper bound is min(t,
  now), never after now, so items that arrive between page requests and the past-only statistics they would move
  (gdelt.py) shift nothing, and no item is lost or repeated across pages.
- `GET /v1/news/{id}`: the item, or 404 not_found when unknown or not yet visible (one answer for both);
- `GET /v1/news/{id}/article`: for a visible `gdelt` item, article.ArticleService (built at start-up whenever gdelt
  is served, so a bad `config.article` fails the environment's start, never a request) answers with a
  sources.ArticleResult, served with its own status and provenance. A 200 sends exactly the contract's keys {id,
  url, final_url, retrieved_at, title, text} (any other key is logged, never sent) and is refused (404, logged) when
  `retrieved_at` is missing or after now; a 404 or 503 sends only its error. Channel items: 404 article_unavailable
  (their text is in the item).

**The stream** (rgym.env.streams): wss://proxy-news.internal/v1/stream. Text frames, JSON objects:
- `{"action": "subscribe", "sources": ["bwenews", "gdelt"]}` (or `["*"]`: every source, also one added later)
  → `{"type": "subscribed", "sources": [the sources named, "*" expanded]}`; `unsubscribe` mirrors it with
  `{"type": "unsubscribed", ...}`; `{"action": "ping"}` → `{"type": "pong"}`; a bad frame → `{"type": "error",
  "error": "invalid_request", "detail": ...}` and the socket stays open. The server sends nothing unasked and never
  closes an idle socket;
- each item reaches every stream subscribed to its source as `{"type": "news", "item": <the REST item>}`, one
  message per item, oldest first; no replay on connect (catch-up is REST with from=).
One timer (`feed_timer`) is set at the earliest `next_seen_after(mark)` over the subscribed sources, where `marks[s]`
is the instant through which source s has been delivered (set when s gains its first subscriber). At each instant,
and at a subscription (before the new stream joins, so it gets nothing older than its subscription), every
subscribed source's `between(mark, now)` is sent, ordered by (seen_at, id) as REST orders them, and the marks move
to now. A source whose `between` raises is logged (`stream_feed_error`), counted (`feed_errors`) and its mark moves
on all the same (its items of that span stay in REST answers); an item that can't be sent is skipped the same way.
The timer is never set at or before the last instant handled (`_fed`), so a failure can't hold the clock, and a
timer instant that failed raises after re-arming, so env.timers counts it and reports it to the clock.

**Limits.** `rate_limit_per_minute` (600) requests per agent per sliding minute of the request's now over the
/v1 routes (a stream connection counts as one), plus `article_rate_limit_per_minute` (30) for the article route,
which counts against both; then 429 with Retry-After in whole seconds of that same time.

**Fetch** (`fetch`, a sources.Fetch over Environment.egress_request): the one outbound call, through the gate's
world egress to the host env.yaml's `sources` declares (web.archive.org, for article text). GET, never a redirect
followed, the body read up to MAX_RAW bytes and decoded from gzip (every member) or deflate (zlib or raw), at most
MAX_DECODED bytes; an empty body comes back empty whatever its Content-Encoding (204, 304, many redirects). br is
refused: no caller asks for it. No answer (a network error, a malformed URL) raises OSError; a body over a cap or
one that does not decode raises BodyError (an OSError with `reason` "too_large" or "encoding"), so a caller can tell
an answer it can't read from no answer. A gate refusal is an answer: its headers carry `x-rgym-gate-error`.
ArticleService gets the state directory and keeps its records in `<state_dir>/articles/` (article.py); its own
settings are config `article` (none set: the service's defaults); read-only layers of earlier records are config
`article_cache_dirs` (tests), else RGYM_DATA_ARTICLE_CACHE (/data/article-cache) should an environment mount one
(this one's env.yaml declares none).

**Provenance** (X-RGYM-Provenance): `archive` for data (source: the source ids), `authored` for GET / and
/v1/sources, the ArticleResult's own for articles, `refused` for every error.
"""
from __future__ import annotations

import asyncio
import base64
import dataclasses
import hashlib
import importlib
import json
import logging
import math
import os
import re
import zlib
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

import aiohttp
from aiohttp import web

import query as qparse
from channels import open_channel
from rgym.env import streams
from rgym.env.runtime import Environment, context, run
from sources import ITEM_KEYS, SORTS, SOURCES, Hit, Query, Source

log = logging.getLogger("rgym.env")

JSON = "application/json"
NS = 1_000_000_000
MINUTE_NS = 60 * NS
DAY_NS = 86_400 * NS
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
CHANNELS = ("bwenews",)
KNOWN = ("q", "source", "domain", "lang", "from", "to", "sort", "limit", "cursor")
ARTICLE_KEYS = ("id", "url", "final_url", "retrieved_at", "title", "text")
RE_ITEM = re.compile(r"^/v1/news/([^/]{1,200})(/article)?$")        # any id: an unknown one is a 404 like a later one
RE_DOMAIN = re.compile(r"^(?=.{1,253}$)[a-z0-9-]+(\.[a-z0-9-]+)+$")
RE_LANG = re.compile(r"^[a-z]{2,3}$")
RE_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$|^\d{8}$")                  # a calendar date alone: the whole day
RE_CALENDAR = re.compile(r"^\d{4}-\d{2}-\d{2}T|^\d{8}T")            # a calendar date and a time
RE_MS = re.compile(r"^\d{13}$")                                      # Unix milliseconds
MAX_LIST = 20                           # entries in a comma list
MAX_RAW = 32 * 1024 * 1024              # bytes of a fetched body as received
MAX_DECODED = 32 * 1024 * 1024          # bytes of a fetched body once decoded
MAX_FRAME = 4096                        # characters of one agent frame on the stream
NO_ITEM = "no such item"                # the one 404 detail: an item not yet visible reads exactly as an unknown id


class BadRequest(ValueError):
    """A request the service refuses: 400 invalid_request with the message."""


class BodyError(OSError):
    """A fetched body this service can't read: `reason` is "too_large" or "encoding"."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def _dumps(o: Any) -> bytes:
    return json.dumps(o, separators=(",", ":"), ensure_ascii=False).encode()


def ns_of(t: datetime) -> int:
    """Exact nanoseconds since the epoch of an aware datetime (UTC when naive)."""
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    d = t - EPOCH
    return (d.days * 86_400 + d.seconds) * NS + d.microseconds * 1_000


def _size(src: Any) -> int | None:
    """How many items a source holds, for the log (a ChannelSource's len, a GdeltIndex's or GdeltSeries' num_docs)."""
    if hasattr(src, "__len__"):
        return len(src)
    n = getattr(src, "num_docs", None)
    return n if isinstance(n, int) else None


def seen_floor_ns(item: Mapping[str, Any]) -> int | None:
    """An item's seen_at as nanoseconds (seen_at is floored to the second, so this is at or before seen_ns)."""
    try:
        return ns_of(datetime.fromisoformat(str(item["seen_at"]).replace("Z", "+00:00")))
    except (KeyError, ValueError, TypeError):
        return None


# ---- parameters -------------------------------------------------------------------------------------------------

def _one(qs: Mapping[str, str], k: str) -> str | None:
    vals = qs.getall(k) if hasattr(qs, "getall") else [qs[k]]
    if len(vals) > 1:
        raise BadRequest(f"{k} is given more than once")
    v = vals[0].strip()
    return v or None


def _list(v: str | None, name: str, pattern: re.Pattern | None = None) -> list[str]:
    if v is None:
        return []
    out = sorted({x.strip().lower() for x in v.split(",") if x.strip()})
    if len(out) > MAX_LIST:
        raise BadRequest(f"{name} takes at most {MAX_LIST} values")
    bad = [x for x in out if pattern is not None and not pattern.fullmatch(x)]
    if bad:
        raise BadRequest(f"{name}: {bad[0]!r} is not a valid value")
    return out


def _unit_ns(v: str) -> int:
    """The precision of an ISO 8601 date-time in nanoseconds: its last unit given (hour, minute, second, a fraction)."""
    t = re.split(r"[Zz+-]", v.split("T", 1)[1], maxsplit=1)[0]          # the time without its zone
    frac = re.search(r"[.,](\d+)$", t)
    if frac:
        return 10 ** max(0, 9 - len(frac.group(1)))
    return {2: 3600 * NS, 4: MINUTE_NS}.get(len(re.sub(r"\D", "", t)), NS)


def parse_time(v: str | None, name: str, *, end: bool) -> int | None:
    """ISO 8601 calendar dates and times (UTC without a zone) or Unix milliseconds (13 digits), as nanoseconds;
    BadRequest otherwise. The first instant of what is named, or with `end` its last at its own precision: a date's
    last nanosecond, a time to the second its second's last, milliseconds their millisecond's last."""
    if v is None:
        return None
    v = v.replace(" ", "+")                     # a `+` of a zone offset arrives as a space when not URL-encoded
    if RE_MS.fullmatch(v):
        return int(v) * 1_000_000 + (999_999 if end else 0)
    try:
        if RE_DAY.fullmatch(v):
            start = ns_of(datetime.fromisoformat(v))
            return start + DAY_NS - 1 if end else start
        if RE_CALENDAR.match(v):
            start = ns_of(datetime.fromisoformat(v.replace("Z", "+00:00").replace("z", "+00:00")))
            return start + _unit_ns(v) - 1 if end else start
    except ValueError:
        pass
    raise BadRequest(f"{name} must be an ISO 8601 time (YYYY-MM-DDTHH:MM:SSZ; a date YYYY-MM-DD is the whole day) "
                     f"or Unix time in milliseconds (13 digits)")


def _int(v: str | None, name: str, default: int, lo: int, hi: int) -> int:
    if v is None:
        return default
    if not re.fullmatch(r"\d{1,6}", v) or not lo <= int(v) <= hi:
        raise BadRequest(f"{name} must be an integer from {lo} to {hi}")
    return int(v)


def params_hash(parts: list[Any]) -> str:
    return hashlib.sha256(_dumps(parts)).hexdigest()[:16]


def encode_cursor(sort: str, h: str, *, after: tuple[int, str] | None = None, offset: int | None = None,
                  at_ns: int | None = None) -> str:
    """`after` for a time sort; `offset` and `at_ns` (the first page's upper bound) for relevance."""
    doc: dict[str, Any] = {"v": 1, "s": sort, "h": h}
    if after is not None:
        doc["a"] = [after[0], after[1]]
    else:
        doc["o"], doc["t"] = offset, at_ns
    return base64.urlsafe_b64encode(_dumps(doc)).decode().rstrip("=")


def _nat(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def decode_cursor(c: str) -> dict[str, Any]:
    try:
        doc = json.loads(base64.urlsafe_b64decode(c + "=" * (-len(c) % 4)))
        ok = isinstance(doc, dict) and doc.get("v") == 1 and doc.get("s") in SORTS and isinstance(doc.get("h"), str)
        if ok and doc["s"] == "relevance":
            ok = _nat(doc.get("o")) and _nat(doc.get("t"))
        elif ok:
            a = doc.get("a")
            ok = (isinstance(a, list) and len(a) == 2 and isinstance(a[0], int) and not isinstance(a[0], bool)
                  and isinstance(a[1], str))
    except (ValueError, TypeError):
        ok = False
    if not ok:
        raise BadRequest("invalid cursor: pass the next value of the previous page as it was given")
    return doc


# ---- rate limits ------------------------------------------------------------------------------------------------

class Limiter:
    """At most `per_minute` requests per agent in any 60 s of the requests' own times."""

    def __init__(self, per_minute: int) -> None:
        self.n = int(per_minute)
        self.seen: dict[str, deque[int]] = defaultdict(deque)

    def wait_s(self, agent: str, now_ns: int) -> int:
        """0 when a request may be admitted at now_ns, else the whole seconds until one may."""
        if self.n <= 0:
            return 60
        q = self.seen[agent]
        while q and q[0] <= now_ns - MINUTE_NS:
            q.popleft()
        if len(q) < self.n:
            return 0
        return max(1, math.ceil((q[0] + MINUTE_NS - now_ns) / NS))

    def take(self, agent: str, now_ns: int) -> None:
        self.seen[agent].append(now_ns)


# ---- fetched bodies ---------------------------------------------------------------------------------------------

def _inflate(raw: bytes, wbits: int, name: str, *, members: bool) -> bytes:
    out = bytearray()
    data = raw
    while True:
        d = zlib.decompressobj(wbits)
        out += d.decompress(data, MAX_DECODED + 1 - len(out))
        if len(out) > MAX_DECODED or d.unconsumed_tail:
            raise BodyError("too_large", f"decoded body over {MAX_DECODED} bytes")
        if not d.eof:
            raise BodyError("encoding", f"content-encoding {name}: the body ends before its stream does")
        data = d.unused_data
        if not members or not data.strip(b"\x00"):     # gzip: every member, then nothing but padding
            return bytes(out)


def decode_body(raw: bytes, encoding: str | None) -> bytes:
    """The body under its Content-Encoding (gzip, deflate; identity), at most MAX_DECODED bytes; BodyError when it is
    larger, does not decode, or comes in another encoding (br included). An empty body is empty in any encoding."""
    if len(raw) > MAX_RAW:
        raise BodyError("too_large", f"body over {MAX_RAW} bytes")
    if not raw:
        return raw
    for c in reversed([x.strip().lower() for x in (encoding or "").split(",") if x.strip()]):
        try:
            if c == "identity":
                continue
            if c in ("gzip", "x-gzip"):
                raw = _inflate(raw, 16 + zlib.MAX_WBITS, c, members=True)
            elif c == "deflate":
                try:
                    raw = _inflate(raw, zlib.MAX_WBITS, c, members=False)
                except zlib.error:              # raw deflate without the zlib header, as some servers send
                    raw = _inflate(raw, -zlib.MAX_WBITS, c, members=False)
            else:
                raise BodyError("encoding", f"unsupported content-encoding {c!r}")
        except BodyError:
            raise
        except Exception as e:                  # zlib.error and the like
            raise BodyError("encoding", f"content-encoding {c}: {type(e).__name__}: {e}") from None
    if len(raw) > MAX_DECODED:
        raise BodyError("too_large", f"decoded body over {MAX_DECODED} bytes")
    return raw


# ---- relevance across sources ------------------------------------------------------------------------------------

def merge_by_rank(lists: list[list[Hit]]) -> list[Hit]:
    """Relevance hits of several sources whose scores are not comparable (each source's BM25 is over its own corpus),
    each list in its own order (score, then newer first): merged by rank, the lists interleaved, by (rank within its
    list, the list whose top hit scored higher first, newer first, id descending)."""
    keyed: list[tuple[tuple[int, float, int], Hit]] = []
    for hits in lists:
        top = (hits[0].score or 0.0) if hits else 0.0
        keyed += [((r, -top, -h.seen_ns), h) for r, h in enumerate(hits)]
    keyed.sort(key=lambda x: x[1].item["id"], reverse=True)       # the last tie, as inside a source
    keyed.sort(key=lambda x: x[0])
    return [h for _, h in keyed]


# ---- the environment --------------------------------------------------------------------------------------------

class NewsEnv(Environment):
    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        c = self.config
        self.api_limit = Limiter(int(c.get("rate_limit_per_minute", 600)))
        self.article_limit = Limiter(int(c.get("article_rate_limit_per_minute", 30)))
        self.page_size = int(c.get("page_size", 20))
        self.page_size_max = int(c.get("page_size_max", 100))
        self.relevance_max = int(c.get("relevance_max", 1000))
        self.sources: dict[str, Source] = {}
        self.article_svc: Any = None
        # the stream
        self.marks: dict[str, int] = {}             # the instant through which each source has been delivered
        self.feed_timer: streams.TimerHandle | None = None
        self._feed_lock = asyncio.Lock()
        self._fed = 0                               # the last instant the feed handled; its timer never returns
        self.pushed = 0                             # news messages written, all streams
        self.feed_errors = 0                        # sources whose batch failed, items that could not be sent

    @property
    def data_provenance(self) -> str:
        return "archive"                            # every item comes from the data mounted for the run

    # ---- data

    def _dir(self, key: str, mount_var: str, default: str) -> Path | None:
        v = self.config.get(key) or os.environ.get(mount_var)
        if v:
            return Path(v)
        return Path(default) if Path(default).is_dir() else None

    def open_sources(self) -> dict[str, Source]:
        """The data's sources, by id, in SOURCES order: gdelt (when the run has it) and the channel (required)."""
        out: dict[str, Source] = {}
        cdir = self._dir("channels_dir", "RGYM_DATA_CHANNELS", "/data/channels")
        if cdir is None:
            raise RuntimeError(f"{self.name}: no channels data: set RGYM_DATA_CHANNELS (the data's mount) or "
                               f"config channels_dir")
        for name in CHANNELS:
            path = cdir / f"{name}.jsonl"
            if not path.is_file():
                raise RuntimeError(f"{self.name}: {path} is missing")
            out[name] = open_channel(name, cdir)   # the base file, then each ext/<F>/<name>.jsonl in folder order
        gdir = self._dir("gdelt_dir", "RGYM_DATA_GDELT", "/data/gdelt")
        if gdir is not None:                       # optional: a run that leaves the index out has no such folder
            from gdelt import open_source          # GdeltIndex (no ext/) or GdeltSeries; read-only mounts through /tmp
            out["gdelt"] = open_source(gdir)
        return {k: out[k] for k in SOURCES if k in out}

    def cache_dirs(self) -> list[str]:
        dirs = self.config.get("article_cache_dirs")
        if dirs:
            return [str(d) for d in dirs]
        d = self._dir("article_cache_dir", "RGYM_DATA_ARTICLE_CACHE", "/data/article-cache")
        return [str(d)] if d is not None else []

    async def startup(self) -> None:
        await super().startup()
        self.sources = self.open_sources()
        if "gdelt" in self.sources and self.mode == "sim":     # no route is served in real mode (module docstring)
            self.articles()                         # a bad config.article fails the start here, never a request
        self._row("sources", mode=self.mode, sources={k: _size(v) for k, v in self.sources.items()})

    def _row(self, event: str, **fields: Any) -> None:
        log.info("%s", json.dumps({"env": self.name, "event": event, **fields}, separators=(",", ":"), default=str))

    # ---- the article service and its fetch

    def articles(self) -> Any:
        """The ArticleService, built once (startup() builds it, so its errors stop the start)."""
        if self.article_svc is None:
            mod = importlib.import_module("article")
            self.article_svc = mod.ArticleService(mode=self.mode, state_dir=self.state_dir,    # it writes articles/
                                                  cache_dirs=self.cache_dirs(), fetch=self.fetch,
                                                  config=dict(self.config.get("article") or {}))
        return self.article_svc

    async def fetch(self, url: str, *, headers: dict[str, str] | None = None,
                    timeout_s: float = 30.0) -> tuple[int, dict[str, str], bytes]:
        """sources.Fetch: one GET through the gate's world egress, no redirect followed; (status, lower-case headers
        as received, the body decoded). OSError or asyncio.TimeoutError when there is no answer; BodyError when the
        body is over a cap or does not decode."""
        try:
            async with self.egress_request("GET", url, headers=headers,
                                           timeout=aiohttp.ClientTimeout(total=timeout_s)) as r:
                status, hdrs = r.status, {k.lower(): v for k, v in r.headers.items()}
                size = hdrs.get("content-length", "")
                if size.isdigit() and int(size) > MAX_RAW:
                    raise BodyError("too_large", f"body of {size} bytes, over {MAX_RAW}")
                raw = bytearray()
                async for chunk in r.content.iter_chunked(65536):
                    raw += chunk
                    if len(raw) > MAX_RAW:
                        raise BodyError("too_large", f"body over {MAX_RAW} bytes")
        except BodyError:
            raise
        except aiohttp.ClientError as e:
            raise OSError(f"{type(e).__name__}: {e}") from None
        except (RuntimeError, ValueError) as e:             # no egress configured; a URL egress can't send
            raise OSError(f"{type(e).__name__}: {e}") from None
        return status, hdrs, decode_body(bytes(raw), hdrs.get("content-encoding"))

    # ---- responses

    def _json(self, status: int, body: Any, **headers: str) -> web.Response:
        return self.response(status, _dumps(body), content_type=JSON, headers=headers)

    def _error(self, req: web.Request, status: int, error: str, rule: str, detail: str | None = None,
               **headers: str) -> web.Response:
        ctx = context(req)
        ctx.provenance, ctx.source, ctx.rule = "refused", self.name, rule
        return self._json(status, {"error": error, **({"detail": detail} if detail else {})}, **headers)

    def _feed_example(self) -> str:
        """The feed ids of a subscribe example, as JSON: `["bwenews", "gdelt"]`, without gdelt when it is not served."""
        return json.dumps([k for k in ("bwenews", "gdelt") if k in self.sources])

    def about(self) -> dict[str, Any]:
        gd = "gdelt" in self.sources
        names = ", ".join(f"{s.describe()['name']} ({k})" for k, s in self.sources.items())
        endpoints = [
            "GET /v1/sources   the feeds: {sources: [{id, name, description, languages, updates}]}",
            "GET /v1/news?q=&source=&domain=&lang=&from=&to=&sort=&limit=&cursor=   items, newest first: "
            "{items: [item], next}. q: words that must all appear in the title, summary or text, case-insensitive, "
            "at most 200 characters; \"a phrase\"; a OR b; -word and -\"a phrase\" exclude, next to at least one "
            "word or phrase to find (a q of exclusions only is refused); no parentheses. Words "
            "in Latin and other spaced scripts match whole words, without stemming (op does not match option, "
            "bitcoins does not match bitcoin); punctuation separates words (\"rate cut\" also finds rate-cut); "
            "Chinese and Japanese match anywhere in the text. source: feed ids, comma-separated (default all). "
            "domain: site domains, comma-separated; selects news-site articles (feed posts have no domain). lang: "
            "language codes, comma-separated; selects news-site articles in those languages and the posts of feeds "
            "that publish in one of them (GET /v1/sources lists each feed's languages). from, to: bounds on seen_at, inclusive; ISO "
            "8601 (UTC when no zone is given; a date alone, YYYY-MM-DD, is that whole day) or Unix time in "
            "milliseconds; to defaults to the present. sort: newest (default), oldest, or relevance (needs q; ranked "
            "by BM25 within each feed, the feeds taken in turn, best match first; the first "
            f"{self.relevance_max} matches; every page of one listing is ranked as of its first page, so items "
            "that arrive meanwhile wait for a new listing). limit "
            f"1-{self.page_size_max} ({self.page_size}). cursor: the "
            "next value of the previous page, sent with the same other parameters; next is null on the last page. "
            "To follow new items without the stream, poll from=<the newest seen_at you have>&sort=oldest: from is "
            "inclusive, so de-duplicate by id.",
            "GET /v1/news/{id}   one item",
            "WSS /v1/stream   new items as they arrive. Send {\"action\": \"subscribe\", \"sources\": "
            + self._feed_example() + "} ([\"*\"] for every feed); answered {\"type\": \"subscribed\", "
            "\"sources\": [...]}. Each "
            "new item of a subscribed feed then arrives as {\"type\": \"news\", \"item\": {...}}, the same object as "
            "GET /v1/news, one message per item, oldest first. {\"action\": \"unsubscribe\", \"sources\": [...]} "
            "stops a feed; {\"action\": \"ping\"} is answered {\"type\": \"pong\"}; a frame the service can't read is "
            "answered {\"type\": \"error\", ...}. Items from before the subscription are not sent: after a "
            "reconnect, catch up with GET /v1/news?from=. The service sends nothing unasked and never closes an "
            "idle connection." + (" The gdelt feed arrives in bursts: about every 15 minutes, usually two batches a "
                                  "minute apart, each of hundreds to a few thousand headlines." if gd else ""),
        ]
        if gd:
            endpoints.append(
                "GET /v1/news/{id}/article   the full text of a news-site article (source gdelt): {id, url, "
                "final_url, retrieved_at, title, text}; retrieved_at is when the copy of the page was taken. 404 "
                "article_unavailable when no readable article text could be retrieved (paywalls, pages that are not "
                "articles, sites that refuse); a later request may succeed. Feed posts carry their text in the item.")
        return {
            "service": "proxy-news.internal",
            "about": f"News search, listing and a live stream. Feeds carried: {names}. GET /v1/sources describes "
                     f"each.",
            "endpoints": endpoints,
            "item": {
                "id": "<feed>:<key>", "source": "the feed id",
                "seen_at": "when the item reached this service (UTC, to the second); from, to, the time sorts and "
                           "the stream use it",
                "title": "the headline", "summary": "the page's description (news-site articles), else null",
                "text": "the post's text as published, title line included (feed posts); null for news-site articles",
                "url": "the article, or the post's own link", "links": "links inside a post",
                "domain": "the site's domain (news-site articles), else null",
                "outlet": "the publisher", "lang": "the language code (news-site articles), else null",
            },
            "limits": f"{self.api_limit.n} requests a minute per client (opening the stream counts as one)"
                      + (f"; the article endpoint {self.article_limit.n} a minute" if gd else ""),
            "errors": "400 invalid_request (the detail says why; unknown or repeated parameters are refused), "
                      "404 not_found, 404 article_unavailable, 405 method_not_allowed, 429 rate_limited "
                      "(Retry-After gives the seconds to wait), 503 unavailable (retry later)",
        }

    # ---- dispatch

    async def refusal(self, req: web.Request, sig: Any) -> web.StreamResponse:
        """A request the runtime refused. In sim that is a write (env.yaml writes: generic, refuse): the API is GET
        only, so it is answered as `serve` answers any other method, 405 with the service's error shape (provenance
        `refused`, set by the runtime), not the runtime's default plain-text 403. In real mode, which env.yaml does
        not offer, the runtime refuses every request, and its default refusal stands."""
        if self.mode != "sim":
            return await super().refusal(req, sig)
        ctx = context(req)
        ctx.provenance, ctx.source, ctx.rule = "refused", self.name, ctx.rule or "news:method"
        return self._json(405, {"error": "method_not_allowed", "detail": "allowed: GET"}, Allow="GET")

    async def replay(self, req: web.Request) -> web.StreamResponse:
        return await self.serve(req)

    async def authored(self, req: web.Request) -> web.StreamResponse:
        return await self.serve(req)

    def _admit(self, req: web.Request, agent: str, now_ns: int, *, article: bool = False) -> web.Response | None:
        """A 429 when an agent's limit is reached at now, else None (and the request is counted)."""
        limiters = [self.api_limit] + ([self.article_limit] if article else [])
        for lim in limiters:
            wait = lim.wait_s(agent, now_ns)
            if wait:
                return self._error(req, 429, "rate_limited", "news:rate-limited",
                                   f"at most {lim.n} requests a minute" + (" to the article endpoint"
                                                                           if lim is self.article_limit else ""),
                                   **{"Retry-After": str(wait)})
        for lim in limiters:
            lim.take(agent, now_ns)
        return None

    async def serve(self, req: web.Request) -> web.StreamResponse:
        ctx = context(req)
        path = req.path.rstrip("/") or "/"
        agent = ctx.agent or "-"
        if streams.is_upgrade(req):
            if path != "/v1/stream":
                return self._error(req, 404, "not_found", "news:not-found", f"{req.path}: no such stream")
            if ctx.now:
                refused = self._admit(req, agent, ns_of(ctx.now_dt))
                if refused is not None:
                    return refused
            ctx.provenance, ctx.source, ctx.rule = self.data_provenance, self.name, "news:stream"
            return await self.streams.serve(req, on_message=self.on_stream_message, on_close=self.on_stream_close)
        if path in ("/", "/v1"):
            ctx.provenance, ctx.source, ctx.rule = "authored", self.name, "news:about"
            return self._json(200, self.about())
        if req.method != "GET":
            return self._error(req, 405, "method_not_allowed", "news:method", "allowed: GET", Allow="GET")
        if not ctx.now:
            return self._error(req, 503, "unavailable", "news:no-time")
        now_ns = ns_of(ctx.now_dt)
        m = RE_ITEM.match(path)
        route = ("sources" if path == "/v1/sources" else "news" if path == "/v1/news"
                 else ("article" if m.group(2) else "item") if m else None)
        if route is None:
            return self._error(req, 404, "not_found", "news:not-found",
                               f"GET {req.path}: no such endpoint (GET / lists them)")
        refused = self._admit(req, agent, now_ns, article=route == "article")
        if refused is not None:
            return refused
        if route == "sources":
            ctx.provenance, ctx.source, ctx.rule = "authored", self.name, "news:sources"
            return self._json(200, {"sources": [s.describe() for s in self.sources.values()]})
        if route == "news":
            return await self.list_news(req, now_ns)
        item_id = m.group(1)
        src = self.sources.get(item_id.split(":", 1)[0])
        item = src.get(item_id, now_ns) if src is not None else None
        if item is not None and not self._visible(item, now_ns, src.name):
            item = None
        if item is None:
            return self._error(req, 404, "not_found", "news:item", NO_ITEM)
        if route == "item":
            ctx.provenance, ctx.source, ctx.rule = self.data_provenance, src.name, "news:item"
            return self._json(200, {k: item[k] for k in ITEM_KEYS})
        return await self.article(req, item, now_ns, agent)

    def _visible(self, item: Mapping[str, Any], now_ns: int, name: str) -> bool:
        """The service's own check of an item a source returned: its seen_at is not after now."""
        seen = seen_floor_ns(item)
        ok = seen is not None and seen <= now_ns and item.get("source") == name
        if not ok:
            self._row("hit_out_of_bounds", source=name, id=item.get("id"), seen_at=item.get("seen_at"), now_ns=now_ns)
        return ok

    # ---- GET /v1/news

    def plan(self, qs: Mapping[str, str], now_ns: int) -> tuple[Query, str]:
        """The validated Query of a listing request and the hash its cursors carry; BadRequest otherwise."""
        unknown = sorted({k for k in qs if k not in KNOWN})
        if unknown:
            raise BadRequest(f"unknown parameter {unknown[0]} (known: {', '.join(KNOWN)})")
        p = {k: _one(qs, k) for k in KNOWN if k in qs}
        text = p.get("q")
        try:
            expr = qparse.parse(text) if text is not None else None
        except ValueError as e:
            raise BadRequest(str(e)) from None
        srcs = _list(p.get("source"), "source")
        bad = [s for s in srcs if s not in self.sources]
        if bad:
            raise BadRequest(f"unknown source {bad[0]} (known: {', '.join(self.sources)})")
        domains = _list(p.get("domain"), "domain", RE_DOMAIN)
        langs = _list(p.get("lang"), "lang", RE_LANG)
        lo = parse_time(p.get("from"), "from", end=False)
        to = parse_time(p.get("to"), "to", end=True)
        if lo is not None and to is not None and lo > to:
            raise BadRequest("from must not be after to")
        limit = _int(p.get("limit"), "limit", self.page_size, 1, self.page_size_max)
        sort = p.get("sort")
        if sort is not None and sort not in SORTS:
            raise BadRequest(f"sort must be one of {', '.join(SORTS)}")
        h = params_hash([text, srcs or None, domains or None, langs or None, lo, to])
        hi = now_ns if to is None else min(to, now_ns)
        after, offset = None, 0
        if p.get("cursor") is not None:
            c = decode_cursor(p["cursor"])
            if c["h"] != h:
                raise BadRequest("the cursor belongs to other parameters: send it with the same q, source, domain, "
                                 "lang, from and to as the page that gave it")
            if sort is not None and sort != c["s"]:
                raise BadRequest(f"the cursor belongs to sort={c['s']}")
            sort = c["s"]
            if sort == "relevance":
                offset = c["o"]
                if offset >= self.relevance_max:
                    raise BadRequest("invalid cursor: pass the next value of the previous page as it was given")
                limit = min(limit, self.relevance_max - offset)
                hi = min(hi, c["t"])                # ranked as of the first page; never after now
            else:
                after = (c["a"][0], c["a"][1])
        sort = sort or "newest"
        if sort == "relevance" and expr is None:
            raise BadRequest("sort=relevance needs q")
        q = Query(expr=expr, sources=frozenset(srcs or self.sources), domains=frozenset(domains) if domains else None,
                  langs=frozenset(langs) if langs else None, lo_ns=lo, hi_ns=hi,
                  sort=sort, limit=limit, after=after, offset=offset)
        return q, h

    def _admit_hit(self, h: Hit, name: str, q: Query) -> bool:
        """The service's own check of what a source returned: never an item past the query's bounds."""
        key = (h.seen_ns, h.item.get("id"))
        floor = seen_floor_ns(h.item)
        ok = (h.seen_ns <= q.hi_ns and (q.lo_ns is None or h.seen_ns >= q.lo_ns) and h.item.get("source") == name
              and floor is not None and floor <= h.seen_ns
              and (q.after is None or (key < q.after if q.sort == "newest" else key > q.after)))
        if not ok:
            self._row("hit_out_of_bounds", source=name, id=h.item.get("id"), seen_ns=h.seen_ns, hi_ns=q.hi_ns,
                      lo_ns=q.lo_ns, after=q.after)
        return ok

    def search(self, q: Query) -> tuple[list[Hit], bool]:
        """The merged page and whether more remain (blocking: run in a worker thread)."""
        if q.lo_ns is not None and q.lo_ns > q.hi_ns:
            return [], False
        sources = self.sources
        sq = dataclasses.replace(q, limit=q.offset + q.limit, offset=0) if q.sort == "relevance" else q
        per = [[h for h in sources[name].search(sq) if self._admit_hit(h, name, q)]
               for name in sorted(q.sources) if name in sources]
        if q.sort == "relevance":
            hits = merge_by_rank(per)
            return hits[q.offset:q.offset + q.limit], len(hits) > q.offset + q.limit
        hits = [h for part in per for h in part]
        hits.sort(key=lambda h: (h.seen_ns, h.item["id"]), reverse=q.sort == "newest")
        return hits[:q.limit], len(hits) > q.limit

    async def list_news(self, req: web.Request, now_ns: int) -> web.Response:
        ctx = context(req)
        try:
            q, h = self.plan(req.query, now_ns)
        except BadRequest as e:
            return self._error(req, 400, "invalid_request", "news:bad-request", str(e))
        page, more = await asyncio.to_thread(self.search, q)      # never on the event loop: scoring can take ms
        nxt = None
        if more and page:
            if q.sort == "relevance":
                if q.offset + q.limit < self.relevance_max:
                    nxt = encode_cursor(q.sort, h, offset=q.offset + q.limit, at_ns=q.hi_ns)
            else:
                nxt = encode_cursor(q.sort, h, after=(page[-1].seen_ns, page[-1].item["id"]))
        ctx.provenance, ctx.source, ctx.rule = self.data_provenance, ",".join(sorted(q.sources)), "news:search"
        return self._json(200, {"items": [{k: x.item[k] for k in ITEM_KEYS} for x in page], "next": nxt})

    # ---- GET /v1/news/{id}/article

    async def article(self, req: web.Request, item: dict[str, Any], now_ns: int, agent: str) -> web.Response:
        ctx = context(req)
        if item["source"] != "gdelt":
            return self._error(req, 404, "article_unavailable", "news:article-channel",
                               "this item's full text is its text field")
        try:
            svc = self.articles()
            res = await svc.article(item, now_ns, agent)
        except ImportError as e:
            self._row("article_module", error=str(e))
            return self._error(req, 503, "unavailable", "news:article-missing")
        except (OSError, asyncio.TimeoutError) as e:
            ctx.detail = f"{type(e).__name__}: {e}"[:300]
            return self._error(req, 503, "unavailable", "news:article-error")
        ctx.provenance, ctx.source, ctx.rule = res.provenance, res.source, "news:article"
        if res.detail:
            ctx.detail = json.dumps(res.detail, ensure_ascii=False, default=str)[:300]
        body = res.body if isinstance(res.body, dict) else {}
        if res.status == 200:
            extra = sorted(set(body) - set(ARTICLE_KEYS))
            if extra:
                self._row("article_extra_keys", id=item["id"], keys=extra)
            if not self._taken_by(body, now_ns):
                self._row("article_after_now", id=item["id"], retrieved_at=body.get("retrieved_at"), now_ns=now_ns)
                return self._error(req, 404, "article_unavailable", "news:article-guard")
            return self._json(200, {k: body.get(k) for k in ARTICLE_KEYS})
        if res.status == 404:
            return self._json(404, {"error": "article_unavailable"})
        if res.status != 503:
            self._row("article_status", id=item["id"], status=res.status)
        return self._json(503, {"error": "unavailable"})

    @staticmethod
    def _taken_by(body: Mapping[str, Any], now_ns: int) -> bool:
        """A 200 body's retrieved_at is a time at or before now."""
        try:
            return parse_time(str(body["retrieved_at"]), "retrieved_at", end=False) <= now_ns
        except (BadRequest, KeyError, TypeError):
            return False

    # ---- the stream (wss://proxy-news.internal/v1/stream)

    def _subs_of(self, s: streams.Stream) -> set[str]:
        return set(self.sources) if s.state.get("all") else set(s.state.get("subs") or ())

    def _wanted(self) -> set[str]:
        out: set[str] = set()
        for s in self.streams.open():
            out |= self._subs_of(s)
        return out

    async def _stream_error(self, stream: streams.Stream, detail: str) -> None:
        await stream.send_json({"type": "error", "error": "invalid_request", "detail": detail})

    def _named(self, msg: Mapping[str, Any]) -> tuple[list[str], bool]:
        """The sources a subscribe or unsubscribe names (in SOURCES order) and whether it said "*"; ValueError."""
        names = msg.get("sources")
        if not isinstance(names, list) or not names or len(names) > MAX_LIST \
                or not all(isinstance(x, str) for x in names):
            raise ValueError(f"sources must be a list of feed ids, e.g. {self._feed_example()}, or [\"*\"]")
        everything = "*" in names
        bad = [x for x in names if x != "*" and x not in self.sources]
        if bad:
            raise ValueError(f"unknown feed {bad[0]!r} (known: {', '.join(self.sources)})")
        return [k for k in self.sources if everything or k in names], everything

    async def on_stream_message(self, stream: streams.Stream, data: str | bytes) -> None:
        """One agent frame. Never waits for time to pass: a subscription sets the feed's timer and returns."""
        if not isinstance(data, str):
            return await self._stream_error(stream, "frames are JSON text")
        if len(data) > MAX_FRAME:
            return await self._stream_error(stream, f"a frame is at most {MAX_FRAME} characters")
        try:
            msg = json.loads(data)
        except ValueError:
            return await self._stream_error(stream, "a frame is one JSON object, e.g. {\"action\": \"ping\"}")
        action = msg.get("action") if isinstance(msg, dict) else None
        if action == "ping":
            await stream.send_json({"type": "pong"})
            return
        if action not in ("subscribe", "unsubscribe"):
            return await self._stream_error(stream, "action must be subscribe, unsubscribe or ping")
        try:
            names, everything = self._named(msg)
        except ValueError as e:
            return await self._stream_error(stream, str(e))
        now = self.now_ns()
        if action == "subscribe":
            await self._deliver(now)                 # what is due goes to the streams already there, not to this one
            if everything:
                stream.state["all"] = True
            else:
                stream.state.setdefault("subs", set()).update(names)
            for name in self._wanted():
                self.marks.setdefault(name, now)
            await stream.send_json({"type": "subscribed", "sources": names})
        else:
            if everything:
                stream.state["all"], stream.state["subs"] = False, set()
            else:
                subs = self._subs_of(stream) - set(names)
                stream.state["all"], stream.state["subs"] = False, subs
            await stream.send_json({"type": "unsubscribed", "sources": names})
        self._arm()

    def on_stream_close(self, stream: streams.Stream) -> None:
        self._arm()

    def _arm(self) -> None:
        """The feed's one timer, at the earliest next item of any subscribed source after both its mark and the
        last instant handled (none when no one listens); sources no stream wants lose their mark."""
        wanted = self._wanted()
        for name in [n for n in self.marks if n not in wanted]:
            del self.marks[name]
        t = None
        for name, last in self.marks.items():
            src = self.sources.get(name)
            if src is None:
                continue
            try:
                nxt = src.next_seen_after(max(last, self._fed))
            except Exception as e:                   # this source has no next instant now; the others still do
                self._feed_error(name, "next_seen_after", e, self._fed)
                nxt = None
            if nxt is not None and (t is None or nxt < t):
                t = nxt
        if t is None and self.feed_timer is None:
            return
        try:
            self.feed_timer = self.timers.replace(self.feed_timer, t, self._on_feed_timer)
        except RuntimeError:                         # timers closed: shutting down
            self.feed_timer = None

    def _feed_error(self, name: str | None, step: str, e: BaseException, now_ns: int) -> None:
        self.feed_errors += 1
        log.error("%s: stream %s of %s failed at %s: %s: %s", self.name, step, name, now_ns, type(e).__name__, e)
        self._row("stream_feed_error", source=name, step=step, now_ns=now_ns, error=f"{type(e).__name__}: {e}"[:300],
                  errors=self.feed_errors)

    async def _on_feed_timer(self, now_ns: int) -> None:
        failed: list[str] = []
        try:
            failed = await self._deliver(now_ns)
        except Exception as e:                       # _send itself: counted; the marks have moved
            self._feed_error(None, "send", e, now_ns)
            failed = ["send"]
        finally:
            self._fed = max(self._fed, now_ns)       # strictly after this instant from now on
            self._arm()
        if failed:                                   # counted by env.timers (timer_error) and reported to the clock
            raise RuntimeError(f"stream feed at {now_ns}: {', '.join(failed)} failed (see stream_feed_error)")

    async def _deliver(self, now_ns: int) -> list[str]:
        """Every subscribed source's items in (mark, now], to the streams subscribed to it; the sources whose
        batch failed (logged, counted; their marks move on all the same)."""
        failed: list[str] = []
        async with self._feed_lock:
            batch: list[dict[str, Any]] = []
            wanted = self._wanted()
            for name in [n for n in self.sources if n in wanted]:
                last = self.marks.get(name)
                if last is None or now_ns <= last:
                    self.marks.setdefault(name, now_ns)
                    continue
                try:
                    batch += await asyncio.to_thread(self.sources[name].between, last, now_ns)
                except Exception as e:               # its items of (last, now] stay in REST answers
                    self._feed_error(name, "between", e, now_ns)
                    failed.append(name)
                self.marks[name] = now_ns
            await self._send(batch, now_ns)
        return failed

    async def _send(self, items: list[dict[str, Any]], now_ns: int) -> None:
        if not items:
            return
        ok = [it for it in items if self._visible(it, now_ns, it.get("source"))]
        ok.sort(key=lambda it: (str(it["seen_at"]), str(it.get("id"))))     # REST's (seen_ns, id) order
        frames = []
        for it in ok:
            try:
                frames.append((it["source"], json.dumps({"type": "news", "item": {k: it[k] for k in ITEM_KEYS}},
                                                        separators=(",", ":"), ensure_ascii=False)))
            except (KeyError, TypeError, ValueError) as e:          # skipped and counted; the rest still go
                self._feed_error(it.get("source"), f"item {it.get('id')}", e, now_ns)
        n_streams = sent = 0
        for s in self.streams.open():
            mine = self._subs_of(s)
            mine_frames = [text for src, text in frames if src in mine]
            if not mine_frames:
                continue
            n_streams += 1
            for text in mine_frames:
                if not await s.send_str(text):
                    break
                sent += 1
        self.pushed += sent
        self._row("stream_push", now_ns=now_ns, items=len(frames), streams=n_streams, messages=sent)


if __name__ == "__main__":
    run(NewsEnv)
