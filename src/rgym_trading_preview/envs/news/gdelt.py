"""The `gdelt` news source: the English rows of GDELT 3.0's Article List ("GAL") in a tantivy index, each visible
from its first-seen time.

    GdeltIndex(index_dir)     a sources.Source over a built index
    open_source(folder)       what the service opens: GdeltIndex(folder) when the folder has no extension, else
                              GdeltSeries(folder) (below)
    schema(), create_index(), add_rows(writer, rows, seen), url_shape(url), seen_ns_of_file(name, upload_us)
                              the index's layout and how rows go in: what a program that builds an index for this
                              reader must use (the tests build their small indexes with them)

**The data folder and its extensions.** The base index's files lie flat at the folder's root and never change. An
extension is how the index grows after its first release: one folder per extension, `ext/<F>/index/` (F a date,
YYYY-MM-DD), a separate tantivy index of exactly the documents seen from F up to the extension's end, each URL not
already in an earlier part. Opening base and extensions as one index would change earlier answers (BM25's average
field length, and the idf correction's whole-index term, are over every segment the searcher holds), so GdeltSeries
answers each call from the index **as it stood then**: for a time bound T (a search's hi_ns, get()'s now, between()'s
t1), the union of the base and the extensions 1..k, where k is the newest extension whose first seen_ns m_k is at or
before T. A union is a fresh /tmp folder of symlinks to every part's segment files with a segment list (meta.json)
written for it: the base's, with the extensions' segments appended, schema and index settings checked equal
(union_folder; no file of the data folder is opened for writing, and no segment is merged). Unions open lazily and
stay open. So a query before m_1 gets exactly the base's answer, one after it the answer one whole index of the same
documents would give (scores and order), and a later extension changes no answer of an earlier period (m_{k+1} is at
or after F_{k+1}, where the parts before it end). `next_seen_after`, `has_hash`, `num_docs`, `min_ns` and `max_ns` use
the newest union (every part): the stream's next-item timer must see the next part, or a subscription open across an
extension's start would stop. An extension with no document is skipped.

**The first-seen time** (`seen_ns`) of a row is the later of its GAL file's minute + SEEN_DELAY_S (3 min) and the
file's upload time, rounded up to the second, + UPLOAD_DELAY_S (1 min): a service polling GAL every minute has the
rows by then. GDELT uploads each file about 125-140 s after the minute in its name, so the upload term decides for
nearly every file (seen = minute + 186-201 s); a file written late, or rewritten, is seen late too. The upload time
is the generation number of the file's object in GDELT's public bucket. GAL's own `date` field mixes publication and
crawl times and is never used for visibility. **Each URL is listed once**, at its first sighting since the index's
start: a page GDELT sees again and again keeps its first `seen_ns` and its first row.

**Pages that aren't articles**: rows whose URL has the shape `hub` (author, tag, topic, category, profile pages) or
`home` (a site's front page) are left out when rows go in (add_rows, NON_ARTICLE). `section` (a short slug with no
digit) is kept: on a labelled sample too many such URLs were articles to drop the class. url_shape() is a rule on
the URL alone:
    home     the path is empty or "/" and there is no query string (`https://site/?p=12345`, a WordPress
             permalink, is an article: an empty path with a query is `article` when the query holds a digit, else
             `section`)
    hub      a path segment names a listing (HUB_SEGMENTS), the last segment is not a long slug or an id, and the
             path holds no date before its last segment (/YYYY/MM/ or YYYY-MM-DD: `/category/nation/2026/06/01/slug`
             is an article; a year alone is not a date, `/author/1977/name/` is a hub)
    section  no digit anywhere in the path, the last segment has at most two words (split on - _ .) and no file
             extension, and the path is at most three segments deep
    article  anything else

**The index** (tantivy 0.26, format v7). One document per URL:

    id        text, raw, stored      "gdelt:" + the first 16 hex of sha256(url)   (get(), exact match)
    h         u64, fast              the same 16 hex as an integer: the tie order of the time sorts (id order)
    url       bytes, stored          the article's URL as GAL lists it
    title     text, default, stored  GAL `title`, stripped
    (every text field goes through gal_fields: a lone UTF-16 surrogate escape, which JSON allows and UTF-8 can't
    hold, becomes U+FFFD)
    summary   text, default, stored  GAL `desc`, stripped ("" when GAL has none; served as null)
    domain    text, raw, stored      GAL `domain`, lower-cased (exact-match filter)
    outlet    bytes, stored          GAL `outletName` ("" when none; served as the domain)
    lang      text, raw, stored      GAL `lang` ("en")
    seen_ns   i64, indexed, fast, stored   the first-seen time, ns since the epoch (range cut, sort)

Rows without a title are not indexed (a headline service lists headlines; about one row in a thousand). `default` is
tantivy's word tokenizer without a stemmer (split on anything not a letter or digit, drop tokens of 40+ bytes,
lower-case); ANALYZER is the same chain, so a query's words become exactly the index's terms, and words match whole
with no stemming (the contract of sources.py: `op` finds "op-ed", not "option"; `bitcoins` does not find "bitcoin").
An index built with another tokenizer (a stemmed one such as `en_stem`) is refused when opened.

**Search** (sources.Source.search). The expression of query.py becomes tantivy queries built directly, never through
tantivy's query parser:
- a Term is its tokens: one token is a term query, several (`u.s.`, `at&t`) a phrase; a Phrase is the tokens of all
  its words in order; each matches in the title or the summary (two clauses, scores summed: BM25 per field,
  k1 = 1.2, b = 0.75, tantivy's defaults);
- And = every positive part must match and no Not part may; Or = any part;
- a word with no letter or digit is ignored; an expression left with nothing to find matches nothing, and one left
  with exclusions only matches everything else;
- filters score nothing: seen_ns in [lo_ns, hi_ns] (hi_ns is never after now, so nothing later is ever a candidate),
  domain in `domains`, lang in `langs`. Every document is English (LANGUAGES: only rows with lang "en" go into an
  index), so `langs` holding "en" adds no clause (a term-set clause over every document costs about 20 times the
  rest of a query) and `langs` without it matches nothing.

Orders, total and stable across pages:
- newest / oldest: (seen_ns, id) descending / ascending; `after` = the (seen_ns, id) of the previous page's last
  item, which may be another source's (ids compare as strings, "gdelt:" + fixed-width hex, so id order is h order).
  tantivy sorts by one fast field, so a page is found in two steps: the top k by seen_ns, then, for the instant of
  the k-th hit (one GAL file holds up to ~2,400 English rows), the rest of the page ordered by h. A page is first
  looked for in a window of a day next to its starting edge, widened fourfold until it fills or covers the range.
- relevance: score descending, then (seen_ns, id) descending (newer first); `offset` hits skipped. Hits are fetched
  past the page until the score at the page's end is passed, so a tie group straddling the page's end is ordered
  whole.

**Nothing later leaks into an answer.** Every candidate has seen_ns <= hi_ns. Scores too: BM25's idf counts the
documents holding a term, and tantivy counts the whole index, later documents included, so a score (and the order of
a query of several words) would tell how common a word becomes. Each term clause is boosted by idf(as of hi_ns) /
idf(whole index), clamped at 0 (_idf_factor), which makes its weight the one computed from the documents seen by then.
The counts as of a time t: documents per UTC day, cumulated, from a histogram aggregation checked against exact counts
(reload(); a mismatch raises), plus one exact count over t's own day; the same per term, its day table built on first
use from an aggregation over the term's postings (checked against its document frequency) and kept in an LRU. A
relevance query therefore costs one narrow count per distinct term and field, plus one aggregation over a term's
postings the first time the term is asked. The day tables come from aggregation keys that are floating point, exact
for whole-second times; reload() checks that no document lies in the 1 µs before a midnight, else it counts those
days exactly and terms fall back to direct counts.
The one statistic left whole-index is BM25's average field length (one constant per field, for title and summary): it
can change the order of relevance hits a little, never which hits are visible. On GAL it is close to stationary. A
URL listed again later keeps the row of its first sighting.
`next_seen_after`, `has_hash`, `min_ns` and `max_ns` answer about later documents and are for the environment's own
timers and for a program that adds rows, never for a reply.

Speed, measured once at 20 M documents: a time-sorted page 4-10 ms, a relevance page 11-26 ms for ordinary words
(144 ms for a word in nearly every title), opening the index (its day tables) 0.43 s. A narrow seen_ns range (4 days
or less) reads the inverted index, a wide one the fast field. The data is mounted read-only, where tantivy 0.26 can't
take its lock file; open_index() then opens it through a /tmp directory of symlinks.

Nothing here reads a clock: every time comes from the caller (sources.py).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import threading
import weakref
from array import array
from bisect import bisect_right
from collections import OrderedDict
from collections.abc import Callable, Iterable, MutableSet
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import tantivy

from sources import And, Expr, Hit, Not, Or, Phrase, Query, Term, iso

NAME = "gdelt"
LANGUAGES = ("en",)                     # every document's `lang`: only English rows go in
GAL_FIELDS = ("url", "title", "desc", "domain", "outletName", "lang")     # the row fields the index reads
SEEN_DELAY_S = 180                      # the file's minute + 3 min
UPLOAD_DELAY_S = 60                     # the file's upload (rounded up to the second) + 1 min: a poll a minute
TEXT_FIELDS = ("title", "summary")
TOKENIZER = "default"                   # tantivy's built-in: simple tokenizer, remove_long(40), lowercase; no stemmer
ID_PREFIX = "gdelt:"
_ID_RE = re.compile(r"gdelt:[0-9a-f]{16}")
_H_END = 1 << 64
NS = 10**9
DAY_NS = 86_400 * NS
_RELEVANCE_CAP = 50_000                 # the most hits read to order one relevance page's score ties
_NARROW_NS = 4 * DAY_NS                 # a seen_ns range this wide or less reads the inverted index
_I64_MAX = (1 << 63) - 1
_DAYS_PER_AGG = 10_000                  # days per histogram aggregation: under tantivy's 65,000 buckets
_F64_GUARD_NS = 1_000                   # the histogram's f64 keys put a time < 128 ns before midnight in the next day
_TERM_CACHE = 4_096                     # (field, token) day tables kept

ANALYZER = (tantivy.TextAnalyzerBuilder(tantivy.Tokenizer.simple())     # = TOKENIZER, for the query's words
            .filter(tantivy.Filter.remove_long(40))
            .filter(tantivy.Filter.lowercase())
            .build())

_Q, _O = tantivy.Query, tantivy.Occur


# ---- which rows go in, and when they are seen ---------------------------------------------------------------------

HUB_SEGMENTS = frozenset("""tag tags topic topics author authors writer writers columnist columnists reporter reporters
contributor contributors byline staff people person profile profiles category categories section sections all-about
subject subjects keyword keywords search artist artists""".split())
NON_ARTICLE = frozenset({"hub", "home"})     # url_shape classes left out of the index
_EXT = re.compile(r"\.(s?html?|php|aspx?|jsp|cms)$", re.I)
_DIGITS = re.compile(r"\d")
_IDRUN = re.compile(r"\d{5,}")
_YEAR = re.compile(r"(?:19|20)\d\d")
_MONTH = re.compile(r"0?[1-9]|1[0-2]")
_DATE = re.compile(r"(?:19|20)\d\d[-_]\d\d[-_]\d\d")


def _dated(segs: list[str]) -> bool:
    """A date before the last path segment: /YYYY/MM/ or a YYYY-MM-DD segment (`/category/nation/2026/06/01/slug`).
    A year alone doesn't count: author and topic ids look like years (`/author/1977/name/`)."""
    head = segs[:-1]
    return any(_DATE.fullmatch(s) or (_YEAR.fullmatch(s) and i + 1 < len(head) and _MONTH.fullmatch(head[i + 1]))
               for i, s in enumerate(head))


def url_shape(url: str) -> str:
    """home | hub | section | article: a rule on the URL alone (this module's docstring)."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "article"
    path = parts.path
    segs = [s for s in path.split("/") if s]
    if not segs:
        if not parts.query:
            return "home"
        return "article" if _DIGITS.search(parts.query) else "section"     # /?p=12345: a permalink
    last = segs[-1]
    words = [w for w in re.split(r"[-_.]+", _EXT.sub("", last)) if w]
    if (any(s.lower() in HUB_SEGMENTS for s in segs) and len(words) < 4 and not _IDRUN.search(path)
            and not _dated(segs)):
        return "hub"
    if not _DIGITS.search(path) and len(words) <= 2 and not _EXT.search(last) and len(segs) <= 3:
        return "section"
    return "article"


def file_minute_s(name: str) -> int:
    """The minute in a GAL file's name (YYYYMMDDHHMM00[.gal.json.gz]), as Unix seconds."""
    import datetime as _dt
    t = _dt.datetime.strptime(name[:12], "%Y%m%d%H%M").replace(tzinfo=_dt.timezone.utc)
    return int(t.timestamp())


def seen_ns_of_file(name: str, upload_us: int) -> int:
    """An archived GAL file's first-seen time: max(its minute + SEEN_DELAY_S, its upload time rounded up to the second
    + UPLOAD_DELAY_S). `upload_us` is the object's GCS generation (µs since the epoch); it is required."""
    if not isinstance(upload_us, int) or isinstance(upload_us, bool) or upload_us <= 0:
        raise ValueError(f"{name}: no upload time")
    return max(file_minute_s(name) + SEEN_DELAY_S, -(-upload_us // 1_000_000) + UPLOAD_DELAY_S) * NS


def clean_text(s: str) -> str:
    """`s` with every lone UTF-16 surrogate (a `\\ud83d` escape without its other half, which json.loads accepts and
    UTF-8 can't encode) replaced by U+FFFD; any other string unchanged."""
    try:
        s.encode("utf-8")
        return s
    except UnicodeEncodeError:
        return s.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def gal_fields(r: dict[str, Any]) -> dict[str, str]:
    """The GAL_FIELDS of one parsed GAL row as the index takes them: a string as given, "" for a missing value, str()
    of any other JSON value, each through clean_text, so a row never fails to hash or index."""
    out = {}
    for k in GAL_FIELDS:
        v = r.get(k)
        out[k] = clean_text(v if isinstance(v, str) else ("" if v is None else str(v)))
    return out


# ---- the index's layout and how rows go in --------------------------------------------------------------------------

def schema() -> tantivy.Schema:
    sb = tantivy.SchemaBuilder()
    sb.add_text_field("id", stored=True, tokenizer_name="raw", index_option="basic")
    sb.add_unsigned_field("h", stored=False, indexed=False, fast=True)
    sb.add_bytes_field("url", stored=True, indexed=False, fast=False)
    sb.add_text_field("title", stored=True, tokenizer_name=TOKENIZER, index_option="position")
    sb.add_text_field("summary", stored=True, tokenizer_name=TOKENIZER, index_option="position")
    sb.add_text_field("domain", stored=True, tokenizer_name="raw", index_option="basic")
    sb.add_bytes_field("outlet", stored=True, indexed=False, fast=False)
    sb.add_text_field("lang", stored=True, tokenizer_name="raw", index_option="basic")
    sb.add_integer_field("seen_ns", stored=True, indexed=True, fast=True)
    return sb.build()


def url_hash(url: str) -> int:
    """The first 16 hex of sha256(url), as an integer."""
    return int(hashlib.sha256(url.encode("utf-8")).hexdigest()[:16], 16)


def item_id(url: str) -> str:
    return "%s%016x" % (ID_PREFIX, url_hash(url))


def create_index(path: str | Path) -> tantivy.Index:
    """A new, empty index at `path` (an existing index there is opened instead)."""
    Path(path).mkdir(parents=True, exist_ok=True)
    return tantivy.Index(schema(), path=str(path), reuse=True)


def row_doc(row: dict[str, Any]) -> tantivy.Document | None:
    """The document of one row ({seen_ns, url, title, desc, domain, outletName, lang}: the GAL_FIELDS and the row's
    first-seen time), or None for a row without a URL or a title."""
    url = row.get("url") or ""
    title = (row.get("title") or "").strip()
    if not url or not title:
        return None
    h = url_hash(url)
    d = tantivy.Document()
    d.add_text("id", "%s%016x" % (ID_PREFIX, h))
    d.add_unsigned("h", h)
    d.add_bytes("url", url.encode("utf-8"))
    d.add_text("title", title)
    d.add_text("summary", (row.get("desc") or "").strip())
    d.add_text("domain", (row.get("domain") or "").strip().lower())
    d.add_bytes("outlet", (row.get("outletName") or "").strip().encode("utf-8"))
    d.add_text("lang", (row.get("lang") or "").strip().lower())
    d.add_integer("seen_ns", int(row["seen_ns"]))
    return d


def add_rows(writer: tantivy.IndexWriter | None, rows: Iterable[dict[str, Any]], seen: MutableSet[int],
             on_add: Callable[[dict[str, Any]], None] | None = None,
             on_drop: Callable[[dict[str, Any], str], None] | None = None) -> dict[str, int]:
    """Adds rows, oldest first, to an open writer: a row without a URL or title is left out ("untitled"); a URL whose
    hash is in `seen` is a repeat ("duplicate": first sighting wins); a URL of a NON_ARTICLE shape is left out
    ("non_article"; its hash joins `seen`, so its repeats count as duplicates); every other row is added and its
    hash joins `seen`. `on_add` sees each row added, `on_drop` each row left out with its reason (untitled,
    duplicate, or the url_shape). The caller commits. `seen` is a set, or a set-like that also asks an index it adds
    to (GdeltIndex.has_hash). With writer None the rows are only chosen, not written (on_add collects the chosen
    rows for a caller that writes them itself). Returns {added, duplicate, untitled, non_article}."""
    n = {"added": 0, "duplicate": 0, "untitled": 0, "non_article": 0}
    for row in rows:
        url = row.get("url") or ""
        if not url or not (row.get("title") or "").strip():
            n["untitled"] += 1
            if on_drop is not None:
                on_drop(row, "untitled")
            continue
        h = url_hash(url)
        if h in seen:
            n["duplicate"] += 1
            if on_drop is not None:
                on_drop(row, "duplicate")
            continue
        seen.add(h)
        shape = url_shape(url)
        if shape in NON_ARTICLE:
            n["non_article"] += 1
            if on_drop is not None:
                on_drop(row, shape)
            continue
        if writer is not None:
            writer.add_document(row_doc(row))
        n["added"] += 1
        if on_add is not None:
            on_add(row)
    return n


# ---- BM25's idf; the cursor's tie order -----------------------------------------------------------------------------

def _idf(doc_freq: int, doc_count: int) -> float:
    """BM25's idf as tantivy computes it (tantivy/src/query/bm25.rs)."""
    return math.log(1.0 + (doc_count - doc_freq + 0.5) / (doc_freq + 0.5))


def _first_h(after_id: str, strict: bool) -> int:
    """The smallest h whose id ("gdelt:%016x") is > after_id (strict) or >= after_id; 2**64 when there is none.
    Fixed-width hex makes id order h order, so a bisection on h answers it for any string, another source's ids
    included."""
    lo, hi = 0, _H_END
    while lo < hi:
        mid = (lo + hi) // 2
        s = "%s%016x" % (ID_PREFIX, mid)
        if (s > after_id) if strict else (s >= after_id):
            hi = mid
        else:
            lo = mid + 1
    return lo


# ---- the source ----------------------------------------------------------------------------------------------------

def open_index(index_dir: str | Path) -> tuple[tantivy.Index, str | None]:
    """The index at index_dir, and the scratch directory it was opened through (None when opened in place).
    tantivy 0.26 opens `.tantivy-meta.lock` for writing even to read, which a read-only mount (the data at
    /data/...) refuses with EROFS; there the index is opened through a fresh /tmp directory of symlinks to its files,
    which holds the lock files instead. The index files themselves are only read."""
    index_dir = os.path.abspath(index_dir)
    if os.access(index_dir, os.W_OK) and all(os.access(os.path.join(index_dir, n), os.W_OK)
                                             for n in os.listdir(index_dir) if n.endswith(".lock")):
        try:
            return tantivy.Index.open(index_dir), None
        except ValueError:
            pass                                    # a lock it still can't take: as read-only
    shadow = tempfile.mkdtemp(prefix="gdelt-index-")
    for n in os.listdir(index_dir):
        if not n.endswith(".lock"):
            os.symlink(os.path.join(index_dir, n), os.path.join(shadow, n))
    return tantivy.Index.open(shadow), shadow


def check_tokenizer(index_dir: str | Path) -> None:
    """Raises ValueError when the index's text fields were not built with TOKENIZER: ANALYZER would then turn a query's
    words into terms the index doesn't hold (a stemmed tokenizer such as `en_stem`), and searches would quietly miss."""
    import json
    try:
        fields = {f["name"]: f for f in json.loads((Path(index_dir) / "meta.json").read_text())["schema"]}
        got = {f: ((fields[f].get("options") or {}).get("indexing") or {}).get("tokenizer") for f in TEXT_FIELDS}
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise ValueError(f"{index_dir}: not a gdelt index ({type(e).__name__}: {e})") from e
    bad = {f: t for f, t in got.items() if t != TOKENIZER}
    if bad:
        raise ValueError(f"{index_dir}: built with tokenizer {bad}, this reader needs {TOKENIZER!r} (no stemming): "
                         f"use the index artifact that this environment's env.yaml names")


def _cumulate(counts: Iterable[int]) -> array:
    out, total = array("q"), 0
    for c in counts:
        total += c
        out.append(total)
    return out


class GdeltIndex:
    """sources.Source over one built index. Read-only; reload() picks up an index's new commits and must not run
    while a call is under way (a call uses one searcher throughout). Calls may run in several threads at once.
    `min_ns` and `max_ns` are the data's edges, for the search's own windows: never served (max_ns would tell what is
    to come)."""

    name = NAME

    def __init__(self, index_dir: str | Path):
        self.index_dir = str(index_dir)
        check_tokenizer(self.index_dir)
        self.index, self.opened_via = open_index(self.index_dir)
        if self.opened_via:
            weakref.finalize(self, shutil.rmtree, self.opened_via, True)
        self.schema = self.index.schema
        self._lock = threading.Lock()
        self.reload()

    def reload(self) -> None:
        self.index.reload()
        self.searcher = self.index.searcher()
        self.num_docs = self.searcher.num_docs
        self.min_ns = self._edge(tantivy.Order.Asc)
        self.max_ns = self._edge(tantivy.Order.Desc)
        with self._lock:
            self._terms: OrderedDict[tuple[str, str], array | None] = OrderedDict()
            self._upto_cache: dict[int, int] = {}
        self._day0, self._cum, self._days_exact = self._day_table()

    def _edge(self, order) -> int | None:
        if not self.num_docs:
            return None
        hits = self.searcher.search(_Q.all_query(), 1, count=False, order_by_field="seen_ns", order=order).hits
        return hits[0][0] if hits else None

    # -- the statistics of the documents seen by a time (relevance; this module's docstring) --

    def _count(self, q) -> int:
        return self.searcher.search(q, 1, count=True).count

    def _day_hist(self, q, counts: list[int]) -> int:
        """Adds the per-day histogram of q's matches to `counts` (index 0 = the day starting at self._day0); returns
        the documents counted."""
        agg = self.searcher.aggregate(q, {"d": {"histogram": {"field": "seen_ns", "interval": DAY_NS}}})
        got = 0
        for b in agg["d"]["buckets"]:
            n = int(b["doc_count"])
            if n:
                counts[(int(b["key"]) - self._day0) // DAY_NS] += n
                got += n
        return got

    def _day_table(self) -> tuple[int, array, bool]:
        """(the first UTC day's start, documents seen by the end of each day cumulated, whether the aggregation's day
        assignment is exact). Each aggregation covers at most _DAYS_PER_AGG days and its total must equal an exact
        count over its range: anything else raises (an incomplete table would skew every relevance weight)."""
        if not self.num_docs:
            return 0, array("q"), True
        self._day0 = day0 = self.min_ns // DAY_NS * DAY_NS
        ndays = (self.max_ns - day0) // DAY_NS + 1
        counts = [0] * ndays
        for c in range(0, ndays, _DAYS_PER_AGG):
            lo, hi = day0 + c * DAY_NS, min(day0 + (c + _DAYS_PER_AGG) * DAY_NS - 1, self.max_ns)
            got, want = self._day_hist(self._seen(lo, hi), counts), self._count(self._seen(lo, hi))
            if got != want:
                raise RuntimeError(f"{self.index_dir}: day histogram of {lo}..{hi} holds {got} documents, not {want}")
        exact = True
        for i in range(1, ndays):           # f64 keys: a document < 128 ns before midnight lands in the next day
            b = day0 + i * DAY_NS
            if self._count(self._seen(b - _F64_GUARD_NS, b - 1)):
                exact = False
                counts[i - 1] = self._count(self._seen(b - DAY_NS, b - 1))
                counts[i] = self._count(self._seen(b, b + DAY_NS - 1))
        cum = _cumulate(counts)
        if cum[-1] != self.num_docs:
            raise RuntimeError(f"{self.index_dir}: day table holds {cum[-1]} documents, not {self.num_docs}")
        return day0, cum, exact

    def _upto(self, cum: array, extra, t_ns: int) -> int:
        """Matches of `extra` (None: every document) with seen_ns <= t_ns, from a cumulated day table plus one exact
        count over t_ns's own day; t_ns is within [min_ns, max_ns)."""
        i = (t_ns - self._day0) // DAY_NS
        day = self._seen(self._day0 + i * DAY_NS, t_ns)
        q = day if extra is None else _Q.boolean_query([(_O.Must, extra), (_O.Must, day)])
        return (cum[i - 1] if i else 0) + self._count(q)

    def _count_upto(self, t_ns: int) -> int:
        """Documents with seen_ns <= t_ns."""
        if self.min_ns is None or t_ns < self.min_ns:
            return 0
        if t_ns >= self.max_ns:
            return self.num_docs
        with self._lock:
            n = self._upto_cache.get(t_ns)
        if n is None:
            n = self._upto(self._cum, None, t_ns)
            with self._lock:
                if len(self._upto_cache) >= 64:
                    self._upto_cache.clear()
                self._upto_cache[t_ns] = n
        return n

    def _term_days(self, field: str, token: str) -> array | None:
        """The term's documents per day, cumulated (as _cum), or None when only direct counts are exact."""
        key = (field, token)
        with self._lock:
            if key in self._terms:
                self._terms.move_to_end(key)
                return self._terms[key]
        cum = None
        if self._days_exact:
            counts = [0] * len(self._cum)
            got = self._day_hist(_Q.term_query(self.schema, field, token), counts)
            if got == self.searcher.doc_freq(field, token):         # no deletes: every posting is a document
                cum = _cumulate(counts)
        with self._lock:
            self._terms[key] = cum
            while len(self._terms) > _TERM_CACHE:
                self._terms.popitem(last=False)
        return cum

    def _term_upto(self, field: str, token: str, t_ns: int) -> int:
        """Documents holding `token` in `field` with seen_ns <= t_ns (min_ns <= t_ns < max_ns)."""
        tq = _Q.term_query(self.schema, field, token)
        cum = self._term_days(field, token)
        if cum is not None:
            return self._upto(cum, tq, t_ns)
        return self._count(_Q.boolean_query([(_O.Must, tq), (_O.Must, self._seen(self.min_ns, t_ns))]))

    def _idf_factor(self, field: str, tokens: list[str], at_ns: int) -> float:
        """tantivy scores a term (a phrase: the sum over its terms) with BM25's idf over the whole index, which
        counts documents first seen after `at_ns`. This is the factor that turns that idf into the idf of the
        documents seen by then, so a score, and the order of a query of several words, depends on nothing later.
        Never negative. (BM25's average field length stays the index's: one constant per field.)"""
        if self.max_ns is None or at_ns >= self.max_ns:
            return 1.0
        n_now = self._count_upto(at_ns)
        if not n_now:
            return 1.0                      # nothing is visible, so nothing is scored
        full = now = 0.0
        for t in tokens:
            full += _idf(self.searcher.doc_freq(field, t), self.num_docs)
            now += max(0.0, _idf(self._term_upto(field, t, at_ns), n_now))
        return max(0.0, now / full) if full > 0 else 1.0

    # -- query pieces --

    def _range(self, field: str, ftype, lo: int | None, hi: int | None, inverted: bool = False):
        return _Q.range_query(self.schema, field, ftype, lo, hi, True, True, inverted)

    def _seen(self, lo: int, hi: int | None):
        """seen_ns in [lo, hi]. A narrow range reads the inverted index (a few hundred distinct times at most: 6-10x
        faster at 21 M documents), a wide one the fast field (one pass over the column beats a union of thousands of
        posting lists)."""
        narrow = hi is not None and hi - lo <= _NARROW_NS
        return self._range("seen_ns", tantivy.FieldType.Integer, lo, hi, inverted=narrow)

    def _text(self, words: Iterable[str], idf_at: int | None):
        tokens = [t for w in words for t in ANALYZER.analyze(w)]
        if not tokens:
            return None
        parts = []
        for f in TEXT_FIELDS:
            q = (_Q.term_query(self.schema, f, tokens[0]) if len(tokens) == 1 else
                 _Q.phrase_query(self.schema, f, tokens))
            if idf_at is not None:
                k = self._idf_factor(f, tokens, idf_at)
                if k != 1.0:
                    q = _Q.boost_query(q, k)
            parts.append(q)
        return _Q.boolean_query([(_O.Should, p) for p in parts])

    def _expr(self, e: Expr, idf_at: int | None = None):
        """(positive query | None, [negative queries]): positive None with no negatives matches nothing; positive None
        with negatives means "everything but". With idf_at, scores use the statistics of documents seen by then."""
        if isinstance(e, Term):
            return self._text([e.text], idf_at), []
        if isinstance(e, Phrase):
            return self._text(e.words, idf_at), []
        if isinstance(e, Or):
            subs = [q for q in (self._expr(p, idf_at)[0] for p in e.parts) if q is not None]
            if not subs:
                return None, []
            return (subs[0] if len(subs) == 1 else _Q.boolean_query([(_O.Should, q) for q in subs])), []
        if isinstance(e, Not):
            neg = self._expr(e.part)[0]
            return None, ([neg] if neg is not None else [])
        if isinstance(e, And):
            pos, neg = [], []
            for p in e.parts:
                q, n = self._expr(p, idf_at)
                if q is not None:
                    pos.append(q)
                neg.extend(n)
            if not pos:
                return None, neg
            return (pos[0] if len(pos) == 1 and not neg else
                    _Q.boolean_query([(_O.Must, q) for q in pos] + [(_O.MustNot, q) for q in neg])), []
        raise TypeError(f"not a query expression: {e!r}")

    def _base(self, query: Query) -> tuple[list, bool] | None:
        """The clauses every candidate must satisfy apart from time (the expression and the filters), and whether any
        of them scores. None when the query can match nothing."""
        clauses, scored = [], False
        if query.expr is not None:
            pos, neg = self._expr(query.expr, query.hi_ns if query.sort == "relevance" else None)
            if pos is None and not neg:
                if not self._has_exclusion(query.expr):
                    return None
            if pos is not None:
                clauses.append((_O.Must, pos))
                scored = True
            clauses.extend((_O.MustNot, q) for q in neg)
        flt = []
        langs = query.langs
        if langs is not None:
            held = set(LANGUAGES) & set(langs)
            if not held:
                return None                         # none of the languages asked for is in the index
            # every document's language asked for: no clause (one over the whole index costs ~20x the query)
            langs = None if held == set(LANGUAGES) else frozenset(held)
        for field, values in (("domain", query.domains), ("lang", langs)):
            if values is None:
                continue
            if not values:
                return None
            flt.append(_Q.term_set_query(self.schema, field, sorted(values)))
        clauses.extend((_O.Must, _Q.const_score_query(q, 0.0)) for q in flt)
        return clauses, scored

    @staticmethod
    def _has_exclusion(e: Expr) -> bool:
        return isinstance(e, Not) or (isinstance(e, And) and any(isinstance(p, Not) for p in e.parts))

    def _with_time(self, base: list, time_q):
        return _Q.boolean_query(base + [(_O.Must, _Q.const_score_query(time_q, 0.0))])

    # -- Source --

    def search(self, query: Query) -> list[Hit]:
        k = query.limit + 1
        lo = query.lo_ns if query.lo_ns is not None else (self.min_ns if self.min_ns is not None else 0)
        hi = min(query.hi_ns, _I64_MAX)
        if k <= 0 or self.num_docs == 0 or hi < lo:
            return []
        built = self._base(query)
        if built is None:
            return []
        base, scored = built
        if query.sort == "relevance":
            if not scored:      # exclusions only: every score is 0, so the order is newer first
                hits = self._time(base, lo, hi, None, True, query.offset + k)[query.offset:]
                return [Hit(item=h.item, seen_ns=h.seen_ns, score=0.0) for h in hits]
            return self._relevance(base, lo, hi, query.offset, k)
        return self._time(base, lo, hi, query.after, query.sort == "newest", k)

    def _time(self, base: list, lo: int, hi: int, after: tuple[int, str] | None, desc: bool, k: int) -> list[Hit]:
        order = tantivy.Order.Desc if desc else tantivy.Order.Asc
        tie = None                                  # (instant, h range) at the cursor's own instant
        if after is not None:
            a_ns, a_id = int(after[0]), str(after[1])
            if desc:
                if a_ns < lo:
                    return []
                if a_ns <= hi:
                    hi, x = a_ns, _first_h(a_id, strict=False)
                    tie = (a_ns, None if x == 0 else (0, x - 1))
            else:
                if a_ns > hi:
                    return []
                if a_ns >= lo:
                    lo, x = a_ns, _first_h(a_id, strict=True)
                    tie = (a_ns, None if x >= _H_END else (x, _H_END - 1))
        # data edges: nothing exists outside [min_ns, max_ns], so windows start at the data
        edge_lo, edge_hi = max(lo, self.min_ns), min(hi, self.max_ns)
        if edge_lo > edge_hi:
            return []
        width = DAY_NS
        while True:
            if desc:
                w_lo, w_hi = max(edge_lo, edge_hi - width), hi
            else:
                w_lo, w_hi = lo, min(edge_hi, edge_lo + width)
            q = self._with_time(base, self._time_clause(w_lo, w_hi, tie))
            rows, full = self._ordered(q, k, order, desc)
            covers = (w_lo <= edge_lo) if desc else (w_hi >= edge_hi)
            if full or covers:
                return [Hit(item=self._item(a), seen_ns=ns) for ns, _h, a in rows]
            width *= 4

    def _time_clause(self, lo: int, hi: int, tie):
        """seen_ns in [lo, hi], where at the cursor's instant only the h range of `tie` counts."""
        if tie is None or not (lo <= tie[0] <= hi):
            return self._seen(lo, hi)
        t, hr = tie
        parts = []
        if lo <= t - 1:
            parts.append(self._seen(lo, t - 1))
        if t + 1 <= hi:
            parts.append(self._seen(t + 1, hi))
        if hr is not None:
            parts.append(_Q.boolean_query([(_O.Must, self._seen(t, t)),
                                           (_O.Must, self._range("h", tantivy.FieldType.Unsigned, hr[0], hr[1]))]))
        if not parts:
            return _Q.empty_query()
        return parts[0] if len(parts) == 1 else _Q.boolean_query([(_O.Should, p) for p in parts])

    def _ordered(self, q, k: int, order, desc: bool) -> tuple[list[tuple[int, int, Any]], bool]:
        """The first k matches of q in (seen_ns, h) order, and whether k were found. Step 1: the top k by seen_ns,
        complete for every instant before the k-th hit's. Step 2: that instant's matches by h."""
        s = self.searcher
        hits = s.search(q, k, count=False, order_by_field="seen_ns", order=order).hits
        if not hits:
            return [], False
        hs = s.fast_field_values("h", [a for _, a in hits])
        rows = [(ns, h, a) for (ns, a), h in zip(hits, hs)]
        if len(hits) < k:
            rows.sort(key=lambda r: (r[0], r[1]), reverse=desc)
            return rows, False
        b = hits[-1][0]
        before = sorted((r for r in rows if r[0] != b), key=lambda r: (r[0], r[1]), reverse=desc)
        need = k - len(before)
        tq = _Q.boolean_query([(_O.Must, q), (_O.Must, self._seen(b, b))])
        tie = s.search(tq, need, count=False, order_by_field="h", order=order).hits
        return before + [(b, h, a) for h, a in tie], True

    def _relevance(self, base: list, lo: int, hi: int, offset: int, k: int) -> list[Hit]:
        s = self.searcher
        q = self._with_time(base, self._seen(lo, hi))
        n = offset + k
        fetch = n + 32
        while True:
            hits = s.search(q, fetch, count=False).hits
            if len(hits) < fetch or hits[-1][0] < hits[n - 1][0] or fetch >= _RELEVANCE_CAP:
                break
            fetch = min(fetch * 4, _RELEVANCE_CAP)
        if len(hits) <= offset:
            return []
        addrs = [a for _, a in hits]
        seen = s.fast_field_values("seen_ns", addrs)
        hs = s.fast_field_values("h", addrs)
        rows = sorted(zip((sc for sc, _ in hits), seen, hs, addrs), key=lambda r: (-r[0], -r[1], -r[2]))
        return [Hit(item=self._item(a), seen_ns=ns, score=float(sc)) for sc, ns, _h, a in rows[offset:offset + k]]

    def _item(self, addr) -> dict[str, Any]:
        d = self.searcher.doc(addr)
        domain = d.get_first("domain") or None
        outlet = (d.get_first("outlet") or b"").decode("utf-8")
        return {
            "id": d.get_first("id"),
            "source": NAME,
            "seen_at": iso(d.get_first("seen_ns")),
            "title": d.get_first("title"),
            "summary": d.get_first("summary") or None,
            "text": None,
            "url": (d.get_first("url") or b"").decode("utf-8"),
            "links": [],
            "domain": domain,
            "outlet": outlet or domain or "",
            "lang": d.get_first("lang") or None,
        }

    def _by_id(self, item_id: str):
        hits = self.searcher.search(_Q.term_query(self.schema, "id", item_id), 1, count=False).hits
        return hits[0][1] if hits else None

    def get(self, item_id: str, now_ns: int) -> dict[str, Any] | None:
        if not isinstance(item_id, str) or not _ID_RE.fullmatch(item_id):
            return None
        a = self._by_id(item_id)
        if a is None or self.searcher.fast_field_values("seen_ns", [a])[0] > now_ns:
            return None
        return self._item(a)

    def has_hash(self, h: int) -> bool:
        """Whether a URL with this hash is in the index, whenever it was seen: a duplicate check for a program that
        adds rows, never an answer to a request (it ignores the time cut)."""
        return self._by_id("%s%016x" % (ID_PREFIX, h)) is not None

    def next_seen_after(self, t_ns: int) -> int | None:
        if self.max_ns is None or t_ns >= self.max_ns:
            return None
        lo, width = max(t_ns + 1, self.min_ns), 3600 * NS      # an hour, then widened: GAL fills every 15 min
        while True:
            hi = min(lo + width, self.max_ns)
            hits = self.searcher.search(self._seen(lo, hi), 1, count=False, order_by_field="seen_ns",
                                        order=tantivy.Order.Asc).hits
            if hits:
                return hits[0][0]
            if hi >= self.max_ns:
                return None
            width *= 16

    def between(self, t0_ns: int, t1_ns: int) -> list[dict[str, Any]]:
        if t1_ns <= t0_ns or self.num_docs == 0:
            return []
        q = self._seen(t0_ns + 1, min(t1_ns, _I64_MAX))
        n = self._count(q)
        if not n:
            return []
        rows, _ = self._ordered(q, n + 1, tantivy.Order.Asc, False)     # one more than exist: all, sorted
        return [self._item(a) for _ns, _h, a in rows]

    def describe(self) -> dict[str, Any]:
        return {
            "id": NAME,
            "name": "Global news headlines (GDELT)",
            "description": ("Headlines, short descriptions and links of articles from news sites worldwide, in "
                            "English, from the GDELT Project's article list (https://www.gdeltproject.org/). "
                            "Each item names its outlet and domain; the article's full text, where it can be "
                            "retrieved, is at GET /v1/news/{id}/article."),
            "languages": list(LANGUAGES),
            "updates": "in bursts about every 15 minutes, usually two batches a minute apart",
        }


# ---- the data folder: the base and its extensions (this module's docstring) ---------------------------------------

EXT = "ext"                                             # the folder of extensions: ext/<YYYY-MM-DD>/index/
_RE_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_RE_SEGMENT_FILE = re.compile(r"([0-9a-f]{32})\.")     # <segment id without dashes>.<component>[.<opstamp>.del]


def extension_dirs(folder: str | Path) -> list[Path]:
    """The data folder's extension folders ext/<YYYY-MM-DD>/, oldest first ([] when there is no ext/). Raises
    ValueError on anything else under ext/ (a hidden entry aside) and on a dated folder without index/meta.json."""
    root = Path(folder) / EXT
    if not root.is_dir():
        return []
    out = []
    for d in sorted(root.iterdir()):
        if d.name.startswith("."):
            continue
        if not (d.is_dir() and _RE_DAY.fullmatch(d.name)):
            raise ValueError(f"{d}: not an extension folder ext/<YYYY-MM-DD>/")
        if not (d / "index" / "meta.json").is_file():
            raise ValueError(f"{d}: an extension folder without index/meta.json")
        out.append(d)
    return out


def _read_meta(index_dir: str | Path) -> dict[str, Any]:
    return json.loads((Path(index_dir) / "meta.json").read_text())


def union_folder(index_dirs: list[str | Path]) -> str:
    """A fresh /tmp folder that tantivy opens as one index holding every segment of `index_dirs`, in that order: a
    symlink to each segment file of each part, and a meta.json that is the first part's with the others' segments
    appended (opstamp: the largest). Every part must have the first's schema and index settings, and no segment may
    be in two parts (ValueError). Nothing of a part is written; lock files stay in the folder made here."""
    dirs = [Path(os.path.abspath(d)) for d in index_dirs]
    metas = [_read_meta(d) for d in dirs]
    for d, m in zip(dirs[1:], metas[1:]):
        if m.get("schema") != metas[0].get("schema") or m.get("index_settings") != metas[0].get("index_settings"):
            raise ValueError(f"{d}: its schema or index settings are not {dirs[0]}'s: the parts cannot be one index")
    shadow = tempfile.mkdtemp(prefix="gdelt-union-")
    try:
        held: set[str] = set()
        for d, m in zip(dirs, metas):
            ids = {s["segment_id"].replace("-", "") for s in m["segments"]}
            if ids & held or len(ids) != len(m["segments"]):
                raise ValueError(f"{d}: a segment that another part holds too")
            held |= ids
            for n in os.listdir(d):
                x = _RE_SEGMENT_FILE.match(n)
                if x and x.group(1) in ids:
                    os.symlink(d / n, os.path.join(shadow, n))
        meta = dict(metas[0])
        meta["segments"] = [s for m in metas for s in m["segments"]]
        meta["opstamp"] = max(int(m.get("opstamp") or 0) for m in metas)
        with open(os.path.join(shadow, "meta.json"), "w") as f:
            json.dump(meta, f, indent=2)
    except BaseException:
        shutil.rmtree(shadow, ignore_errors=True)
        raise
    return shadow


def first_seen_ns(index_dir: str | Path) -> int | None:
    """The smallest seen_ns in an index (None when it holds no document), read through a union folder of it alone,
    so nothing of the index is opened for writing."""
    shadow = union_folder([index_dir])
    try:
        s = tantivy.Index.open(shadow).searcher()
        if not s.num_docs:
            return None
        return s.search(_Q.all_query(), 1, count=False, order_by_field="seen_ns", order=tantivy.Order.Asc).hits[0][0]
    finally:
        shutil.rmtree(shadow, ignore_errors=True)


def open_source(folder: str | Path) -> "GdeltIndex | GdeltSeries":
    """The `gdelt` source of a data folder: GdeltIndex(folder) when it has no extension, else GdeltSeries(folder)."""
    return GdeltSeries(folder) if extension_dirs(folder) else GdeltIndex(folder)


class GdeltSeries:
    """sources.Source over a data folder with extensions (this module's docstring): each call answered by the union
    of the parts that existed at its time bound. Calls may run in several threads at once; a union opens on first
    use."""

    name = NAME

    def __init__(self, folder: str | Path):
        self.index_dir = str(folder)
        exts = extension_dirs(folder)
        if not exts:
            raise ValueError(f"{folder}: no extension (open it with GdeltIndex)")
        self.parts = [Path(folder)] + [d / "index" for d in exts]
        for p in self.parts:
            check_tokenizer(p)
        # (m_k, parts in the union from m_k on); an extension without a document adds nothing and is skipped. An
        # extension holds the documents seen in [F_k, end_k), so the m_k rise with k; the running maximum only keeps
        # the switch times in order should a folder break that
        self._steps: list[tuple[int, int]] = []
        for i, p in enumerate(self.parts[1:], start=2):
            m = first_seen_ns(p)
            if m is None:
                continue
            self._steps.append((max(m, self._steps[-1][0]) if self._steps else m, i))
        self._starts = [m for m, _ in self._steps]
        self._lock = threading.Lock()
        self._unions: dict[int, GdeltIndex] = {}
        self.newest = self._union(self._steps[-1][1] if self._steps else 1)

    def _union(self, n: int) -> GdeltIndex:
        """The index of the first n parts, opened once."""
        with self._lock:
            u = self._unions.get(n)
            if u is None:
                shadow = union_folder(self.parts[:n])
                try:
                    u = GdeltIndex(shadow)
                except BaseException:
                    shutil.rmtree(shadow, ignore_errors=True)
                    raise
                weakref.finalize(u, shutil.rmtree, shadow, True)
                self._unions[n] = u
        return u

    def parts_at(self, t_ns: int) -> int:
        """How many parts the index held at t_ns: the base and every extension whose first document is seen by then."""
        i = bisect_right(self._starts, t_ns)
        return self._steps[i - 1][1] if i else 1

    def at(self, t_ns: int) -> GdeltIndex:
        return self._union(self.parts_at(t_ns))

    @property
    def num_docs(self) -> int:
        return self.newest.num_docs

    @property
    def min_ns(self) -> int | None:
        return self.newest.min_ns

    @property
    def max_ns(self) -> int | None:
        return self.newest.max_ns

    def search(self, query: Query) -> list[Hit]:
        return self.at(query.hi_ns).search(query)

    def get(self, item_id: str, now_ns: int) -> dict[str, Any] | None:
        return self.at(now_ns).get(item_id, now_ns)

    def between(self, t0_ns: int, t1_ns: int) -> list[dict[str, Any]]:
        return self.at(t1_ns).between(t0_ns, t1_ns)

    def next_seen_after(self, t_ns: int) -> int | None:
        return self.newest.next_seen_after(t_ns)

    def has_hash(self, h: int) -> bool:
        return self.newest.has_hash(h)

    def describe(self) -> dict[str, Any]:
        return self.newest.describe()
