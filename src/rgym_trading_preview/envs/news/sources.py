"""The news service's shared types: the item, the parsed query, and the two interfaces that every part of
proxy-news.internal is written against.

    news_env.py   the environment: the REST routes, the stream, rate limits; merges the sources
    query.py      parses `q` into the expression below
    channels.py   `bwenews`: the posts of a Telegram channel, visible from Telegram's post time
    gdelt.py      `gdelt`: GDELT's Article List rows in a tantivy index, visible from the later of the file's minute +
                  3 minutes and its upload time + 1 minute
    article.py    full text of a `gdelt` item: an Internet Archive capture taken at or before now; kept in a cache

Times are integers: nanoseconds since the Unix epoch, UTC, on the run's clock (the request's X-RGYM-Now). An item is
visible at and after its `seen_at`: a search at now N sees exactly the items with seen_ns <= N. Nothing here reads a
clock.

This file fixes the contract between those modules; change it only together with all of them.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, Union, runtime_checkable

SOURCES = ("gdelt", "bwenews")
SORTS = ("newest", "oldest", "relevance")


# ---- the item -------------------------------------------------------------------------------------------------------
#
# The JSON object the API returns, as a plain dict with exactly these keys, in this order:
#   id        str   "<source>:<key>": "bwenews:16543", "gdelt:<16 hex of sha256(url)>"
#   source    str   one of SOURCES
#   seen_at   str   ISO 8601 UTC with seconds and a Z, e.g. "2026-09-16T18:00:07Z": the first-seen time
#   title     str
#   summary   str | None   gdelt: the page's description; channels: None
#   text      str | None   channels: the post as posted (plain text, line breaks kept); gdelt: None
#   url       str          gdelt: the article; channels: the post's t.me link
#   links     list[str]    channels: the links inside the post; gdelt: []
#   domain    str | None   gdelt: the outlet's domain; channels: None
#   outlet    str          gdelt: the outlet's name (its domain when GDELT gives none); channels: "BWEnews"
#   lang      str | None   gdelt: the language code ("en"); channels: None (GET /v1/sources names their languages)
ITEM_KEYS = ("id", "source", "seen_at", "title", "summary", "text", "url", "links", "domain", "outlet", "lang")


def iso(ns: int) -> str:
    """ISO 8601 UTC to the second, `Z` suffix (seconds are floored)."""
    import datetime as _dt
    return _dt.datetime.fromtimestamp(ns // 1_000_000_000, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- the query expression (query.py builds it from `q`) -----------------------------------------------------------
#
# Grammar of `q` (at most 200 characters): terms separated by white space must all match; `"a phrase"` matches the
# words in that order; `a OR b` matches either (OR binds tighter than the implied AND: `x a OR b` = x AND (a OR b));
# `-word` and `-"a phrase"` exclude. No parentheses, no field prefixes. Matching is case-insensitive.
# What "matches" means, the same for every source:
# - Latin, Cyrillic, Hangul and other spaced scripts match as whole words: `op` matches "OP" and "op-ed" but not
#   "option"; `eth` matches "ETH" but not "Ethereum". gdelt gets this from its index's tokenizer over title and
#   summary; channels from word boundaries ([^\W_] on both sides of each run of such letters or digits).
# - Chinese and Japanese runs (no spaces) match as substrings: `获批` matches inside "现货ETF获批上市". Han and
#   kana are not word characters for the whole-word test, so `etf` matches "ETF" inside that Chinese sentence.
# - A term that mixes both is split at the script change and matches as a phrase of its parts.
# - A term or phrase matches as its token sequence with any run of non-letters between tokens ("rate cut" matches
#   'rate-cut', btc-usd matches 'BTC/USD'); a word with no letter or digit is ignored; title and text (gdelt: title and
#   summary) are matched apart.
# - No stemming anywhere: `bitcoins` does not match "bitcoin". gdelt's index uses a lower-casing word tokenizer
#   without a stemmer, so a query means the same on every source.

@dataclass(frozen=True)
class Term:
    text: str                       # one token as typed (no spaces), lower-cased by the parser


@dataclass(frozen=True)
class Phrase:
    words: tuple[str, ...]          # lower-cased; matches these words in order (channels: the joined string)


@dataclass(frozen=True)
class Or:
    parts: tuple["Expr", ...]       # two or more Term/Phrase


@dataclass(frozen=True)
class Not:
    part: "Expr"                    # a Term or a Phrase


@dataclass(frozen=True)
class And:
    parts: tuple["Expr", ...]       # Term | Phrase | Or | Not; at least one part that is not a Not


Expr = Union[Term, Phrase, Or, Not, And]


# ---- one search ---------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Query:
    """A search, already validated by news_env.py. Every source applies every field it can and ignores the others:
    `domains` selects gdelt items only (a channel item has none), so a request with `domain=` gets no channel items.
    `langs` selects a gdelt item by its own `lang`, and a channel item when any of its source's languages (as GET
    /v1/sources lists them) is in `langs`."""
    expr: Expr | None               # None: no `q`
    sources: frozenset[str]         # the sources asked for (news_env calls only these)
    domains: frozenset[str] | None  # lower-case domains, exact match; None: any
    langs: frozenset[str] | None    # lower-case codes; None: any
    lo_ns: int | None               # `from`: seen_ns >= lo_ns
    hi_ns: int                      # min(`to`, now): seen_ns <= hi_ns. Always set; never after now
    sort: str                       # one of SORTS; "relevance" only with expr
    limit: int                      # the page size the caller wants; a source returns at most limit + 1 hits
    after: tuple[int, str] | None = None    # time sorts: the (seen_ns, id) of the last item of the previous page;
                                            # the page starts strictly after it in the sort order
    offset: int = 0                 # relevance: hits to skip (the cursor carries it)


@dataclass(frozen=True)
class Hit:
    item: dict[str, Any]            # the item (ITEM_KEYS)
    seen_ns: int
    score: float | None = None      # relevance: the source's own BM25 (k1 = 1.2, b = 0.75) over title +
                                    # summary/text; None for time sorts. Scores are NOT comparable across sources
                                    # (each source's statistics are its own corpus): news_env merges relevance
                                    # results by rank, interleaving the sources


@runtime_checkable
class Source(Protocol):
    """One news source. Every method is a pure function of the source's data and its arguments."""

    name: str                       # one of SOURCES

    def search(self, query: Query) -> list[Hit]:
        """Up to query.limit + 1 hits in the query's sort order, every one with seen_ns <= query.hi_ns.
        Time sorts order by (seen_ns, id), descending for newest, ascending for oldest. Relevance orders by score,
        then newer first; query.offset hits are skipped first (offset + limit + 1 at most 1,100)."""
        ...

    def get(self, item_id: str, now_ns: int) -> dict[str, Any] | None:
        """The item with this id, or None when there is none or its seen_ns > now_ns."""
        ...

    def next_seen_after(self, t_ns: int) -> int | None:
        """The earliest seen_ns > t_ns of any item, or None (the stream's timer)."""
        ...

    def between(self, t0_ns: int, t1_ns: int) -> list[dict[str, Any]]:
        """The items with t0_ns < seen_ns <= t1_ns, oldest first, ties by id (the stream's batch)."""
        ...

    def describe(self) -> dict[str, Any]:
        """This source in GET /v1/sources: {"id", "name", "description", "languages", "updates"}. Written as a
        vendor describes a feed; nothing about how the service is run."""
        ...


# ---- full text (article.py) -----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class ArticleResult:
    status: int                     # 200 | 404 | 503
    body: dict[str, Any]            # 200: {"id", "url", "final_url", "retrieved_at", "title", "text"};
                                    # 404: {"error": "article_unavailable"}; 503: {"error": "unavailable"}
    provenance: str                 # "archive" (an Internet Archive capture, fetched now or taken from the cache:
                                    # the same capture) or "refused" (404/503); a cache hit is noted in `detail`,
                                    # not in the provenance
    source: str                     # "web.archive.org"
    detail: dict[str, Any] = field(default_factory=dict)   # for the environment's log row only (never sent)


class Fetch(Protocol):
    """An outbound GET through the gate's world egress (news_env.py wraps Environment.egress_request)."""

    async def __call__(self, url: str, *, headers: dict[str, str] | None = None,
                       timeout_s: float = 30.0) -> tuple[int, dict[str, str], bytes]:
        """(status, headers with lower-case names, the body decoded from any Content-Encoding). It never follows a
        redirect: a 3xx comes back as it is, and article.py decides. Raises OSError or asyncio.TimeoutError when there
        is no answer, and an OSError whose `reason` is "too_large" or "encoding" (news_env.BodyError) when the body is
        over the size cap or doesn't decode (a br body is refused as "encoding"). A gate refusal comes back as a
        response whose headers carry `x-rgym-gate-error` (an answer from the gate, not from the upstream)."""
        ...
