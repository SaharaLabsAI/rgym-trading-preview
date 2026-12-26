"""The books' age limit (hl_info.py's module docstring): a world whose build.json declares book_max_age_ms gives
l2Book, allMids and the paper exchange's book one rule, a snapshot older than the limit is no book; a world without it
keeps l2Book's walk-back to the look-back day and the others' look at this hour and the one before."""
import json

from hl_support import D24, H, M, write_world

from hl_info import Info, World
from hl_paper import Paper, Rules

BOOK_AT = D24 + H + 30 * M                                  # AAA's one snapshot: 01:30, mid 10.0
LIMIT = 2 * H


def world(tmp_path, limit: int | None):
    root = write_world(tmp_path / f"w{limit}", books=[("AAA", BOOK_AT, [("9.9", "1.0")], [("10.1", "1.0")])], mids=True)
    if limit is not None:
        b = json.loads((root / "build.json").read_text())
        (root / "build.json").write_text(json.dumps({**b, "book_max_age_ms": limit}))
    return World(root)


def seen(w: World, now: int) -> tuple:
    """(l2Book's rule, allMids' AAA, the book the paper exchange reads, its quote's context or None)."""
    info = Info(w)
    _, _, _, rule = info.answer({"type": "l2Book", "coin": "AAA"}, now)
    mid = info.answer({"type": "allMids"}, now)[1]["AAA"]
    book, ctx = Paper(w, Rules.of(None)).quote("AAA", now)
    return rule, mid, (book or {}).get("time"), ctx is not None


def test_one_rule_for_every_reader_with_the_limit(tmp_path):
    w = world(tmp_path, LIMIT)
    # 1.5 h old at 03:00, three hour files back: a book for all (the exchange still fills a book this old at the
    # context's impact prices, its own 30 s rule, so its quote is the context's)
    assert seen(w, D24 + 3 * H) == ("market:book", "10.0", None, True)
    assert w.book("AAA", D24 + 3 * H)["time"] == BOOK_AT
    assert seen(w, BOOK_AT + LIMIT)[:2] == ("market:book", "10.0")              # exactly the limit: still a book
    for now in (BOOK_AT + LIMIT + 1, D24 + 9 * H):                             # past it: no book anywhere
        assert seen(w, now) == ("market:book-none", "100.0", None, True)
        assert w.book("AAA", now) is None and w.book("AAA", now, None) is None


def test_without_the_limit_the_readers_answer_as_before(tmp_path):
    w = world(tmp_path, None)
    # 03:00: this hour and the one before hold no snapshot, so allMids and the exchange see none; l2Book walks back
    assert seen(w, D24 + 3 * H) == ("market:book", "100.0", None, True)
    assert w.book("AAA", D24 + 3 * H) is None and w.book("AAA", D24 + 3 * H, None)["time"] == BOOK_AT
    assert seen(w, D24 + 9 * H)[0] == "market:book"                           # however old
    assert seen(w, D24 + 2 * H + 59 * M)[:3] == ("market:book", "10.0", None)   # 01:30 in the hour before
