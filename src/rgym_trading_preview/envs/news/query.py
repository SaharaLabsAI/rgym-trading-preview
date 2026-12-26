"""The `q` parameter of proxy-news.internal's GET /v1/news, parsed into the expression of sources.py:

    parse('fed "rate cut" OR hike -rumour')
      == And((Term("fed"), Or((Phrase(("rate", "cut")), Term("hike"))), Not(Term("rumour"))))

The grammar (sources.py states it; this module is its one implementation):
- at most 200 characters; words separated by white space must all match (an implied AND);
- `"a phrase"` matches its words in order; a phrase of one word is that word (a Term);
- `a OR b` matches either; only upper-case `OR` is the operator (`or` is a word). OR binds tighter than the implied
  AND, so `x a OR b` is x AND (a OR b); `a OR b OR c` is one Or of three;
- `-word` and `-"a phrase"` exclude; a `-` inside a word (`layer-2`) is part of the word;
- no parentheses and no field prefixes: a `(` or `)` is refused, and a colon is an ordinary character of a word;
- words and phrases are lower-cased here; how a source matches them is the source's own (sources.py).

What the parser refuses, each a ValueError whose message is the 400's detail: an empty query, more than 200
characters, an unclosed or stray quote, an empty phrase, a lone `-`, `OR` without a word or phrase on each side, an
excluded word inside an OR, parentheses, and a query that only excludes.

Returned: the single part itself when there is one (a Term, Phrase or Or), else an And of the parts in the order
typed. Pure; no I/O.
"""
from __future__ import annotations

from dataclasses import dataclass

from sources import And, Expr, Not, Or, Phrase, Term

MAX_CHARS = 200


@dataclass(frozen=True)
class _Tok:
    kind: str                       # "word" | "phrase" | "or"
    words: tuple[str, ...]          # the word (one) or the phrase's words, as typed
    neg: bool = False


def _tokens(q: str) -> list[_Tok]:
    out: list[_Tok] = []
    i, n = 0, len(q)
    while i < n:
        if q[i].isspace():
            i += 1
            continue
        neg = False
        if q[i] == "-":
            if i + 1 >= n or q[i + 1].isspace():
                raise ValueError("a '-' must be followed by a word or a phrase to exclude, as in -rumour")
            neg, i = True, i + 1
        if q[i] == '"':
            j = q.find('"', i + 1)
            if j < 0:
                raise ValueError('q has an unclosed quote: a phrase is written "like this"')
            words = tuple(q[i + 1:j].split())
            if not words:
                raise ValueError('q has an empty phrase ("")')
            out.append(_Tok("phrase", words, neg))
            i = j + 1
            continue
        j = i
        while j < n and not q[j].isspace():
            j += 1
        word = q[i:j]
        if '"' in word:
            raise ValueError('quotes must enclose a phrase, as in "rate cut"')
        if "(" in word or ")" in word:
            raise ValueError("parentheses are not supported: words are combined with AND, a OR b, and -word")
        out.append(_Tok("or" if word == "OR" and not neg else "word", (word,), neg))
        i = j
    return out


def _node(t: _Tok) -> Expr:
    words = tuple(w.lower() for w in t.words)
    node: Expr = Term(words[0]) if len(words) == 1 else Phrase(words)
    return Not(node) if t.neg else node


def parse(q: str) -> Expr:
    """The expression of `q`, or ValueError with a message fit for a 400."""
    if len(q) > MAX_CHARS:
        raise ValueError(f"q is at most {MAX_CHARS} characters")
    toks = _tokens(q)
    if not toks:
        raise ValueError("q is empty")
    parts: list[Expr] = []
    i = 0
    while i < len(toks):
        if toks[i].kind == "or":
            raise ValueError("OR needs a word or a phrase on each side, as in btc OR bitcoin")
        group = [toks[i]]
        while i + 1 < len(toks) and toks[i + 1].kind == "or":
            if i + 2 >= len(toks) or toks[i + 2].kind == "or":
                raise ValueError("OR needs a word or a phrase on each side, as in btc OR bitcoin")
            group.append(toks[i + 2])
            i += 2
        i += 1
        if len(group) == 1:
            parts.append(_node(group[0]))
        elif any(t.neg for t in group):
            raise ValueError("an excluded word or phrase can't be part of an OR")
        else:
            parts.append(Or(tuple(_node(t) for t in group)))
    if all(isinstance(p, Not) for p in parts):
        raise ValueError("q needs at least one word or phrase to find, besides the excluded ones")
    return parts[0] if len(parts) == 1 else And(tuple(parts))
