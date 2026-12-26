"""Full text of a `gdelt` item: GET /v1/news/{id}/article on proxy-news.internal, answered from the Internet
Archive's capture of the page taken at or before the request's now (the strict rule below).

news_env.py owns the route, the per-agent limit and the response; it calls

    svc = ArticleService(mode, state_dir, cache_dirs, fetch, config)
    result = await svc.article(item, now_ns, agent)       # a sources.ArticleResult: 200 | 404 | 503

`mode` is "sim": this service answers from Archive captures only and refuses to be built in another mode. `item` is
the news item (sources.ITEM_KEYS); `now_ns` the request's now (X-RGYM-Now); `fetch` the gate's world egress
(sources.Fetch: no redirect followed, the body decoded, a gate refusal a response with `x-rgym-gate-error`). The
answers: 200 {id, url, final_url, retrieved_at, title, text}, 404 {"error": "article_unavailable"}, 503 {"error":
"unavailable"} (the shape common to URL-to-text services). `config` is env.yaml `config.article`; a key not in
DEFAULTS is refused (ValueError), so a misspelt setting can't pass unnoticed.

**A request at now T:**
1. **The URL's capture list.** From a cache layer if one has it, else one CDX request without `to`
   (`<cdx_url>?url=<url>&output=json&fl=timestamp,original,statuscode,digest,mimetype,length&limit=<cdx_limit>`).
   Rows come oldest first; when the answer fills `cdx_limit`, one more request with `limit=-<cdx_limit>` adds the
   newest rows (the CDX server's negative limit), so a heavily captured page keeps both ends and loses at most a
   stretch in the middle: the answer can then be an older capture, never a later one. The list is stored as of this
   lookup (the index gains captures late and loses them when a publisher withdraws), and later requests are answered
   from it, with one exception:
2. **A list is final for T** when it was fetched at least `final_after_s` (48 h) of wall time after T: by then the
   index holds every capture taken up to T (it lags crawls by 3 to 10 hours). A list fetched sooner after T is
   *provisional* for T, as happens to a run whose window ends close to the day it is run. A provisional list
   answers, and, if this run looked it up itself, is looked up again when a request comes `refresh_after_s` (1 h) of
   the run's time after its last lookup (not by the request whose lookup it just was): the new rows are added to the
   old (a row once listed stays, so a capture served before stays choosable). A failed re-lookup leaves the list as
   it was. A list from a read-only layer is final by definition and never looked up again, so runs given the same
   layer get the same answers; its copy in the run's layer is marked `frozen`, which keeps that true after a
   restart. Either way the list records the latest now it answered for while provisional (`answered_ns`, every
   requester's now, including those that shared one lookup).
3. **The capture.** The latest row with timestamp <= T (both 14-digit UTC, T floored to the second: the CDX `to`
   rule), status 200, an HTML mimetype, and `original` equal to the item's URL once the scheme, a default port and a
   leading `www.` are set aside (and percent-escapes written alike). A trailing slash, another path or another
   query is another page. Revisit rows (status `-`) don't count.
4. **None:** 404. The same request later can succeed, once a capture's time has passed.
5. **The bytes.** `<replay_url><timestamp>id_/<original>` with that exact timestamp. One redirect is followed when
   it stays on that timestamp and `id_` and names the same capture's URL in another form (the same page key, or the
   key with one trailing slash added, which a few captures in a hundred need); `final_url` is then the URL fetched.
   Any other redirect, one without a Location or with one that doesn't parse, is 404 with no second call. Never a
   fetch by approximate timestamp: the replay endpoint jumps to the nearest capture, which can be later than T. The
   answer's own `Memento-Datetime` (RFC 7089) must name the chosen capture: a different time is 404, none at all is
   503.
6. **The text.** trafilatura (Apache-2.0; the versions of requirements.txt), plain text with paragraphs on their
   own lines, tables kept, comments dropped (`extract()` below). No article text is 404: under `min_chars`
   characters, a page with no article marker in its metadata (author, tag, quote and section pages), or a
   subscription, consent or robot-check stub. Each kept text record names the version of trafilatura and of every
   installed package it depends on (`extractor`), since any of them can change an extracted text.
7. **200** with `final_url` (the capture's `original`, or the URL form a followed redirect named) and
   `retrieved_at` = the capture's time, as its Memento-Datetime confirmed. Provenance `archive`, source
   `web.archive.org`, whether the text was fetched now or taken from a cache layer (it is the same capture);
   `detail` says which. A guard in `_sim` checks again, before a 200 leaves, that the confirmed capture time is the
   chosen one and is at or before T.

**What is kept, and what is not.** Only the Archive's own answers about a capture or a URL are permanent:
- a capture list: the CDX answer 200 with a JSON body (`[]` when there are no captures; an empty body is no
  answer), or the Archive's withdrawal of the publisher from its index, a CDX 403 without `x-rgym-gate-error` whose
  body says the query "requires authorization"; that is 404 and kept. The replay redirects are never walked to find
  a capture the index won't list: that would work around a restriction the publisher asked for;
- a capture: its text or why it has none (from a 200 whose Memento-Datetime matches), or `gone` for the Archive's
  own 403, 404 or 410.
Everything else is 503 and not kept: a response carrying `x-rgym-gate-error` (the gate refused or couldn't connect:
an answer from the gate, not from the Archive), any other 4xx, a 5xx, a 429, a network error, and a body the
image has no decoder for. A replay redirect not followed, a Memento-Datetime mismatch, a body that wouldn't decode
and a page the extractor fails on are 404 for this process (remembered in memory, so the capture isn't fetched
again) and never stored: none of them is the Archive's statement about the capture. (Extraction has no time limit:
one would make an answer depend on the machine's speed; `max_bytes` bounds the work.) list_ok and text_ok state
these rules; a record that is malformed (wrong types, rows that aren't lists of strings) is no record. Anything
unexpected while answering is logged and answered 503, never an unhandled error.

**Upstream trouble and the back-off.** No call goes to the Archive for `backoff_s` (60 s: the server was seen to
refuse connections for about a minute after a burst of quick calls), and every request that needs one is answered
503 at once, after: a 429; a refused connection, which behind the gate is a 502 or 504 with `x-rgym-gate-error:
upstream_error | upstream_timeout` (a direct ConnectionRefusedError counts too); or two failures in a row, each a
network error or a 5xx. Any other answer from the Archive resets the count. A gate refusal (a 4xx with
`x-rgym-gate-error`) is the run's configuration, not the Archive's state: 503, logged, no back-off. A body that
wouldn't decode is an answer, not a network error.

**Calls to the Archive** are serialized on one kept-alive connection: at most `cdx_per_minute` CDX calls (20: 36 a
minute drew a 429 when measured, 21 ran clean) and `replay_per_minute` capture fetches (30), each a token bucket on
the wall clock; a call that would wait more than `queue_max_s` for its turn is 503 at once. Concurrent requests for
one URL share one lookup and one capture fetch. The limits are per process: runs on one machine share its IP
address, so with N of them running at once each needs `cdx_per_minute` = 20 / N and `replay_per_minute` = 30 / N
(this environment's `config.article`).

**The cache.** Layers with one layout:

    captures/<h[:2]>/<h>.json         the capture list of one URL (h: capture_key of the URL)
    texts/<h[:2]>/<h>/<ts>.json       the outcome of one capture: its title and text, or why it has none

The run's own layer at `<state_dir>/articles/` (`episode` in the code) is consulted first and is the only one
written; then the read-only layers of `cache_dirs` (folders of records in the same layout; env.yaml declares none),
in order. The run's layer comes first so that a run resumed from a checkpoint keeps every capture list it had used,
and so the capture it had served, even when another read-only layer is mounted. A record taken from a read-only
layer is copied into the run's layer (a capture list marked `frozen`), so the run's state holds every capture list
it used and every text the agent saw. Writes are atomic (a temporary file, then a rename). Capture lists are also
held in memory, at most 4,096 of them and 250,000 rows in all (the oldest go first; the run's layer has every one).

**Clocks.** Answers depend only on `now_ns` and the stored records. The wall clock is read for three things that
are not behaviour inside the run: the token buckets and the back-off (an upstream limit per wall minute, whatever
the run's now), and the `fetched_wall` stamp of each stored record (when the upstream answered). The final/
provisional test compares that stored stamp with T; it never reads the wall clock while answering. So a request can
wait on the wall clock for its call slot, at most `queue_max_s` (30 s): the one wall-clock wait while serving,
accepted because the Archive's limit is per wall minute; it changes only an answer's latency, or makes it a 503,
never which capture is served. Text extraction has no wall-clock limit (a limit would make an answer depend on the
machine).
"""
from __future__ import annotations

import asyncio
import calendar
import datetime as _dt
import email.utils
import hashlib
import importlib.metadata
import json
import logging
import math
import os
import re
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Sequence
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

from sources import ArticleResult, Fetch, iso

log = logging.getLogger("rgym.env")

DEFAULTS: dict[str, Any] = {
    "cdx_url": "http://web.archive.org/cdx/search/cdx",
    "replay_url": "https://web.archive.org/web/",
    "cdx_limit": 2000,              # rows of one CDX answer; a full one gets a second call for the newest rows
    "cdx_per_minute": 20,           # per process: 20 / N for N runs sharing one IP address
    "cdx_burst": 2,
    "replay_per_minute": 30,        # one capture every 5 s per script drew no refusal when measured
    "replay_burst": 3,
    "backoff_s": 60.0,              # after a 429, a refused connection, or two failures in a row
    "queue_max_s": 30.0,            # a call that would wait longer than this for its turn answers 503 at once
    "timeout_s": 30.0,              # per upstream call (measured: CDX p99 9.9 s, max 15 s)
    "final_after_s": 172_800.0,     # a capture list is final for T when fetched >= 48 h after T
    "refresh_after_s": 3_600.0,     # a provisional list is looked up again 1 h (the run's time) after its last lookup
    "min_chars": 500,               # shorter extracted text is no article (paywall stubs measured 258-790)
    "max_bytes": 8_000_000,         # larger pages are not extracted (the largest capture measured: 1.4 MB)
    "user_agent": "Mozilla/5.0 (compatible; news-article-text/1.0)",
}

ARCHIVE = "web.archive.org"
CDX_FIELDS = ("timestamp", "original", "statuscode", "digest", "mimetype", "length")
REDIRECTS = (301, 302, 303, 307, 308)
KEPT_GONE = (403, 404, 410)             # the only non-200 answers about a page that are kept
HTML_TYPES = ("text/html", "application/xhtml+xml")
GATE_ERROR = "x-rgym-gate-error"        # on a response the gate built itself
GATE_UPSTREAM = ("upstream_error", "upstream_timeout")   # the gate couldn't connect to the upstream, or timed out
WITHDRAWN = "requires authorization"    # the CDX 403 body for a publisher withdrawn from the index
BODY_ERRORS = ("too_large", "encoding", "decoder_missing")
RE_TS = re.compile(r"^\d{14}$")
RE_REPLAY = re.compile(r"^/web/(\d{14})id_/(.+)$", re.S)
RECORD_VERSION = 2
_MEMO_MAX = 4096                        # capture lists held in memory (and outcomes remembered as not kept)
_MEMO_ROWS = 250_000                    # ... and their rows in all (~450 bytes each: a 2,430-row list takes 1.1 MB)
NS = 1_000_000_000

# Text that marks a page with no article in it, looked for only in short extractions (< 1,500 characters).
_STUB_MARKERS = ("subscribe to continue", "subscribe to read", "already a subscriber", "sign in to continue reading",
                 "log in to continue reading", "this content is for subscribers", "enable javascript",
                 "are you a robot", "verify you are human", "please verify you are a human", "access denied",
                 "we use cookies", "accept all cookies", "manage cookie preferences")
_RE_OG_TYPE = re.compile(r"""<meta\s[^>]*?(?:property|name)\s*=\s*["']og:type["'][^>]*>""", re.I)
_RE_CONTENT = re.compile(r"""content\s*=\s*["']([^"']*)["']""", re.I)
_RE_LD_TYPE = re.compile(r'"@type"\s*:\s*(\[[^\]]{0,400}\]|"[^"]{0,80}")')
_RE_NAME = re.compile(r'"([^"]+)"')
_ARTICLE_TYPES = ("BlogPosting", "LiveBlogPosting", "Report", "NewsArticle")


class Unavailable(Exception):
    """The upstream gave no usable answer now (503, not kept)."""


class Undecodable(Exception):
    """An answer arrived, but its body couldn't be read (`reason`: one of BODY_ERRORS)."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def body_error(e: BaseException) -> str | None:
    """The BODY_ERRORS reason when a Fetch failure is a body that couldn't be read rather than a missing answer:
    news_env.fetch's BodyError, an OSError whose `reason` is "too_large", "encoding" or "decoder_missing" (the image
    lacks the decoder: an image fault rather than the page's). Only when it has no such reason, the OSError messages
    of an older fetch."""
    if not isinstance(e, OSError):
        return None
    r = getattr(e, "reason", None)
    if isinstance(r, str) and r in BODY_ERRORS:
        return r
    m = str(e)
    if "decoder installed" in m:
        return "decoder_missing"
    if m.startswith(("decoded body over", "body over", "body of ")):
        return "too_large"
    if m.startswith(("content-encoding ", "unsupported content-encoding")):
        return "encoding"
    return None


def capture_key(url: str) -> str:
    """The cache key of a URL as the item gives it: 32 hex of its sha256 (the record repeats the URL)."""
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]


def ts14(now_ns: int) -> str:
    """now as a CDX timestamp, floored to the second."""
    return time.strftime("%Y%m%d%H%M%S", time.gmtime(now_ns // NS))


def ts_iso(ts: str) -> str:
    return f"{ts[0:4]}-{ts[4:6]}-{ts[6:8]}T{ts[8:10]}:{ts[10:12]}:{ts[12:14]}Z"


def _iso_ns(s: Any) -> int | None:
    try:
        return calendar.timegm(time.strptime(str(s), "%Y-%m-%dT%H:%M:%SZ")) * NS
    except ValueError:
        return None


def memento_ts(value: str | None) -> str | None:
    """A Memento-Datetime header (an HTTP date, RFC 7089) as a 14-digit UTC timestamp; None if absent or unreadable."""
    if not value:
        return None
    try:
        d = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if d is None:
        return None
    if d.tzinfo is None:                        # "-0000" parses naive; the header is UTC by definition
        d = d.replace(tzinfo=_dt.timezone.utc)
    return d.astimezone(_dt.timezone.utc).strftime("%Y%m%d%H%M%S")


def _hostname(url: Any) -> str:
    """The URL's host in lower case; "" when it has none or doesn't parse."""
    try:
        return (urlsplit(str(url)).hostname or "").lower()
    except ValueError:
        return ""


def _join(base: str, location: Any) -> str | None:
    """The absolute URL a redirect's Location names; None when there is none or it doesn't parse (a bad host, port
    or IPv6 literal)."""
    if not isinstance(location, str) or not location.strip():
        return None
    try:
        url = urljoin(base, location.strip())
        p = urlsplit(url)
        _ = p.hostname, p.port
    except ValueError:
        return None
    return url


def _norm_escapes(s: str) -> str:
    s = quote(s, safe="/%:@!$&'()*+,;=-._~[]")
    return re.sub(r"%[0-9a-fA-F]{2}", lambda m: m.group(0).upper(), s)


def page_key(url: str) -> str | None:
    """A URL with only the scheme, a default port and a leading `www.` set aside, and percent-escapes written alike
    (upper-case hex, non-ASCII encoded). Two URLs name the same page for the capture rule exactly when their keys are
    equal: `a/b` and `a/b/` differ. None for a URL that doesn't parse."""
    try:
        p = urlsplit(url.strip())
        host = (p.hostname or "").lower()
        port = p.port
    except ValueError:
        return None
    if not host:
        return None
    if host.startswith("www."):
        host = host[4:]
    port_s = "" if port in (None, 80, 443) else f":{port}"
    path = _norm_escapes(p.path or "/")
    query = _norm_escapes(p.query)
    return host + port_s + path + ("?" + query if query else "")


def _slash_key(url: str) -> str | None:
    """page_key of the URL with one trailing slash added to its path (None if it already ends in one)."""
    try:
        p = urlsplit(url.strip())
    except ValueError:
        return None
    if (p.path or "/").endswith("/"):
        return None
    return page_key(urlunsplit((p.scheme, p.netloc, p.path + "/", p.query, "")))


@dataclass(frozen=True)
class Capture:
    ts: str
    original: str
    digest: str


def choose(rows: Sequence[Sequence[str]], url: str, now14: str) -> Capture | None:
    """The strict rule: the latest row with timestamp <= now14, status 200, an HTML mimetype and the
    item's page as `original`. Rows are [timestamp, original, statuscode, digest, mimetype, length]."""
    want = page_key(url)
    best: Capture | None = None
    for r in rows:
        if len(r) < 5:
            continue
        ts, original, status, digest, mime = r[0], r[1], r[2], r[3], (r[4] or "").lower()
        if not RE_TS.match(ts or "") or ts > now14 or status != "200":
            continue
        if not mime.startswith(HTML_TYPES):
            continue
        if want is None or page_key(original or "") != want:
            continue
        if best is None or ts > best.ts or (ts == best.ts and original == url):
            best = Capture(ts, original, digest or "")
    return best


# ---- what is kept ---------------------------------------------------------------------------------------------------

def _int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _opt_str(rec: Mapping[str, Any], key: str) -> bool:
    return rec.get(key) is None or isinstance(rec.get(key), str)


def rows_ok(rows: Any) -> bool:
    """CDX rows as stored: a list of lists of at least five strings (CDX_FIELDS order)."""
    return isinstance(rows, list) and all(
        isinstance(r, list) and len(r) >= 5 and all(isinstance(x, str) for x in r) for r in rows)


def list_ok(rec: Any) -> bool:
    """A capture list worth keeping: the index's answer (200 and its rows) or its withdrawal of the publisher (403
    with the index's own body), stamped with when it was fetched. A list cut at the limit without its newest rows
    (record version 1) is incomplete, and is looked up again. Anything malformed is no list (never an error)."""
    try:
        if not isinstance(rec, dict) or not isinstance(rec.get("url"), str):
            return False
        w, v = rec.get("fetched_wall"), rec.get("v") or 1
        if not isinstance(w, (int, float)) or isinstance(w, bool) or not math.isfinite(w) or not _int(v):
            return False
        if any(k in rec and not _int(rec[k]) for k in ("asked_ns", "answered_ns")):
            return False
        if not rows_ok(rec.get("rows", [])):
            return False
        if rec.get("answer") == 200:
            if rec.get("truncated") and v < 2:
                return False
            return isinstance(rec.get("rows"), list)
        return rec.get("answer") == 403 and WITHDRAWN in str(rec.get("error") or "").lower()
    except Exception:                           # noqa: BLE001 — a record is data; a bad one is no record
        return False


def text_ok(rec: Any, ts: str) -> bool:
    """A capture outcome worth keeping: from a 200 whose Memento-Datetime is the capture's, or the Archive's own 403,
    404 or 410 for it."""
    try:
        if not isinstance(rec, dict) or rec.get("ts") != ts or not isinstance(rec.get("url"), str):
            return False
        if not (_opt_str(rec, "final_url") and _opt_str(rec, "title") and _opt_str(rec, "reason")):
            return False
        st = rec.get("status")
        if st == "gone":
            return rec.get("http") in KEPT_GONE
        if st in ("ok", "no_text"):
            return (rec.get("http") == 200 and rec.get("memento") == ts
                    and (st == "no_text" or isinstance(rec.get("text"), str)))
        return False
    except Exception:                           # noqa: BLE001
        return False


def list_asked_ns(rec: Mapping[str, Any]) -> int:
    """The run's now of the list's latest lookup (records of version 1: their first_now)."""
    v = rec.get("asked_ns")
    if isinstance(v, int):
        return v
    return _iso_ns(rec.get("first_now")) or 0


def list_answered_ns(rec: Mapping[str, Any]) -> int:
    """The latest now the list is known to have answered for."""
    v = rec.get("answered_ns")
    return max(list_asked_ns(rec), v if isinstance(v, int) else 0)


def list_final_for(rec: Mapping[str, Any], t_ns: int, final_after_s: float = DEFAULTS["final_after_s"]) -> bool:
    """The list was fetched at least final_after_s after t_ns: it holds every capture taken up to t_ns."""
    w = rec.get("fetched_wall")
    return isinstance(w, (int, float)) and w * NS >= t_ns + final_after_s * NS


def list_final(rec: Mapping[str, Any], final_after_s: float = DEFAULTS["final_after_s"]) -> bool:
    """Final for every now it answered for."""
    return list_final_for(rec, list_answered_ns(rec), final_after_s)


# ---- text extraction ------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Extracted:
    ok: bool
    title: str | None
    text: str
    reason: str | None              # None when ok; short | not_article | stub | not_html | too_large | empty


_PACKAGES: dict[str, str] | None = None
_RE_REQ = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[([^\]]*)\])?")
_RE_EXTRA = re.compile(r"""extra\s*==\s*["']([^"']+)["']""")


def _norm_name(s: str) -> str:
    """A package or extra name as PEP 503 / PEP 685 compare them."""
    return re.sub(r"[-_.]+", "-", s.strip()).lower()


def extraction_packages() -> dict[str, str]:
    """trafilatura and every installed package it depends on, directly or not (extras followed where a requirement
    asks for them), with their versions: everything whose version can change an extracted text."""
    global _PACKAGES
    if _PACKAGES is not None:
        return dict(_PACKAGES)
    out: dict[str, str] = {}
    todo: list[tuple[str, frozenset[str]]] = [("trafilatura", frozenset())]
    done: set[tuple[str, frozenset[str]]] = set()
    while todo:
        name, extras = todo.pop()
        if (name.lower(), extras) in done:
            continue
        done.add((name.lower(), extras))
        try:
            dist = importlib.metadata.distribution(name)
        except importlib.metadata.PackageNotFoundError:
            continue
        out[_norm_name(dist.metadata["Name"])] = dist.version
        for req in dist.requires or []:
            m = _RE_REQ.match(req)
            if not m:
                continue
            marker = req.split(";", 1)[1] if ";" in req else ""
            ex = _RE_EXTRA.search(marker)
            if ex and _norm_name(ex.group(1)) not in extras:
                continue
            todo.append((m.group(1), frozenset(_norm_name(x) for x in (m.group(2) or "").split(",") if x.strip())))
    _PACKAGES = dict(sorted(out.items()))
    return dict(_PACKAGES)


def _article_marker(html: str, pagetype: str | None) -> bool:
    """The page says it is an article: og:type (or trafilatura's page type) names one, or its JSON-LD has an
    Article-type node (NewsArticle, ReportageNewsArticle, BlogPosting, ...)."""
    if pagetype and "article" in pagetype.lower():
        return True
    for m in _RE_OG_TYPE.finditer(html):
        c = _RE_CONTENT.search(m.group(0))
        if c and "article" in c.group(1).lower():
            return True
    for m in _RE_LD_TYPE.finditer(html):
        for name in _RE_NAME.findall(m.group(1)):
            name = name.rsplit("/", 1)[-1]
            if name.endswith("Article") or name in _ARTICLE_TYPES:
                return True
    return False


def extract(body: bytes, url: str, *, min_chars: int = DEFAULTS["min_chars"]) -> Extracted:
    """Title and article text of one HTML page, or why it has none (CPU-bound: run it in a thread)."""
    import trafilatura                  # imported on first use (~0.1 s, ~45 MB)
    if not body.strip():
        return Extracted(False, None, "", "empty")
    doc = trafilatura.bare_extraction(body, url=url, with_metadata=True, include_comments=False,
                                      include_tables=True, include_images=False, include_links=False,
                                      include_formatting=False, favor_precision=True, deduplicate=False)
    text = ((doc.text if doc is not None else None) or "").strip()
    title = ((doc.title if doc is not None else None) or "").strip() or None
    pagetype = doc.pagetype if doc is not None else None
    if len(text) < min_chars:
        return Extracted(False, title, text, "short")
    if not _article_marker(body.decode("utf-8", "replace"), pagetype):
        return Extracted(False, title, text, "not_article")
    if len(text) < 1500:
        low = text.lower()
        if any(m in low for m in _STUB_MARKERS):
            return Extracted(False, title, text, "stub")
    return Extracted(True, title, text, None)


# ---- the cache ------------------------------------------------------------------------------------------------------

def write_json_atomic(path: Path, obj: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class Layer:
    """One cache layer: a directory with captures/ and texts/ (module docstring)."""

    def __init__(self, root: str | os.PathLike, *, writable: bool, name: str) -> None:
        self.root, self.writable, self.name = Path(root), writable, name

    def captures_path(self, h: str) -> Path:
        return self.root / "captures" / h[:2] / f"{h}.json"

    def text_path(self, h: str, ts: str) -> Path:
        return self.root / "texts" / h[:2] / h / f"{ts}.json"

    def read(self, path: Path, url: str) -> dict | None:
        """The record at `path` if it is a record of `url`; a missing, unreadable or foreign file is no record."""
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as e:
            log.warning("article cache: unreadable %s: %s", path, e)
            return None
        return rec if isinstance(rec, dict) and rec.get("url") == url else None

    def write(self, path: Path, rec: Mapping[str, Any]) -> None:
        if not self.writable:
            raise RuntimeError(f"article cache layer {self.root} is read-only")
        write_json_atomic(path, rec)


class TokenBucket:
    """A rate limit on the wall clock (monotonic seconds). The Archive limits calls per wall minute per IP address,
    whatever the run's now is, so this is an upstream limit and not behaviour inside the run."""

    def __init__(self, per_minute: float, burst: float, monotonic: Callable[[], float]) -> None:
        self.rate = max(per_minute, 1e-9) / 60.0
        self.cap = max(burst, 1.0)
        self.tokens = self.cap
        self.monotonic = monotonic
        self.t = monotonic()

    def _refill(self) -> None:
        now = self.monotonic()
        self.tokens = min(self.cap, self.tokens + (now - self.t) * self.rate)
        self.t = now

    def wait_s(self) -> float:
        """Seconds until a token is free (0 when one is)."""
        self._refill()
        return 0.0 if self.tokens >= 1 else (1 - self.tokens) / self.rate

    def take(self) -> None:
        self._refill()
        self.tokens -= 1


def _union_rows(a: Sequence[Sequence[str]], b: Sequence[Sequence[str]]) -> list[list[str]]:
    """Both row lists, each row once, oldest first."""
    return [list(r) for r in sorted({tuple(str(x) for x in r) for r in [*a, *b]})]


# ---- the service ----------------------------------------------------------------------------------------------------

class ArticleService:
    """GET /v1/news/{id}/article for one environment process (module docstring)."""

    def __init__(self, mode: str, state_dir: str | os.PathLike, cache_dirs: Sequence[str | os.PathLike],
                 fetch: Fetch, config: Mapping[str, Any] | None = None, *,
                 monotonic: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
                 sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep) -> None:
        if mode != "sim":
            raise ValueError(f"mode must be sim, not {mode!r}: the article text comes from Internet Archive captures "
                             f"only")
        unknown = sorted(set(config or {}) - set(DEFAULTS))
        if unknown:
            raise ValueError(f"article settings: unknown {', '.join(map(repr, unknown))}; "
                             f"the settings are {', '.join(DEFAULTS)}")
        self.mode = mode
        self.cfg: dict[str, Any] = {**DEFAULTS, **(config or {})}
        self.fetch = fetch
        self.monotonic, self.wall, self.sleep = monotonic, wall, sleep
        self.episode = Layer(Path(state_dir) / "articles", writable=True, name="episode")
        self.layers: list[Layer] = [Layer(d, writable=False, name=f"cache{i}") for i, d in enumerate(cache_dirs)]
        self._cdx_bucket = TokenBucket(self.cfg["cdx_per_minute"], self.cfg["cdx_burst"], monotonic)
        self._replay_bucket = TokenBucket(self.cfg["replay_per_minute"], self.cfg["replay_burst"], monotonic)
        self._net: asyncio.Lock | None = None
        self._queued = 0
        self._backoff_until = 0.0
        self._failures = 0                      # network errors and 5xx in a row from the Archive
        self._inflight: dict[tuple, asyncio.Future] = {}
        self._memo: dict[str, dict] = {}        # url -> its capture list, oldest remembered first
        self._memo_rows = 0                     # rows of the lists in _memo
        self._unkept: dict[tuple, dict] = {}    # outcomes answered 404 for this process and never stored
        self.headers = {"User-Agent": self.cfg["user_agent"], "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
                        "Accept-Encoding": "gzip"}

    # ---- the entry point

    async def article(self, item: Mapping[str, Any], now_ns: int, agent: str | None = None) -> ArticleResult:
        url = item.get("url")
        if not isinstance(url, str) or page_key(url) is None or not url.lower().startswith(("http://", "https://")):
            return self._refused(404, {"reason": "no_url"})
        try:
            return await self._sim(item, url, now_ns)
        except Exception as e:                  # noqa: BLE001 — never a 500: logged, and 503 like any failure
            log.exception("article: unexpected failure for %s", url[:200])
            return self._refused(503, {"url": url, "reason": "internal", "error": f"{type(e).__name__}"})

    # ---- the answer from the Archive's captures

    async def _sim(self, item: Mapping[str, Any], url: str, now_ns: int) -> ArticleResult:
        now14 = ts14(now_ns)
        detail: dict[str, Any] = {"url": url, "now": ts_iso(now14)}
        try:
            lst, detail["cdx"] = await self._captures(url, now_ns)
        except Unavailable as e:
            return self._refused(503, {**detail, "reason": "upstream", "error": str(e)})
        if lst.get("answer") != 200:
            return self._refused(404, {**detail, "reason": "withdrawn"})
        rows = lst.get("rows") or []
        cap = choose(rows, url, now14)
        if cap is None:
            return self._refused(404, {**detail, "reason": "no_capture", "rows": len(rows)})
        detail["capture"] = cap.ts
        try:
            rec, detail["text"] = await self._text(url, cap)
        except Unavailable as e:
            return self._refused(503, {**detail, "reason": "upstream", "error": str(e)})
        if rec.get("status") != "ok":
            return self._refused(404, {**detail, "reason": rec.get("reason") or rec.get("status")})
        # the guard: the capture the Archive confirmed is the one chosen, taken at or before now
        mem = rec.get("memento")
        if rec.get("ts") != cap.ts or mem != cap.ts or not RE_TS.match(str(mem)) or str(mem) > now14:
            log.error("article: capture %s (confirmed %s) of %s is not one at or before %s", cap.ts, mem, url, now14)
            return self._refused(404, {**detail, "reason": "guard"})
        detail["chars"] = len(rec.get("text") or "")
        body = {"id": item.get("id"), "url": url, "final_url": rec.get("final_url") or cap.original,
                "retrieved_at": ts_iso(str(mem)), "title": rec.get("title"), "text": rec.get("text")}
        return ArticleResult(200, body, "archive", ARCHIVE, detail)

    async def _captures(self, url: str, now_ns: int) -> tuple[dict, str]:
        """(capture list, where it came from: memo | episode | cache<i> | fetched | shared | refreshed)."""
        h = capture_key(url)
        rec = self._memo.get(url)
        where = "memo"
        if rec is None:
            found = self._read_layers(lambda L: L.captures_path(h), url, list_ok, frozen=True)
            if found is None:
                rec, where = await self._shared(("cdx", url), lambda: self._lookup(url, h, now_ns, None))
            else:
                rec, where = found
                self._remember(url, rec)
        final_after = float(self.cfg["final_after_s"])
        if list_final_for(rec, now_ns, final_after):
            return rec, where
        # Provisional for now. Only a list this run looked up itself is looked up again, once now is
        # refresh_after_s past its last lookup, and not by the requests its lookup just answered.
        if (not rec.get("frozen") and where not in ("fetched", "shared")
                and now_ns >= list_asked_ns(rec) + float(self.cfg["refresh_after_s"]) * NS):
            old = rec
            try:
                rec, how = await self._shared(("cdx", url), lambda: self._lookup(url, h, now_ns, old))
                where = "refreshed" if how == "fetched" else how
            except Unavailable as e:
                log.info("article: the capture list of %s stays as it was (%s)", url, e)
        return self._answered(url, h, rec, now_ns, final_after), where

    def _answered(self, url: str, h: str, rec: dict, now_ns: int, final_after: float) -> dict:
        """The list to answer from, with now recorded in `answered_ns` when the list is provisional for it. The base
        is the latest list this process stored for the URL, so requesters that shared one lookup and finish in any
        order leave the largest now (no await between the read and the write)."""
        if list_final_for(rec, now_ns, final_after):
            return rec
        cur = self._memo.get(url)
        if cur is not None and list_asked_ns(cur) >= list_asked_ns(rec):
            rec = cur
        if now_ns > list_answered_ns(rec) and not list_final_for(rec, now_ns, final_after):
            rec = {**rec, "answered_ns": now_ns}
            self.episode.write(self.episode.captures_path(h), rec)
            self._remember(url, rec)
        return rec

    def _cdx_query(self, url: str, limit: int) -> str:
        return f"{self.cfg['cdx_url']}?url={quote(url, safe='')}&output=json&fl={','.join(CDX_FIELDS)}&limit={limit}"

    async def _cdx(self, q: str) -> tuple[int, dict[str, str], bytes]:
        try:
            status, headers, body = await self._archive(q, "cdx")
            if status in REDIRECTS:             # an http -> https move of the index itself, once
                loc = _join(q, headers.get("location"))
                if loc is not None and _hostname(loc) == ARCHIVE and urlsplit(loc).path.startswith("/cdx/"):
                    status, headers, body = await self._archive(loc, "cdx")
        except Undecodable as e:                  # an index answer that didn't decode: no list to keep
            raise Unavailable(str(e)) from None
        return status, headers, body

    async def _lookup(self, url: str, h: str, now_ns: int, old: dict | None) -> dict:
        """One lookup of the URL's capture list (a first one, or again for a provisional `old`), stored."""
        limit = int(self.cfg["cdx_limit"])
        q = self._cdx_query(url, limit)
        status, _, body = await self._cdx(q)
        rec: dict[str, Any] = {"v": RECORD_VERSION, "url": url, "query": q, "answer": status,
                               "fetched_wall": round(self.wall(), 3), "first_now": iso(now_ns),
                               "asked_ns": now_ns, "answered_ns": now_ns}
        if status == 200:
            rows = _parse_cdx(body)
            if rows is None:
                raise Unavailable("cdx answer is empty or not JSON")
            truncated = len(rows) >= limit
            if truncated:                       # the newest rows as well (a negative limit: the last N)
                st2, _, body2 = await self._cdx(self._cdx_query(url, -limit))
                rows2 = _parse_cdx(body2) if st2 == 200 else None
                if rows2 is None:
                    raise Unavailable(f"cdx newest rows answered {st2}")
                rows = _union_rows(rows, rows2)
            rec.update(fields=list(CDX_FIELDS), rows=rows, truncated=truncated)
        elif status == 403 and WITHDRAWN in body[:2000].decode("utf-8", "replace").lower():
            rec.update(rows=[], error=body[:300].decode("utf-8", "replace"))
        else:
            raise Unavailable(f"cdx answered {status}")
        if old is not None:
            rec["first_now"] = old.get("first_now", rec["first_now"])
            rec["lookups"] = (old["lookups"] if _int(old.get("lookups")) else 1) + 1
            rec["answered_ns"] = max(list_answered_ns(old), now_ns)
            if old.get("answer") == 200:
                if status == 200:
                    rec["rows"] = _union_rows(old.get("rows") or [], rec["rows"])
                    rec["truncated"] = bool(rec.get("truncated") or old.get("truncated"))
                else:                           # withdrawn since: the rows it listed stay, the stamp doesn't move
                    rec = {**old, "asked_ns": now_ns, "answered_ns": rec["answered_ns"], "lookups": rec["lookups"],
                           "withdrawn_wall": rec["fetched_wall"]}
        self.episode.write(self.episode.captures_path(h), rec)
        self._remember(url, rec)
        return rec

    async def _text(self, url: str, cap: Capture) -> tuple[dict, str]:
        """(outcome record of this capture, where it came from)."""
        if ("text", url, cap.ts) in self._unkept:
            return self._unkept[("text", url, cap.ts)], "memo"
        h = capture_key(url)
        found = self._read_layers(lambda L: L.text_path(h, cap.ts), url, lambda r: text_ok(r, cap.ts))
        if found is not None:
            return found
        return await self._shared(("text", url, cap.ts), lambda: self._fetch_capture(url, h, cap))

    def _same_capture(self, loc: str, cap: Capture) -> str | None:
        """The URL a replay redirect names, if it is this capture's URL in another form (module docstring, step 5)."""
        try:
            p = urlsplit(loc)
            host = p.hostname
        except ValueError:
            return None
        m = RE_REPLAY.match(p.path + ("?" + p.query if p.query else ""))
        if host != ARCHIVE or not m or m.group(1) != cap.ts:
            return None
        target = m.group(2)
        key = page_key(target)
        return target if key is not None and key in (page_key(cap.original), _slash_key(cap.original)) else None

    async def _fetch_capture(self, url: str, h: str, cap: Capture) -> dict:
        base = self.cfg["replay_url"]
        target = f"{base}{cap.ts}id_/{quote(cap.original, safe=':/?&=%+,;@!$()*~-._' + chr(39))}"
        rec: dict[str, Any] = {"v": RECORD_VERSION, "url": url, "ts": cap.ts, "original": cap.original,
                               "final_url": cap.original, "digest": cap.digest}
        try:
            status, headers, body = await self._archive(target, "replay")
            if status in REDIRECTS:             # no Location, a bad one, or one back to itself: not followed
                loc = _join(target, headers.get("location"))
                rec["redirect"] = (loc or str(headers.get("location") or ""))[:500]
                followed = self._same_capture(loc, cap) if loc is not None and loc != target else None
                if followed is not None:
                    rec["final_url"] = followed
                    status, headers, body = await self._archive(loc, "replay")
        except Undecodable as e:
            if e.reason == "decoder_missing":
                log.error("article: %s", e)
                raise Unavailable(str(e)) from None
            return self._not_kept(("text", url, cap.ts), {**rec, "status": "no_text", "reason": e.reason})
        rec.update(http=status, fetched_wall=round(self.wall(), 3))
        if headers.get("x-archive-src"):
            rec["archive_src"] = headers["x-archive-src"][:200]
        if status in REDIRECTS:                 # elsewhere: another capture or another page
            return self._not_kept(("text", url, cap.ts), {**rec, "status": "gone", "reason": "redirect"})
        if status in KEPT_GONE:
            rec.update(status="gone", reason=f"http_{status}")
            self.episode.write(self.episode.text_path(h, cap.ts), rec)
            return rec
        if status != 200:
            raise Unavailable(f"replay answered {status}")
        mem = memento_ts(headers.get("memento-datetime"))
        if mem is None:
            raise Unavailable("replay answer without a Memento-Datetime")
        rec["memento"] = mem
        if mem != cap.ts:
            log.warning("article: the replay of %s at %s answered with the capture of %s", url, cap.ts, mem)
            return self._not_kept(("text", url, cap.ts), {**rec, "status": "gone", "reason": "memento_mismatch"})
        rec.update(await self._extracted(headers, body, rec["final_url"]))
        if rec.get("kept") is False:
            return self._not_kept(("text", url, cap.ts), rec)
        self.episode.write(self.episode.text_path(h, cap.ts), rec)
        return rec

    async def _extracted(self, headers: Mapping[str, str], body: bytes, url: str) -> dict:
        """{status: ok | no_text, reason, title, text, chars, extractor} of a page answered 200."""
        ctype = (headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        if ctype and not ctype.startswith(HTML_TYPES):
            return {"status": "no_text", "reason": "not_html"}
        if len(body) > int(self.cfg["max_bytes"]):
            return {"status": "no_text", "reason": "too_large"}
        min_chars = int(self.cfg["min_chars"])
        try:
            ex = await asyncio.to_thread(extract, body, url, min_chars=min_chars)
        except Exception:                       # the extractor's own failure: no text, and nothing to keep
            log.exception("article: extraction failed for %s", url[:200])
            return {"status": "no_text", "reason": "extract_error", "kept": False}
        stamp = {"packages": extraction_packages(), "min_chars": min_chars}
        if not ex.ok:
            return {"status": "no_text", "reason": ex.reason, "chars": len(ex.text), "extractor": stamp}
        return {"status": "ok", "title": ex.title, "text": ex.text, "chars": len(ex.text), "extractor": stamp}

    # ---- the Archive connection

    async def _archive(self, url: str, kind: str) -> tuple[int, dict[str, str], bytes]:
        """One call to the Archive, serialized, inside its rate limit and outside a back-off: an answer from the
        Archive itself with a status below 500 other than 429. Anything else raises Unavailable (module docstring,
        "Upstream trouble"); a body that couldn't be read raises Undecodable."""
        if self.monotonic() < self._backoff_until:
            raise Unavailable("backing off")
        bucket = self._cdx_bucket if kind == "cdx" else self._replay_bucket
        per_call = 60.0 / max(float(self.cfg[f"{kind}_per_minute"]), 1e-9)
        if bucket.wait_s() + self._queued * per_call > float(self.cfg["queue_max_s"]):
            raise Unavailable("queue full")
        if self._net is None:
            self._net = asyncio.Lock()
        self._queued += 1
        try:
            async with self._net:
                if self.monotonic() < self._backoff_until:
                    raise Unavailable("backing off")
                wait = bucket.wait_s()
                if wait > 0:
                    await self.sleep(wait)
                bucket.take()
                try:
                    status, headers, body = await self.fetch(url, headers=dict(self.headers),
                                                             timeout_s=float(self.cfg["timeout_s"]))
                except asyncio.CancelledError:
                    raise
                except ConnectionRefusedError as e:
                    self._back_off(f"refused: {e}")
                    raise Unavailable("connection refused") from None
                except Exception as e:          # any failure of the call
                    reason = body_error(e)
                    if reason is not None:
                        raise Undecodable(reason, f"{kind} body: {e}"[:200]) from None
                    self._failed(f"{type(e).__name__}: {e}")
                    raise Unavailable(f"{type(e).__name__}: {e}"[:200]) from None
        finally:
            self._queued -= 1
        headers = {k.lower(): v for k, v in (headers or {}).items()}
        gate = headers.get(GATE_ERROR)
        if gate:
            if gate in GATE_UPSTREAM:           # behind the gate, a refused or timed-out connection
                self._back_off(f"{kind}: gate {status} {gate}")
            elif status >= 500:
                self._failed(f"{kind}: gate {status} {gate}")
            else:
                log.warning("article: the gate refused a %s call (%s %s): %s", kind, status, gate, url[:200])
            raise Unavailable(f"{kind}: gate {status} {gate}")
        if status == 429:
            self._back_off(f"{kind} answered 429")
            raise Unavailable(f"{kind} answered 429")
        if status >= 500:
            self._failed(f"{kind} answered {status}")
            raise Unavailable(f"{kind} answered {status}")
        self._failures = 0
        return status, headers, body

    def _failed(self, why: str) -> None:
        self._failures += 1
        if self._failures >= 2:
            self._back_off(f"two failures in a row, the last: {why}")

    def _back_off(self, why: str) -> None:
        self._backoff_until = self.monotonic() + float(self.cfg["backoff_s"])
        self._failures = 0
        log.warning("article: no calls to %s for %.0f s (%s)", ARCHIVE, float(self.cfg["backoff_s"]), why)

    # ---- helpers

    async def _shared(self, key: tuple, factory: Callable[[], Awaitable[dict]]) -> tuple[dict, str]:
        """(the result of one task per key, "fetched" for the request that started it or "shared"); a requester
        that goes away doesn't cancel it."""
        fut = self._inflight.get(key)
        how = "shared"
        if fut is None:
            fut = asyncio.ensure_future(factory())
            self._inflight[key] = fut

            def _done(f: asyncio.Future) -> None:
                self._inflight.pop(key, None)
                if not f.cancelled():
                    f.exception()               # retrieved here, so an unshared failure isn't logged as lost

            fut.add_done_callback(_done)
            how = "fetched"
        return await asyncio.shield(fut), how

    def _read_layers(self, path_of: Callable[[Layer], Path], url: str, valid: Callable[[dict], bool], *,
                     frozen: bool = False) -> tuple[dict, str] | None:
        """The valid record of the run's layer, else of the first read-only layer that has one (then copied into
        the run's layer, marked `frozen` when asked: a capture list from a read-only layer is never looked up
        again)."""
        rec = self.episode.read(path_of(self.episode), url)
        if rec is not None and valid(rec):
            return rec, "episode"
        for layer in self.layers:
            rec = layer.read(path_of(layer), url)
            if rec is not None and valid(rec):
                if frozen:
                    rec = {**rec, "frozen": True}
                self.episode.write(path_of(self.episode), rec)
                return rec, layer.name
        return None

    def _remember(self, url: str, rec: dict) -> None:
        """Hold a capture list in memory: at most _MEMO_MAX lists and _MEMO_ROWS rows in all, the oldest dropped first
        (each is in the run's layer)."""
        old = self._memo.pop(url, None)
        if old is not None:
            self._memo_rows -= len(old.get("rows") or ())
        n = len(rec.get("rows") or ())
        while self._memo and (len(self._memo) >= _MEMO_MAX or self._memo_rows + n > _MEMO_ROWS):
            first = next(iter(self._memo))
            self._memo_rows -= len(self._memo.pop(first).get("rows") or ())
        self._memo[url] = rec
        self._memo_rows += n

    def _not_kept(self, key: tuple, rec: dict) -> dict:
        """An outcome answered 404 for this process and never stored (module docstring, "What is kept")."""
        if len(self._unkept) >= _MEMO_MAX:
            self._unkept.clear()
        rec = {**rec, "kept": False}
        self._unkept[key] = rec
        return rec

    def _refused(self, status: int, detail: dict) -> ArticleResult:
        """404 article_unavailable or 503 unavailable. Source: the Archive."""
        body = {"error": "article_unavailable"} if status == 404 else {"error": "unavailable"}
        return ArticleResult(status, body, "refused", ARCHIVE, detail)


def _parse_cdx(body: bytes) -> list[list[str]] | None:
    """CDX JSON (a header row, then one row per capture) as rows in CDX_FIELDS order; None if it isn't JSON. The
    server answers `[]` when there are no captures, so an empty body is no answer (a cut or failed reply)."""
    if not body.strip():
        return None
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if not isinstance(data, list) or not data:
        return [] if isinstance(data, list) else None
    head = data[0]
    if not (isinstance(head, list) and "timestamp" in head):
        return None
    idx = [head.index(f) if f in head else None for f in CDX_FIELDS]
    out = []
    for r in data[1:]:
        if isinstance(r, list) and r:
            out.append([str(r[i]) if i is not None and i < len(r) else "" for i in idx])
    return out
