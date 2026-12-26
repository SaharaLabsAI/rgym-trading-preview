"""The Telegram source of proxy-news.internal, `bwenews`: the posts of the BWEnews channel.

Two halves:
- **The item rule** (`to_item`): one post of the channel, as a reader of the channel's public page records it,
  becomes one item (sources.ITEM_KEYS) and its seen_ns, or the reason it is left out. The rows of the channel's data
  file are what this rule gives.
- **The source** (`ChannelSource`), used at serve time by news_env.py: the items of one channel, in memory,
  answering sources.Source. `open_channel(name, folder)` reads the data folder: the base file `<name>.jsonl`, then
  each `ext/<F>/<name>.jsonl` in order.

**Visibility.** seen_ns is Telegram's server time of the post (to the second), which the channel can't set; the post's
own text (BWEnews writes a UTC+8 stamp there) is never a clock. Every method takes its time bound as an argument and
returns only items with seen_ns at or before it; nothing here reads a clock.

**Items.** id `bwenews:<Telegram post id>`; url the post's own link on Telegram; links the post's http(s) links in
order, each once: the message's hrefs, then any URL written as plain text that no href already gives (a few posts
carry their article link that way); outlet "BWEnews"; summary, domain and lang None (GET /v1/sources names the
languages). title = the post's first non-empty line; text = the whole post as posted (headline, translation, symbol
lines, BWEnews' own stamp, `source:` line). A reply post is its own text: the preview of the message it quotes is
not part of it.

**Left out** (first matching reason): `service` (Telegram service messages: "… pinned a photo", "… pinned «…»"),
`edited` (Telegram's "edited" label: only the latest text is known, so the first wording is lost), `deleted` (a later
read of the channel saw the post gone), `empty` (no text: photo-only posts).

**Matching** (sources.py: no stemming anywhere; whole words for spaced scripts). The title and the text are matched
apart, as gdelt matches its title and summary apart, so a phrase never runs from one field into the other; each side
is NFKC-normalised (full-width Latin letters and digits, common in Chinese text, match their ASCII forms) and
lower-cased. A Term or Phrase becomes a sequence of tokens: runs of letters and digits of spaced scripts (Latin,
Cyrillic, Hangul, …), split at every other character as tantivy's default tokenizer splits words, and runs of Han and
kana; a word with neither (`%`) is ignored, as gdelt ignores it. Then:
- the tokens must appear in order, two spaced-script tokens separated by at least one character that is not a letter,
  digit, Han or kana (white space or punctuation, any amount), so `"rate cut"` matches "rate-cut", `btc-usd` matches
  "BTC/USD", `op` matches "OP" and "op-ed" but not "option", `eth` matches "ETH/USDT" but not "Ethereum", and
  `bitcoin` does not match "bitcoins" (no stemming);
- the first and last token, when of a spaced script, may not touch another letter or digit of a spaced script in the
  text (whole words); Han and kana characters are not letters for this test, so `etf` matches inside "现货ETF获批";
- Han and kana runs match as substrings (`获批` matches inside "现货ETF获批上市"), and where one meets the next token
  nothing or any separators may come between (`etf获批` matches "ETF获批" and "ETF 获批").
gdelt (an English index) agrees on every spaced-script query; for Han and kana it holds no text to compare.

**Relevance** is BM25 with k1 = 1.2 and b = 0.75 as tantivy computes it: per field (title, text), score = idf * (k1 +
1) * tf / (tf + k1 * (1 - b + b * dl / avgdl)), idf = ln(1 + (N - df + 0.5) / (df + 0.5)), summed over the fields and
the query's distinct tokens. Scores are this source's own: N, df and avgdl are counted over the channel's items with
seen_ns <= the query's hi_ns only (so a score never depends on a later post), and news_env.py merges sources by rank,
never by score. The text field is scored without a first line equal to the title (BWEnews' text repeats its title),
so a title counts once. The query's tokens come from its Terms and Phrases outside a Not. Tokens: in runs of Han or
kana characters, every pair of adjacent characters (a lone character is itself a token); elsewhere, runs of letters
and digits. A one-character Chinese term therefore matches by substring but scores 0 unless the character stands
alone, and such hits rank newest first. Documents that match but share no token score 0.

**Threads.** news_env.py searches in a worker thread. `append` writes every structure before the `seen` list a search
bounds itself by, so a search always sees a consistent prefix.
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
from array import array
from bisect import bisect_left, bisect_right
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from sources import ITEM_KEYS, And, Expr, Hit, Not, Or, Phrase, Query, Term, iso

NS_PER_MS = 1_000_000
K1, B = 1.2, 0.75

OUTLETS = {"bwenews": "BWEnews"}
DROP_REASONS = ("service", "edited", "deleted", "empty")

TEXT_URL = re.compile(r"https?://[!-~]+")                       # a URL written as text: printable ASCII
URL_TAIL = ".,;:!?)]}'\""                                       # punctuation after a URL, not part of it

_CJK = "぀-ヿ㐀-䶿一-鿿豈-﫿"                                        # kana, Han (A, URO, compatibility)
TOKEN = re.compile(rf"(?P<cjk>[{_CJK}]+)|(?P<word>[^\W_{_CJK}]+)")
WORD = rf"[^\W_{_CJK}]"                                         # a letter or digit of a spaced script
SEP = r"[\W_]+"            # between two spaced-script tokens: white space or punctuation (never a letter, Han or kana)
JOIN = r"[\W_]*"           # where a Han or kana run meets the next token: nothing, or white space or punctuation
_IS_CJK = re.compile(rf"[{_CJK}]")

DESCRIBE = {
    "bwenews": {
        "id": "bwenews", "name": "BWEnews",
        "description": "Crypto market headlines from the BWEnews Telegram channel: listing and delisting notices of "
                       "exchanges (Binance, Upbit, Bithumb, Coinbase, Bitget), breaking headlines relayed from other "
                       "wires, and BWEnews' own items. Each post as published: usually an English or Korean headline "
                       "followed by a Chinese translation, often with coin tickers and a source link.",
        "languages": ["en", "ko", "zh"],
        "updates": "as posted, at any hour; a few posts a day",
    },
}


# ---- the item rule ---------------------------------------------------------------------------------------------------

def _links(post: Mapping[str, Any], text: str) -> list[str]:
    """The message's http(s) hrefs, then URLs written as text that no href gives (a link's visible text may be a
    shortened form of its href), each once, in order."""
    out: list[str] = []
    for u in post.get("links") or ():
        if isinstance(u, str) and u.startswith(("http://", "https://")) and u not in out:
            out.append(u)
    for m in TEXT_URL.finditer(text):
        u = m.group(0).rstrip(URL_TAIL)
        if u and not any(x.startswith(u) for x in out):
            out.append(u)
    return out


def _first_line(text: str) -> tuple[str, str]:
    """(the first non-empty line, the text after it)."""
    lines = text.split("\n")
    for k, line in enumerate(lines):
        if line.strip():
            return line.strip(), "\n".join(lines[k + 1:])
    return "", ""


def to_item(source: str, post: Mapping[str, Any], seen_ns: int | None = None) -> tuple[dict[str, Any], int] | str:
    """One post as (item, seen_ns), or the reason it is left out (one of DROP_REASONS). `post` holds `id` (Telegram's
    post id), `t_ms` (Telegram's time of the post, in milliseconds), `text`, `url`, `links` (the message's hrefs) and
    the marks `service`, `edited` and `deleted_seen_utc`. seen_ns is Telegram's time of the post unless the caller
    gives another first-seen time."""
    if source not in OUTLETS:
        raise ValueError(f"unknown channel source {source!r}")
    if post.get("service"):
        return "service"
    if post.get("edited"):
        return "edited"
    if post.get("deleted_seen_utc"):
        return "deleted"
    text = (post.get("text") or "").strip()
    if not text:
        return "empty"
    links = _links(post, text)
    title, body = _first_line(text)[0], text
    seen = int(post["t_ms"]) * NS_PER_MS if seen_ns is None else int(seen_ns)
    item = {"id": f"{source}:{int(post['id'])}", "source": source, "seen_at": iso(seen), "title": title,
            "summary": None, "text": body, "url": post["url"], "links": links, "domain": None,
            "outlet": OUTLETS[source], "lang": None}
    return item, seen


# ---- text normalisation, matching and tokens ---------------------------------------------------------------------

def norm(s: str) -> str:
    """NFKC, lower case, white space runs as one space."""
    return " ".join(unicodedata.normalize("NFKC", s).lower().split())


def tokens(s: str) -> list[str]:
    """BM25 tokens of a normalised string: CJK character bigrams, other words whole."""
    out: list[str] = []
    for m in TOKEN.finditer(s):
        run = m.group("cjk")
        if run is None:
            out.append(m.group("word"))
        elif len(run) == 1:
            out.append(run)
        else:
            out.extend(run[k:k + 2] for k in range(len(run) - 1))
    return out


def match_tokens(words: Iterable[str]) -> list[str]:
    """The matching tokens of a Term's or Phrase's words, in order: runs of spaced-script letters and digits, and runs
    of Han and kana, of the normalised words; every other character separates (module docstring)."""
    return [m.group(0) for w in words for m in TOKEN.finditer(norm(w))]


def _pattern(toks: list[str]) -> tuple[re.Pattern, str]:
    """The compiled pattern of a token sequence, and a literal every match contains."""
    src = ""
    for k, t in enumerate(toks):
        if k:
            src += JOIN if _IS_CJK.match(toks[k - 1][0]) or _IS_CJK.match(t[0]) else SEP
        src += re.escape(t)
    if not _IS_CJK.match(toks[0][0]):
        src = f"(?<!{WORD})" + src
    if not _IS_CJK.match(toks[-1][0]):
        src += f"(?!{WORD})"
    return re.compile(src), max(toks, key=len)


Pred = Callable[[tuple[str, ...]], bool]


def _compile(e: Expr) -> tuple[Pred | None, list[Pred]]:
    """(the positive predicate or None, the exclusions), as gdelt.py's _expr builds its query: a word with no token
    is ignored; an And left with exclusions only means everything else; nothing at all matches nothing."""
    if isinstance(e, (Term, Phrase)):
        toks = match_tokens((e.text,) if isinstance(e, Term) else e.words)
        if not toks:
            return None, []
        rx, lit = _pattern(toks)
        return (lambda fields: any(lit in f and rx.search(f) is not None for f in fields)), []
    if isinstance(e, Or):
        subs = [q for q in (_compile(p)[0] for p in e.parts) if q is not None]
        if not subs:
            return None, []
        return (subs[0] if len(subs) == 1 else (lambda fields: any(q(fields) for q in subs))), []
    if isinstance(e, Not):
        neg = _compile(e.part)[0]
        return None, ([neg] if neg is not None else [])
    if isinstance(e, And):
        pos: list[Pred] = []
        negs: list[Pred] = []
        for p in e.parts:
            q, n = _compile(p)
            if q is not None:
                pos.append(q)
            negs.extend(n)
        if not pos:
            return None, negs
        return (lambda fields: all(q(fields) for q in pos) and not any(n(fields) for n in negs)), []
    raise TypeError(f"not a query expression: {e!r}")


def matcher(expr: Expr) -> Callable[[tuple[str, ...] | str], bool]:
    """A predicate over normalised fields (title, text; each matched apart), or one normalised string."""
    pos, negs = _compile(expr)
    if pos is None:
        pos = (lambda fields: not any(n(fields) for n in negs)) if negs else (lambda fields: False)
    return lambda hay: pos((hay,) if isinstance(hay, str) else hay)


def query_tokens(expr: Expr) -> list[str]:
    """The distinct BM25 tokens of the expression's Terms and Phrases outside a Not, in order."""
    out: list[str] = []

    def walk(e: Expr) -> None:
        if isinstance(e, Term):
            words: Iterable[str] = (e.text,)
        elif isinstance(e, Phrase):
            words = e.words
        elif isinstance(e, (Or, And)):
            for p in e.parts:
                walk(p)
            return
        else:                                   # Not: excluded words don't score
            return
        for t in tokens(norm(" ".join(words))):
            if t not in out:
                out.append(t)
    walk(expr)
    return out


def scored_text(item: Mapping[str, Any]) -> str:
    """The text field as scored and matched: the text without a first line equal to the title."""
    text = item.get("text") or ""
    first, rest = _first_line(text)
    return rest if first and first == (item.get("title") or "").strip() else text


class _Field:
    """One field's BM25 statistics over the items in time order: postings and length prefix sums."""

    def __init__(self, texts: Iterable[str] = ()) -> None:
        self.postings: dict[str, tuple[array, array]] = {}
        self.prefix = array("q", [0])
        for text in texts:
            self.add(text)

    def add(self, text: str) -> None:
        """The next document (index len(prefix) - 1); postings first, its length last."""
        i = len(self.prefix) - 1
        toks = tokens(text)
        for tok, tf in Counter(toks).items():
            p = self.postings.get(tok)
            if p is None:
                p = self.postings[tok] = (array("i"), array("I"))
            p[0].append(i)
            p[1].append(tf)
        self.prefix.append(self.prefix[-1] + len(toks))

    def score(self, toks: list[str], docs: list[int], n_vis: int) -> dict[int, float]:
        """BM25 of each doc (ascending indices below n_vis), statistics over docs [0, n_vis): one pass over each
        token's postings between the first and last doc."""
        out = dict.fromkeys(docs, 0.0)
        if n_vis <= 0 or not docs:
            return out
        avgdl = (self.prefix[n_vis] / n_vis) or 1.0
        first, last = docs[0], docs[-1]
        for tok in toks:
            p = self.postings.get(tok)
            if p is None:
                continue
            idx, tfs = p
            df = bisect_left(idx, n_vis)
            if df == 0:
                continue
            idf = math.log(1.0 + (n_vis - df + 0.5) / (df + 0.5))
            for k in range(bisect_left(idx, first), bisect_right(idx, last)):
                d = idx[k]
                if d in out:
                    tf = tfs[k]
                    dl = self.prefix[d + 1] - self.prefix[d]
                    out[d] += idf * (K1 + 1) * tf / (tf + K1 * (1 - B + B * dl / avgdl))
        return out


# ---- the source (serve time) -------------------------------------------------------------------------------------

class ChannelSource:
    """One channel's items in memory, ordered by (seen_ns, id); a sources.Source."""

    def __init__(self, name: str, rows: Iterable[Mapping[str, Any]] = ()) -> None:
        if name not in OUTLETS:
            raise ValueError(f"unknown channel source {name!r}")
        self.name = name
        self.languages = frozenset(DESCRIBE[name]["languages"])
        self.keys: list[tuple[int, str]] = []
        self.seen: list[int] = []
        self.items: list[dict[str, Any]] = []
        self.by_id: dict[str, int] = {}
        self.hay: list[tuple[str, str]] = []      # the normalised title and text, matched apart
        self.fields = (_Field(), _Field())
        self.append(rows)

    @classmethod
    def from_file(cls, name: str, path: str | Path) -> "ChannelSource":
        with open(path, encoding="utf-8") as f:
            return cls(name, (json.loads(line) for line in f if line.strip()))

    def __len__(self) -> int:
        return len(self.seen)

    def max_post_id(self) -> int:
        """The highest Telegram post id held (0 when none)."""
        return max((int(i.split(":", 1)[1]) for i in self.by_id), default=0)

    def append(self, rows: Iterable[Mapping[str, Any]]) -> int:
        """Add rows (ITEM_KEYS plus seen_ns), which must all sort after every item held; returns how many."""
        batch: list[tuple[int, str, dict[str, Any]]] = []
        for r in rows:
            item = {k: r[k] for k in ITEM_KEYS}
            seen = int(r["seen_ns"])
            if item["source"] != self.name or not item["id"].startswith(self.name + ":") or item["seen_at"] != iso(seen):
                raise ValueError(f"{self.name}: row {item.get('id')!r} doesn't belong to this source or its seen_at "
                                 f"isn't its seen_ns")
            batch.append((seen, item["id"], item))
        batch.sort(key=lambda x: (x[0], x[1]))
        ids = [i for _, i, _ in batch]
        if len(set(ids)) != len(ids) or any(i in self.by_id for i in ids):
            raise ValueError(f"{self.name}: duplicate ids")
        if batch and self.keys and (batch[0][0], batch[0][1]) <= self.keys[-1]:
            raise ValueError(f"{self.name}: rows must come after the items held")
        for seen, iid, item in batch:           # every structure first; `seen`, which bounds a search, last
            k = len(self.items)
            self.items.append(item)
            self.keys.append((seen, iid))
            self.by_id[iid] = k
            title, body = norm(item["title"]), norm(scored_text(item))
            self.hay.append((title, body))
            self.fields[0].add(title)
            self.fields[1].add(body)
            self.seen.append(seen)
        return len(batch)

    def _hit(self, k: int, score: float | None = None) -> Hit:
        return Hit(dict(self.items[k]), self.seen[k], score)

    def search(self, query: Query) -> list[Hit]:
        if self.name not in query.sources or query.domains is not None:
            return []                           # a channel item has no domain
        if query.langs is not None and not (query.langs & self.languages):
            return []                           # its feed publishes in none of the languages asked for
        hi = bisect_right(self.seen, query.hi_ns)         # items [lo, hi) are inside the bounds; hi of them visible
        lo = 0 if query.lo_ns is None else bisect_left(self.seen, query.lo_ns, 0, hi)
        match = matcher(query.expr) if query.expr is not None else None
        want = query.limit + 1
        if query.sort == "relevance":
            if query.expr is None:
                raise ValueError("relevance needs a query expression")
            docs = [k for k in range(lo, hi) if match(self.hay[k])]
            toks = query_tokens(query.expr)
            scores = dict.fromkeys(docs, 0.0)
            for fld in self.fields:
                for d, s in fld.score(toks, docs, hi).items():
                    scores[d] += s
            docs.sort(key=lambda d: (scores[d], self.seen[d], self.keys[d][1]), reverse=True)
            return [self._hit(d, scores[d]) for d in docs[query.offset:query.offset + want]]
        out: list[Hit] = []
        if query.sort == "newest":
            if query.after is not None:
                hi = min(hi, bisect_left(self.keys, tuple(query.after), 0, hi))
            for k in range(hi - 1, lo - 1, -1):
                if match is None or match(self.hay[k]):
                    out.append(self._hit(k))
                    if len(out) == want:
                        break
            return out
        if query.sort == "oldest":
            if query.after is not None:
                lo = max(lo, bisect_right(self.keys, tuple(query.after), 0, hi))
            for k in range(lo, hi):
                if match is None or match(self.hay[k]):
                    out.append(self._hit(k))
                    if len(out) == want:
                        break
            return out
        raise ValueError(f"unknown sort {query.sort!r}")

    def get(self, item_id: str, now_ns: int) -> dict[str, Any] | None:
        k = self.by_id.get(item_id)
        if k is None or k >= len(self.seen) or self.seen[k] > now_ns:
            return None
        return dict(self.items[k])

    def next_seen_after(self, t_ns: int) -> int | None:
        k = bisect_right(self.seen, t_ns)
        return self.seen[k] if k < len(self.seen) else None

    def between(self, t0_ns: int, t1_ns: int) -> list[dict[str, Any]]:
        return [dict(self.items[k]) for k in range(bisect_right(self.seen, t0_ns), bisect_right(self.seen, t1_ns))]

    def describe(self) -> dict[str, Any]:
        d = DESCRIBE[self.name]
        return {**d, "languages": list(d["languages"])}


# ---- the data folder: the base file and its extensions ------------------------------------------------------------

EXT = "ext"                                             # ext/<YYYY-MM-DD>/<source>.jsonl, one folder per extension
_RE_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def extension_dirs(folder: str | Path) -> list[Path]:
    """The data folder's extension folders ext/<YYYY-MM-DD>/, oldest first ([] when there is no ext/); anything else
    under ext/ but a hidden entry raises ValueError."""
    root = Path(folder) / EXT
    if not root.is_dir():
        return []
    out = []
    for d in sorted(root.iterdir()):
        if d.name.startswith("."):
            continue
        if not (d.is_dir() and _RE_DAY.fullmatch(d.name)):
            raise ValueError(f"{d}: not an extension folder ext/<YYYY-MM-DD>/")
        out.append(d)
    return out


def _rows(path: Path) -> list[dict[str, Any]]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def open_channel(name: str, folder: str | Path) -> ChannelSource:
    """One channel of a data folder: `<name>.jsonl`, exactly ChannelSource.from_file when there is no ext/; then each
    extension's `ext/<F>/<name>.jsonl` appended in folder order (every extension folder holds the channel's file,
    possibly empty). An extension is how the data grows after its first release: a later release adds a folder and
    changes no earlier file. append() refuses a row that does not sort after every row held or repeats an id, so an
    extension can only add posts after the earlier ones; ranking statistics are taken over the rows visible at a
    query's time, so an earlier answer never depends on a later file."""
    folder = Path(folder)
    src = ChannelSource.from_file(name, folder / f"{name}.jsonl")
    for d in extension_dirs(folder):
        p = d / f"{name}.jsonl"
        if not p.is_file():
            raise ValueError(f"{p} is missing (every extension folder holds the channel's file)")
        try:
            src.append(_rows(p))
        except ValueError as e:
            raise ValueError(f"{p}: {e}") from None
    return src
