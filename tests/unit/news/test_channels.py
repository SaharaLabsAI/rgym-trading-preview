"""channels.py: posts become items or counted drops; ChannelSource never answers with an item before its seen_ns;
matching (whole words as token sequences, no stemming, punctuation as a separator, substrings in Chinese, the title
and the text apart; the same tokens as gdelt's index), the lang filter, paging, BM25 relevance (statistics from
visible items only, a title counted once) and appended rows. Every post here is made up."""
import math

import pytest

from channels import DESCRIBE, OUTLETS, ChannelSource, match_tokens, to_item
from sources import ITEM_KEYS, And, Not, Or, Phrase, Query, Term, iso

S = 1_000_000_000
T0 = 1_780_000_000 * S                       # a whole second


def post(pid, t_s, text, **kw):
    return {"id": pid, "url": f"https://t.me/C/{pid}", "t_ms": t_s * 1000, "text": text, "links": [], "edited": False,
            **kw}


def row(source, key, seen_ns, title, text):
    item = {"id": f"{source}:{key}", "source": source, "seen_at": iso(seen_ns), "title": title, "summary": None,
            "text": text, "url": f"https://t.me/x/{key}", "links": [], "domain": None, "outlet": "x", "lang": None}
    return {**item, "seen_ns": seen_ns}


def q(**kw):
    base = dict(expr=None, sources=frozenset({"bwenews"}), domains=None, langs=None, lo_ns=None, hi_ns=T0 + 100 * S,
                sort="newest", limit=10)
    return Query(**{**base, **kw})


def ids(hits):
    return [h.item["id"] for h in hits]


def test_posts_become_items_or_counted_drops():
    bwe = post(16303, 1_780_000_007, "\nAggrNews: US CPI HOT https://t.co/x\n\nAggrNews: 美国CPI\n————\n2026-07-01 04:46:58",
               links=["https://t.co/x", "https://t.co/x", "?q=%23tag"])
    item, seen = to_item("bwenews", bwe)
    assert list(item) == list(ITEM_KEYS) and seen == 1_780_000_007 * S and item["seen_at"] == iso(seen)
    assert item["id"] == "bwenews:16303" and item["title"] == "AggrNews: US CPI HOT https://t.co/x"
    assert item["text"] == bwe["text"].strip() and item["links"] == ["https://t.co/x"]
    assert (item["url"], item["outlet"], item["summary"], item["domain"], item["lang"]) == \
        ("https://t.me/C/16303", "BWEnews", None, None, None)
    assert to_item("bwenews", bwe, seen_ns=T0 + 7)[1] == T0 + 7                     # a first-seen time the caller gives
    in_text = post(16310, 1_780_000_400, "Wire: K00 lists on Exchange K\n\nsource: https://k-news.example/a/7")
    item, _ = to_item("bwenews", in_text)                                    # the article link in the text only
    assert (item["title"], item["text"], item["links"]) == ("Wire: K00 lists on Exchange K", in_text["text"],
                                                            ["https://k-news.example/a/7"])
    assert to_item("bwenews", post(1, 1, "x", edited=True)) == "edited"
    assert to_item("bwenews", post(2, 1, "  \n")) == "empty"
    assert to_item("bwenews", post(4, 1, "gone", deleted_seen_utc="2026-07-01T00:00:00Z")) == "deleted"
    assert to_item("bwenews", post(3, 1, "BWEnews pinned a photo", service=True)) == "service"


def test_only_the_bwenews_channel_is_known():
    assert list(OUTLETS) == list(DESCRIBE) == ["bwenews"]
    with pytest.raises(ValueError):
        ChannelSource("another-channel")
    with pytest.raises(ValueError):
        to_item("another-channel", post(1, 1, "x"))


def test_nothing_before_seen_ns_at_every_boundary():
    src = ChannelSource("bwenews", [row("bwenews", k, T0 + k * S, f"t{k}", "btc") for k in (2, 0, 1)])
    for expr in (None, Term("btc")):
        assert ids(src.search(q(expr=expr, hi_ns=T0 + S))) == ["bwenews:1", "bwenews:0"]
        assert ids(src.search(q(expr=expr, hi_ns=T0 + S - 1))) == ["bwenews:0"]
        assert ids(src.search(q(expr=expr, hi_ns=T0 - 1))) == []
        assert ids(src.search(q(expr=expr, hi_ns=T0 + S, sort="oldest", lo_ns=T0 + S))) == ["bwenews:1"]
    assert ids(src.search(q(expr=Term("btc"), hi_ns=T0 + S, sort="relevance"))) == ["bwenews:1", "bwenews:0"]
    assert src.get("bwenews:1", T0 + S)["id"] == "bwenews:1" and src.get("bwenews:1", T0 + S - 1) is None
    assert src.get("bwenews:9", T0 + 9 * S) is None
    assert src.next_seen_after(T0) == T0 + S and src.next_seen_after(T0 + 2 * S) is None
    assert [i["id"] for i in src.between(T0, T0 + 2 * S)] == ["bwenews:1", "bwenews:2"]
    assert src.between(T0 + 2 * S, T0 + 9 * S) == []


@pytest.mark.parametrize("expr,hits", [
    (Term("op"), ["bwenews:5"]),                              # OP and op-ed, never "option"
    (Term("eth"), ["bwenews:5"]),                             # ETH/USDT, never "Ethereum"
    (Term("etf"), ["bwenews:1"]),                             # a Latin word touching Han characters
    (Term("获批"), ["bwenews:1"]),                              # a substring inside a Chinese sentence
    (Term("etf获批"), ["bwenews:1"]),                           # mixed scripts: a phrase of the parts
    (Phrase(("fed", "cut")), ["bwenews:2"]),                  # across a line break
    (Phrase(("rate", "cut")), ["bwenews:2", "bwenews:6"]),    # "rate-cut": punctuation separates words
    (Term("btc-usd"), ["bwenews:6"]),                         # BTC/USD: one word's tokens, any separator
    (Term("bitcoin"), []),                                    # "bitcoins": no stemming
    (Phrase(("cut", "the")), []),                             # never from the title into the text
    (Term("btc"), ["bwenews:3", "bwenews:6"]),                # full-width letters
    (And((Or((Term("比特币"), Term("btc"))), Not(Term("rumour")))), ["bwenews:3", "bwenews:6"]),
    (And((Term("%"), Not(Term("btc")))), ["bwenews:1", "bwenews:2", "bwenews:4", "bwenews:5"]),  # % ignored
])
def test_matching_whole_words_and_chinese_substrings(expr, hits):
    src = ChannelSource("bwenews", [
        row("bwenews", 1, T0 + 1 * S, "现货ETF获批上市", "SEC 批准"),
        row("bwenews", 2, T0 + 2 * S, "Rate cut", "the fed\ncut rates"),
        row("bwenews", 3, T0 + 3 * S, "ＢＴＣ 突破", "全角字母"),
        row("bwenews", 4, T0 + 3 * S, "比特币下跌", "rumour only; options on Ethereum"),
        row("bwenews", 5, T0 + 4 * S, "OP and ETH/USDT", "an op-ed"),
        row("bwenews", 6, T0 + 5 * S, "BTC/USD rate-cut bets", "bitcoins")])
    assert ids(src.search(q(expr=expr, sort="oldest"))) == hits


def test_channel_tokens_are_the_gdelt_index_tokens():
    """One q means the same on gdelt and on the channel: for spaced scripts both split into the same tokens,
    lower-cased and unstemmed, and match a term or phrase as those tokens in order."""
    import gdelt
    for text in ("Fed's rate-cut odds: BTC/USD op-ed", "U.S. ETFs see $1.2B inflows; Bitcoins & AT&T",
                 "Binance lists XYZ_ABC (layer-2) — HACKED?", "Ünïcode Straße 2026-11-14T08:00Z"):
        assert match_tokens([text]) == gdelt.ANALYZER.analyze(text), text


def test_filters_lang_and_paging():
    src = ChannelSource("bwenews", [row("bwenews", k, T0 + k * S, f"t{k}", "x") for k in range(1, 5)])
    assert src.search(q(domains=frozenset({"x.com"}))) == []                              # no domain on a post
    assert len(src.search(q(langs=frozenset({"zh", "ja"})))) == 4                          # one of the feed's languages
    assert src.search(q(langs=frozenset({"ja"}))) == []
    assert src.search(q(sources=frozenset({"gdelt"}))) == []                              # not asked for
    for sort in ("newest", "oldest"):
        seen, after = [], None
        while True:
            page = src.search(q(sort=sort, limit=1, after=after))
            seen.append(page[0].item["id"])
            if len(page) <= 1:
                break
            after = (page[0].seen_ns, page[0].item["id"])
        assert seen == [f"bwenews:{k}" for k in ((4, 3, 2, 1) if sort == "newest" else (1, 2, 3, 4))]


def test_bm25_like_tantivy_blind_to_later_items_and_a_title_counted_once():
    one = [row("bwenews", 1, T0, "BTC", "Price: BTC")]
    later = one + [row("bwenews", 2, T0 + S, "BTC BTC BTC", "x BTC"), row("bwenews", 3, T0 + 2 * S, "eth", "eth")]
    rel = dict(expr=Term("btc"), sort="relevance", hi_ns=T0)
    (h,) = ChannelSource("bwenews", one).search(q(**rel))
    assert math.isclose(h.score, 2 * math.log(4 / 3))      # two fields; N = df = 1, dl = avgdl: idf each
    (h2,) = ChannelSource("bwenews", later).search(q(**rel))
    assert h2.score == h.score                              # items after hi_ns don't move N, df or avgdl
    hits = ChannelSource("bwenews", later).search(q(**{**rel, "hi_ns": T0 + 2 * S}))
    assert ids(hits) == ["bwenews:2", "bwenews:1"] and hits[0].score > hits[1].score
    repeated = ChannelSource("bwenews", [row("bwenews", 1, T0, "BTC", "BTC\n\nprice")])   # BWEnews' text repeats it
    (h3,) = repeated.search(q(**rel))
    assert math.isclose(h3.score, math.log(4 / 3))         # the title line scores in the title field only


def test_appended_rows_stay_ordered_and_hidden_until_seen():
    src = ChannelSource("bwenews", [row("bwenews", 1, T0, "a", "x")])
    assert src.max_post_id() == 1
    assert src.append([row("bwenews", 3, T0 + 5 * S + 7, "c", "btc"), row("bwenews", 2, T0 + 5 * S + 7, "b", "btc")]) == 2
    assert ids(src.search(q(expr=Term("btc"), hi_ns=T0 + 5 * S + 6))) == []
    assert ids(src.search(q(expr=Term("btc"), hi_ns=T0 + 5 * S + 7))) == ["bwenews:3", "bwenews:2"]
    assert src.next_seen_after(T0) == T0 + 5 * S + 7 and src.max_post_id() == 3
    with pytest.raises(ValueError):
        src.append([row("bwenews", 4, T0 + S, "too early", "x")])                       # before the items held
    with pytest.raises(ValueError):
        src.append([row("bwenews", 2, T0 + 9 * S, "again", "x")])                       # an id it has
