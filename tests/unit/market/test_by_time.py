"""The by-time tables of a market world (hl_info.py's module docstring): marks_at, mark_row, mids and ctx_at answer
the same with and without marks_t/, mids_t/ and ctx_t/ at minute, hour and day boundaries, the lazy line times find the
same rows, a request for every coin leaves the hour's contexts cached, and the paper exchange's views and replays are
unchanged.

The world is written here (marks_world); its tables are committed (tests/fixtures/market/by_time_tables), built once
from that same world for each of the three age limits of the books the first test uses."""
import bisect
import json
import random
import re
import shutil

from hl_support import BY_TIME, D23, D24, H, M, write_world

import hl_store as store
from hl_info import Info, World, _Times
from hl_paper import Paper, Rules, replay

TABLES = {None: "no_limit", 90 * M: "limit_90m", 20_000: "limit_20s"}       # book_max_age_ms -> its committed mids_t/


def row(t, oracle, mark):
    return {"time": t, "oracle": oracle, "mark": mark}


def marks_world(root, age=None):
    """A world whose marks/ has what the corners need. AAA: carried-in rows at each hour's start as the build writes
    them, updates at 23:59:59.5 of the day before, at 00:00:00.000, 00:00:59.999 and 00:01:00.000, two at one time,
    no block for hour 03 (the hour before reaches), none for 06-07 either (no row past the reach), and its oracle
    null once delisted at 20:00. BBB starts at 12:34:56.789 without a carried row. Books (and mids/) for AAA in
    hours 01, 02 and 05 and BBB in hour 13. Contexts: every minute of the day for AAA, from 12:34 for BBB (it appears
    mid-day), none at all at 07:13, none in hour 09, and BBB's in hour 15 as the archive writes a bookless coin's
    (zeros where the API has null)."""
    books = [("AAA", D24 + 1 * H + 30 * M + 7, [("99", "1")], [("101", "1")]),
             ("AAA", D24 + 2 * H + 59 * M + 59_999, [("98", "1")], [("100", "1")]),
             ("AAA", D24 + 5 * H, [("97", "1")], [("99", "1")]),
             ("AAA", D24 + 5 * H + 30_000, [("96", "1")], [("98", "1")]),
             ("BBB", D24 + 13 * H + 5 * M, [("9", "1")], [("11", "1")])]
    root = write_world(root, books=books, mids=True)
    blocks = {
        ("20260623", "AAA/23"): [row(D24 - 2 * H, "100", "100.1"), row(D24 - 500, "100", "100.2")],
        ("20260624", "AAA/00"): [row(D24 - 500, "100", "100.2"), row(D24, "101", "101.1"),
                                 row(D24 + 59_999, "102", "102.1"), row(D24 + M, "103", "103.1"),
                                 row(D24 + M, "103", "103.2"), row(D24 + 30 * M + 1, "104", None)],
        ("20260624", "AAA/01"): [row(D24 + 30 * M + 1, "104", None), row(D24 + H + 17 * M, "105", "105.1")],
        ("20260624", "AAA/02"): [row(D24 + H + 17 * M, "105", "105.1"), row(D24 + 2 * H + 59 * M, "106", "106.1")],
        ("20260624", "AAA/04"): [row(D24 + 4 * H + 20 * M, "107", "107.1")],      # no carried row: 04:00-04:20
        ("20260624", "AAA/05"): [row(D24 + 4 * H + 20 * M, "107", "107.1")],      # reaches back to hour 03, which
        ("20260624", "AAA/20"): [row(D24 + 20 * H + 5, None, "108.1")],          # has no block
        ("20260624", "BBB/12"): [row(D24 + 12 * H + 34 * M + 56_789, "9", "9.1"),
                                 row(D24 + 12 * H + 59 * M + 59_999, "9", "9.2")],
        ("20260624", "BBB/13"): [row(D24 + 12 * H + 59 * M + 59_999, "9", "9.2")],
    }
    for day in ("20260623", "20260624"):
        with store.PackWriter(root / "marks" / day) as w:
            for (d, k), rows in sorted(blocks.items()):
                if d == day:
                    w.add(k, rows, [r["time"] for r in rows])
    ctx = store.Pack(root / "ctx" / "20260624")
    keep = {k: [r for r in ctx.rows(k) if r["time"] != D24 + 7 * H + 13 * M
                and (r["coin"] == "AAA" or r["time"] >= D24 + 12 * H + 34 * M)] for k in ctx.keys() if k != "09"}
    ctx.close()
    for r in keep["15"]:
        if r["coin"] == "BBB":
            r.update(midPx="0", premium="0", impactPxs=["0", "0"])
    with store.PackWriter(root / "ctx" / "20260624") as w:
        for k, rows in keep.items():
            w.add(k, rows, [r["time"] for r in rows])
    b = json.loads((root / "build.json").read_text())
    if age is not None:
        b["book_max_age_ms"] = age
    (root / "build.json").write_text(json.dumps(b))
    return root


def with_tables(root, age=None):
    """marks_world with its committed by-time tables beside the by-coin packs."""
    root = marks_world(root, age)
    for stream in ("marks_t", "ctx_t"):
        shutil.copytree(BY_TIME / stream, root / stream)
    shutil.copytree(BY_TIME / "mids_t" / TABLES[age], root / "mids_t")     # the one table the age limit changes
    return root


def moments(root) -> list[int]:
    """Every update's and snapshot's time and its neighbours, every hour's and minute's edges, and random ones."""
    ts = set()
    for stream in ("marks", "mids", "book"):
        for p in (root / stream).glob("*.idx.json"):
            pk = store.Pack(str(p)[:-len(".idx.json")])
            for k in pk.keys():
                for line in pk.lines(k):
                    for t in map(int, re.findall(rb'1782\d{9}', line)):
                        ts |= {t - 1, t, t + 1}
    for h in range(D23, D24 + 25 * H, H):
        ts |= {h - 1, h, h + 1, h + M - 1, h + M, h + 10 * M, h + 30 * M}
    ts |= {D24 + 7 * H + 13 * M + 1, D24 + 9 * H + 30 * M, D24 + 12 * H + 34 * M - 1, D24 + 24 * H - 1,
           D24 + 15 * H + 30 * M}
    ts |= {D24 + 3 * H + 30 * M, D24 + 4 * H + 10 * M, D24 + 7 * H, D24 + 12 * H + 34 * M, D24 + 20 * H + 6,
           D24 + 5 * H + 50_000, D24 + 5 * H + 50_001}                       # the corners test_answers_... names
    rng = random.Random(3)
    ts |= {rng.randrange(D23, D24 + 24 * H) for _ in range(300)}
    return sorted(ts)


def answers(w: World, ts) -> list:
    out = []
    for t in ts:
        got = w.marks_at(t)                     # with tables: decodes the minute, which mark_row then reads
        w._ctx.clear()                          # ctx_at answers from an hour decoded already: not from the table
        out.append((t, got, w.mids(t), [(w.mark_row(c, t), w.mark_row(c, t, strict=True)) for c in ("AAA", "BBB", "X")],
                    w.ctx_at(t)))
    return out


def plain(root, cache: int = 64) -> World:
    w = World(root, cache=cache)
    w.by_time_root = None
    return w


def test_answers_equal_with_and_without_tables(tmp_path):
    for age in (None, 90 * M, 20_000):
        root = with_tables(tmp_path / f"w{age}", age)
        assert (root / "marks_t" / "20260623.idx.json").is_file() and (root / "mids_t" / "20260624.idx.json").is_file()
        assert (root / "ctx_t" / "20260624.idx.json").is_file() and not (root / "ctx_t" / "20260623.idx.json").exists()
        ts = moments(root)
        with_t, without = answers(World(root), ts), answers(plain(root), ts)
        assert with_t == without
        # the corners answer as the by-coin reader says they should
        at = {t: (m, mids, rows) for t, m, mids, rows, _ in without}
        ctx = {t: c for t, *_, c in without}
        assert ctx[D24 + 7 * H + 13 * M + 1] == {} and ctx[D24 + 9 * H + 30 * M] == {}       # minutes with no row
        assert set(ctx[D24 + 12 * H + 34 * M - 1]) == {"AAA"} and set(ctx[D24 + 12 * H + 34 * M]) == {"AAA", "BBB"}
        assert ctx[D24 + 15 * H + 30 * M]["BBB"]["midPx"] is None
        assert set(ctx[D24]) == {"AAA"} and ctx[D24 - 1] == {} and ctx[D24 + 24 * H - 1]["BBB"]["markPx"] == "100"
        assert at[D24 + M][0]["AAA"]["mark"] == "103.2" and at[D24 + M][2][0][1]["mark"] == "102.1"   # strict
        assert at[D24 + 3 * H + 30 * M][0]["AAA"]["mark"] == "106.1"           # the hour before reaches
        assert "AAA" not in at[D24 + 4 * H + 10 * M][0]                         # two hours back it does not
        assert "AAA" not in at[D24 + 7 * H][0] and "BBB" not in at[D24 + 12 * H + 34 * M][0]
        assert at[D24 + 20 * H + 6][0]["AAA"] == row(D24 + 20 * H + 5, None, "108.1")
        assert at[D24 - 1][0]["AAA"]["mark"] == "100.2" and at[D24][2][0][1]["mark"] == "100.2"     # day edge
        if age == 20_000:
            assert "AAA" in at[D24 + 5 * H + 50_000][1] and "AAA" not in at[D24 + 5 * H + 50_001][1]
        # the rows are fresh dicts
        w = World(root)
        w.marks_at(D24 + M)["AAA"]["mark"] = "changed"
        assert w.marks_at(D24 + M)["AAA"]["mark"] == "103.2"


def test_lazy_times_find_the_same_rows():
    rng = random.Random(5)
    ts = sorted(rng.randrange(1000, 2000) for _ in range(500))        # with repeats
    lazy = _Times([b'{"x":1,"time":%d,"y":"a"}' % t for t in ts], re.compile(rb'"time":(\d+)'))
    for probe in [0, 999, 1000, 2000, 5000] + ts[::7] + [t + 1 for t in ts[::11]]:
        assert bisect.bisect_left(lazy, probe) == bisect.bisect_left(ts, probe)
        assert bisect.bisect_right(lazy, probe) == bisect.bisect_right(ts, probe)
    assert [lazy[i] for i in range(len(ts))] == ts
    fresh = _Times(lazy.lines, lazy.rx)
    bisect.bisect_right(fresh, 1500)
    assert len(fresh) == 500 and sum(v is not None for v in fresh.memo) <= 10     # only the probed lines were read


def test_a_request_for_every_coin_keeps_the_hours_contexts(tmp_path, monkeypatch):
    root = with_tables(tmp_path / "w")
    w = World(root, cache=2)
    now = D24 + 5 * H + 17 * M
    loads = []
    inner = store.Pack.raw
    monkeypatch.setattr(store.Pack, "raw", lambda self, key: loads.append((self.data_path.parent.name, key))
                        or inner(self, key))
    Info(w).answer({"type": "metaAndAssetCtxs"}, now)
    Paper(w, Rules.of(None)).markets(now)
    assert sorted(loads) == [("ctx_t", "05:17"), ("marks_t", "05:17"), ("mids_t", "05:17")]   # a block each
    hour = w.ctx_hour(D24 + 5 * H)                                  # the catch-up's hour, and a coin's book
    w.book("AAA", now)
    Info(w).answer({"type": "metaAndAssetCtxs"}, now + 2 * M)
    Paper(w, Rules.of(None)).markets(now + 3 * M)
    loads.clear()
    assert w.ctx_hour(D24 + 5 * H) is hour and w.book("AAA", now) is not None and loads == []
    # without the tables the coins' hours of marks fill the blocks' cache, but the contexts have their own
    w = plain(root, cache=2)
    ctx = w.ctx_at(now)
    Info(w).answer({"type": "metaAndAssetCtxs"}, now)
    loads.clear()
    assert w.ctx_at(now) is ctx and loads == []


def test_paper_views_and_replay_equal_with_and_without_tables(tmp_path, monkeypatch):
    root = with_tables(tmp_path / "w")
    t0 = D24 + 13 * H + 6 * M
    journal = [{"t": t0, "op": "order", "body": {"coin": "AAA", "side": "buy", "size": "2", "type": "market"}},
               {"t": t0 + 1, "op": "order", "body": {"coin": "BBB", "side": "sell", "size": "10", "type": "market"}},
               {"t": t0 + 2, "op": "order", "body": {"coin": "AAA", "side": "sell", "size": "2", "type": "market",
                                                      "reduce_only": True,
                                                      "trigger": {"kind": "take_profit", "trigger_px": "108"}}},
               {"t": t0 + 3, "op": "leverage", "body": {"coin": "AAA", "leverage": 3}}]
    seen = []
    for w in (World(root), plain(root)):
        p = Paper(w, Rules.of(None))
        out = replay(p, journal)
        views = []
        for now in (t0 + 4, D24 + 20 * H, D24 + 20 * H + 5, D24 + 23 * H + 59 * M):
            p.advance(now)
            views.append((p.account(now), p.markets(now), [p.position_view(c, now) for c in sorted(p.pos)]))
        seen.append((out, views, [p.fill_view(f) for f in p.fills], [p.payment_view(x) for x in p.payments],
                     str(p.value(D24 + 24 * H - 1))))
    assert seen[0] == seen[1] and seen[0][2]                     # the same, with fills
    # a world without marks is never asked for them
    bare = World(write_world(tmp_path / "bare"))
    monkeypatch.setattr(bare, "marks_at", lambda t: (_ for _ in ()).throw(AssertionError("marks_at called")))
    p = Paper(bare, Rules.of(None))
    p.advance(t0)
    p.place(t0, {"coin": "AAA", "side": "buy", "size": "1", "type": "market"})
    assert p.markets(t0 + 1) and p.account(t0 + 1)["positions"]
