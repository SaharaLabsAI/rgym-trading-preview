"""When the lake serves a row: a minute after it closes (hl_lakestore.py), on lake_rows_store.py's store, which has
every kind of dataset (events, candles, hourly and daily summaries, the per-day coin list), a dataset an extension
adds, a dataset whose rows start after the store's first day, gaps, short days, coins first seen mid-day and two
catalogs.

- The sweep: at a few hundred nows (each row's moment and the millisecond before it, the first minute of each day,
  the frontier, random ones), on the whole store and on one whose run was given its first three days, /v2/data's scan
  gives exactly the rows available then, as read straight from the day files, with random time bounds too; and every
  coin, first and last day, short day, gap and dataset listed obeys the same rule. /v1 lists what has a complete day.
- A long reply's bytes do not depend on the rows after now.
- Time bounds and the header X-Lake-Through, over HTTP.
- Today's table in memory takes the columns a later scan asks for, and a scan whose day another scan drops meanwhile
  still replies from what it found and read.
- A catalog answers from its frontier, and a day file whose rows leave their day is refused."""
import json
import random
from datetime import date, timedelta

import numpy as np
import pyarrow as pa
import pyarrow.ipc as pa_ipc
import pyarrow.parquet as pq
import pytest

import hl_lakestore as st
import lake_rows_store as rs
import market_env
from hl_lake import LakeError
from hl_lakestore import LakeStore
from hl_support import WORLD, env_spec

D, H, M, DAY = rs.D, rs.H, rs.M, rs.DAY
F0 = rs.ms(rs.F)                                                     # the frontier, F 00:00
GAPPED = {"trades"} | set(st.KLINES)                                 # the datasets the store gives gaps
GIVEN = {"first": "2026-05-29", "last": rs.F}


def key(ds: str, rows: list[tuple]) -> list:
    """Rows as a scan of the time column gives them: (coin, time); for universe its coins."""
    return [r[1] for r in rows] if ds == "universe" else [(r[1], r[2]) for r in rows]


def scanned(store: LakeStore, ds: str, now: int, coins=None, start=None, end=None) -> list:
    tf = st.time_field(st.SPECS[ds])
    schema, batches = store.scan(ds, coins, start, end, [tf or "coin"], now)
    t = pa.Table.from_batches(list(batches), schema=schema)
    return t.column("coin").to_pylist() if tf is None else list(zip(*(t.column(n).to_pylist() for n in ("coin", tf))))


def sweep_nows(every: dict) -> list[int]:
    """Each row's moment and the ms before it, each gap's listing (the whole second of its end + D) and each short
    day's completion (and the ms before), 00:00:00, 00:00:59 and 00:01:00 of each day, the frontier, random nows."""
    moments = {rs.available(ds, r[2], r[0]) for ds, rows in every.items() for r in rows}
    moments |= {rs.ms(g[1][:-1]) + 1000 + D for g in rs.GAPS} | {rs.ms(s["day"]) + DAY + D for s in rs.SHORT}
    nows = {t - dt for t in moments for dt in (0, 1)}
    nows |= {rs.ms(d) + dt for d in rs.DAYS + ["2026-06-02"] for dt in (0, 59_000, 60_000)}
    rnd = random.Random(4)
    nows |= {F0 - 1, F0, rnd.randrange(rs.ms("2026-06-02"), rs.ms("2026-06-09"))}
    nows |= {rnd.randrange(rs.ms(rs.DAYS[0]), rs.ms("2026-06-02") + H) for _ in range(60)}
    return sorted(nows)


def bound(rnd: random.Random, times: list[int], end: bool) -> tuple[str | None, int | None]:
    """A random /v2/data bound (none, a day, a time or ms; often a row's time or a ms off it) and the first (start) or
    last (end) ms it includes."""
    t = rnd.choice(times) + rnd.choice((-1, 0, 1)) if rnd.random() < 0.5 else \
        rnd.randrange(rs.ms(rs.DAYS[0]) - H, rs.ms("2026-06-02") + H)
    kind = rnd.randrange(4)
    if kind == 1:
        day = rs.iso(t)[:10]
        return day, rs.ms(day) + (DAY - 1 if end else 0)
    if kind == 2:
        return rs.iso(t)[:19] + "Z", t // 1000 * 1000
    return (str(t), t) if kind == 3 else (None, None)


@pytest.mark.parametrize("days", [None, GIVEN], ids=["whole", "given"])
def test_each_row_is_served_from_its_moment_and_everything_listed_follows(tmp_path, days):
    root = rs.write(tmp_path / "store")
    if days is not None:                                             # the folder as a fetch of those days leaves it
        for p in root.glob("*/2026-06-01.parquet"):
            p.unlink()
    store = LakeStore(root, days=days)
    until = rs.ms(days["last"]) + DAY if days else 1 << 62
    every = {ds: rs.rows(root, ds) for ds in st.SPECS}
    nows = sweep_nows(every)
    assert len(nows) > 200
    rnd = random.Random(5)
    for i, now in enumerate(nows):
        last = min(rs.last_complete(now), days["last"] if days else "9999")
        desc, v1 = store.describe(now)["datasets"], store.datasets(now)["datasets"]
        wholes = {}
        for ds, spec in st.SPECS.items():
            rows = [r for r in every[ds] if rs.available(ds, r[2], r[0]) <= now]
            where = f"{ds} at {rs.iso(now)}"
            done = [r for r in rows if r[0] <= last]                 # the rows of complete days
            whole = wholes[ds] = bool(done) and (ds != "positioning" or last >= rs.F)
            # /v2 lists it from its first row; /v1 from a complete day with rows, in the catalog of that day
            assert (ds in desc, ds in v1) == (bool(rows), whole), where
            if not whole:
                with pytest.raises(LakeError):
                    store.coins(ds, now)
            if not rows:
                with pytest.raises(LakeError):
                    store.scan(ds, None, None, None, None, now)
                continue
            e = desc[ds]
            assert scanned(store, ds, now) == key(ds, rows), where
            assert e["through"] == (rs.ms(last) + DAY if ds == "universe" else min(now - D, until)), where
            assert (e["first_day"], e["last_day"]) == (min(r[0] for r in rows),
                                                       max((r[0] for r in done), default=None)), where
            assert e.get("gaps", []) == [g for g in rs.GAPS if ds in GAPPED and rs.ms(g[1][:-1]) + 1000 + D <= now
                                         and rs.ms(g[1][:-1]) <= until], where      # (the trade that ends it: + 500 ms)
            assert e.get("short_days", []) == [s for s in rs.SHORT if ds.startswith("contexts") and s["day"] <= last], \
                where
            if whole:
                assert (v1[ds]["first_day"], v1[ds]["last_day"]) == (min(r[0] for r in done), e["last_day"]), where
            if not spec["per_coin"]:
                continue
            coins = sorted({r[1] for r in rows})                     # a coin is listed once its first row is served
            assert e["coins"] == coins, where
            if any(r[0] > last for r in rows):                       # some coins of a day in memory, by their rows
                pick = sorted({coins[i % len(coins)], coins[(i + 2) % len(coins)]})
                assert scanned(store, ds, now, pick) == key(ds, [r for r in rows if r[1] in pick]), where
            if whole:                                                # /v1: the coins with a complete day, each with
                per = {c: [r[0] for r in done if r[1] == c] for c in sorted({r[1] for r in done})}    # its last day
                want = [{"coin": c, "first_day": d[0], "last_day": d[-1]} for c, d in per.items()]    # with rows
                assert store.coins(ds, now)["coins"] == want and v1[ds]["coins"] == len(want), where
            held = store._partial.get(ds, {})                        # today's tables: few, and only of open days
            assert len(held) <= st.PARTIAL_DAYS and all(st.visible_from(d) > now for d in held), where
        for ds, coin in (("trades", "EEE"), ("funding", "CCC"), ("contexts_1d", "DDD"), ("contexts_1h", "AAA"),
                         ("positioning", "AAA")):
            of = sorted({r[0] for r in every[ds] if r[1] == coin})
            if not wholes[ds]:                                       # not in /v1 yet: nor are its files
                with pytest.raises(LakeError):
                    store.files(ds, coin, None, None, now, "")
                assert store.read(ds, coin, of[0], now) is None, (ds, rs.iso(now))
                continue
            got = [f["period"] for f in store.files(ds, coin, None, None, now, "")["files"]]
            assert [d for d in of if d in got or d[:7] in got] == [d for d in of if d <= last], (ds, rs.iso(now))
            assert not got or store.read(ds, coin, got[0], now) is not None, (ds, rs.iso(now))
        assert store.read("trades", "AAA", (date.fromisoformat(last) + timedelta(1)).isoformat(), now) is None
        if not desc:
            continue                                                 # (the first minute: no row served yet)
        ds = rnd.choice([ds for ds in st.SPECS if ds in desc])       # random bounds, both included
        times = [r[2] for r in every[ds] if r[2] is not None] or [rs.ms(r[0]) for r in every[ds]]
        (lo, a), (hi, b) = bound(rnd, times, False), bound(rnd, times, True)
        if ds == "universe" and not all(x is None or len(x) == 10 for x in (lo, hi)):
            with pytest.raises(LakeError):                           # a time bound on universe
                scanned(store, ds, now, start=lo, end=hi)
            continue
        at = (lambda r: rs.ms(r[0])) if ds == "universe" else (lambda r: r[2])
        want = [r for r in every[ds] if rs.available(ds, r[2], r[0]) <= now
                and (a is None or at(r) >= a) and (b is None or at(r) <= b)]
        assert scanned(store, ds, now, start=lo, end=hi) == key(ds, want), (ds, rs.iso(now), lo, hi)


def test_a_reply_does_not_show_how_many_rows_the_day_still_has(tmp_path, monkeypatch):
    """Three stores of one day whose rows to noon are the same and whose later ones differ (none, some, many, with a
    coin first seen after noon). At 12:01 every format gives the same bytes from each of them, chunk by chunk, in a
    reply of more than two chunks and in one of many small chunks."""
    past, day = {"AAA": 90_000, "BTC": 210_003}, "2026-03-01"
    noon = 12 * H
    stores = []
    for i, later in enumerate(({}, {"BTC": 70_001, "ZZZ": 5}, {"AAA": 33_333, "BTC": 150_000})):
        root, meta, cols = tmp_path / str(i), {}, {f["name"]: [] for f in st.SPECS["contexts"]["fields"]}
        for k, coin in enumerate(sorted({*past, *later})):
            meta[coin] = [0, None, None]
            for seed, n, lo in ((k, past.get(coin, 0), 0), (100 * i + k, later.get(coin, 0), noon)):
                g = np.random.default_rng(seed)
                t = rs.ms(day) + lo + np.sort(g.integers(1, noon, n))
                px = pa.array(g.integers(1, 10**6, n), mask=g.random(n) < 0.3)                # with empty cells
                for name, arrays in cols.items():
                    arrays.append(pa.array(t) if name == "time" else px)
                if n:
                    meta[coin] = [meta[coin][0] + n, meta[coin][1] or int(t[0]), int(t[-1])]
        size = st.write_day(st.day_path(root, "contexts", day), "contexts", day,
                            st.coin_column([(c, m[0]) for c, m in meta.items()]),
                            {name: pa.concat_arrays(arrays) for name, arrays in cols.items()},
                            {f["name"]: 3 for f in st.SPECS["contexts"]["fields"] if f["type"] == "dec"}, meta)
        (root / "store.json").write_text(json.dumps({"format": st.STORE_FORMAT, "name": "t", "datasets": st.SPECS}))
        (root / "catalogs").mkdir()
        (root / "catalogs" / "2026-03-02.json").write_text(json.dumps({
            "format": st.CATALOG_FORMAT, "store": "t", "end": "2026-03-02", "previous": None, "datasets": {"contexts": {
                "coins": {c: [day, day] for c in meta}, "files": {day: [size, "", sum(m[0] for m in meta.values())]}}}}))
        stores.append(LakeStore(root))

    def reply(store: LakeStore, fmt: str) -> list[bytes]:
        enc = market_env._Encoder(fmt, *store.scan("contexts", None, None, None, ["time", "mid_px"],
                                                   rs.ms(day) + noon + D))
        return list(iter(enc.next, None))

    whole = market_env.CHUNK_ROWS
    assert sum(past.values()) > 2 * whole
    for rows, formats in ((whole, ("parquet", "arrow", "csv")), (1000, ("parquet", "arrow"))):
        monkeypatch.setattr(market_env, "CHUNK_ROWS", rows)
        for fmt in formats:
            first, *others = (reply(s, fmt) for s in stores)
            assert all(r == first for r in others), (fmt, rows)
            if fmt == "arrow":
                sizes = [b.num_rows for b in pa_ipc.open_stream(b"".join(first))]
                assert sum(sizes) == sum(past.values()) and set(sizes[:-1]) == {rows}


async def test_time_bounds_are_both_included_and_replies_carry_through(tmp_path):
    from market_env import MarketEnv
    from rgym.env.conformance import running
    root, world = rs.write(tmp_path / "store"), tmp_path / "world"
    world.mkdir()
    for p in WORLD.iterdir():                                        # the committed world's files, its span moved to
        (world / p.name).symlink_to(p) if p.name != "build.json" else None                   # hold the store's days
    build = json.loads((WORLD / "build.json").read_text())
    build["span"]["start"] = "2026-05-29T00:00:00Z"
    (world / "build.json").write_text(json.dumps(build))
    aaa = [(d, t) for d, c, t in rs.rows(root, "trades") if c == "AAA"]
    now = F0 + 10 * H + 30_000                                       # F 10:00:30: rows to 09:59:30 are served

    spec = env_spec(data_dir=str(world), lake_dir=str(root), lake_threads=2)
    async with running(MarketEnv, spec, mode="sim", state_dir=tmp_path / "state") as h:
        async def get(path: str, at: int = now):
            r = await h.request("GET", "proxy-datalake.internal", path, now=rs.iso(at))
            raw, ctype = await r.read(), r.headers.get("Content-Type", "")
            body = pa_ipc.open_stream(raw).read_all() if "arrow" in ctype else \
                json.loads(raw) if "json" in ctype else raw
            return r.status, r.headers.get("X-Lake-Through"), body

        async def times(query: str = "", at: int = now) -> list[int]:
            status, through, t = await get("/v2/data?dataset=trades&coins=AAA&format=arrow" + query, at)
            assert status == 200 and through == str(at - D), query
            return t.column("time").to_pylist()

        status, through, body = await get("/v2/datasets")
        trades, universe = body["datasets"]["trades"], body["datasets"]["universe"]
        assert status == 200 and through == str(now - D) == str(trades["through"])
        assert trades["last_day"] == "2026-05-30" and universe["through"] == F0     # its last complete day's end
        everything = [t for d, t in aaa if t + D <= now]
        assert await times() == await times(f"&end={rs.F}") == everything != []     # no end, or end today: to through
        day30, gap_end = rs.ms("2026-05-30"), 10 * H + 5 * M + 500                  # (the trade after the gap)
        assert await times(f"&start=2026-05-30T10:00:00Z&end={day30 + 20 * H}") == \
            [day30 + s for s in (10 * H, gap_end, 13 * H + 37 * M, 20 * H)]                       # a time, ms: both in
        assert await times(f"&start={day30 + 10 * H + 1}&end=2026-05-30") == \
            [day30 + s for s in (gap_end, 13 * H + 37 * M, 20 * H, DAY - 1)]                       # ms, a whole day
        assert await times(f"&start={now - D + 1}", F0 + 13 * H + 40 * M) == \
            [F0 + s for s in (10 * H, gap_end, 13 * H + 37 * M)]        # from the last through on
        status, through, t = await get("/v2/data?dataset=klines_1h&coins=CCC&format=arrow", day30 + 14 * H + D)
        assert t.column("open_time").to_pylist() == [day30 + 13 * H + 37 * M]        # opened off the grid, closed 14:00
        for query in ("dataset=universe&start=2026-05-30T00:00:00Z", "dataset=trades&start=2026-05-31T10:00Z",
                      "dataset=trades&coins=DDD"):                   # DDD's first trade, 10:00, is served at 10:01
            status, through, body = await get(f"/v2/data?{query}")
            assert status == 400 and "error" in body and through == str(F0 if "universe" in query else now - D), query
        for path in ("/v1/datasets", "/v1/files?dataset=trades&coin=AAA", "/"):
            status, through, _ = await get(path)
            assert status == 200 and through is None, path
        for name in (rs.F, "2026-02-30", "2026-05-2%D9%A9"):         # a day's file once complete; no date: absent
            assert (await get(f"/v1/files/trades/AAA/{name}.csv.gz"))[0] == 404, name


def test_today_s_table_takes_the_columns_a_later_scan_asks_for_even_if_the_day_is_dropped_meanwhile(tmp_path,
                                                                                                     monkeypatch):
    root = rs.write(tmp_path / "store")
    now = F0 + 13 * H + 40 * M

    def rows(s: LakeStore, columns, coins=None) -> list[dict]:
        schema, batches = s.scan("trades", coins, None, None, columns, now)
        return pa.Table.from_batches(list(batches), schema=schema).to_pylist()

    store = LakeStore(root)
    rows(store, ["time"], ["AAA"])
    assert store._partial["trades"][rs.F].column_names == ["coin", "time"]
    assert rows(store, None) == rows(LakeStore(root), None)          # every column: the others are read and added
    assert store._partial["trades"][rs.F].num_columns == 1 + len(st.SPECS["trades"]["fields"])
    # while a scan reads the columns it lacks, a scan at F+1 00:01 (F complete) drops F's table: the first scan
    # replies from the table it found and the columns it read, and holds them again
    store, want = LakeStore(root), rows(LakeStore(root), ["time", "px"])
    rows(store, ["time"])
    read = st.pq.read_table

    def read_while_dropped(*args, **kwargs):
        out = read(*args, **kwargs)
        store._drop_complete("trades", F0 + DAY + D)
        return out

    monkeypatch.setattr(st.pq, "read_table", read_while_dropped)
    assert rows(store, ["time", "px"]) == want
    assert store._partial["trades"][rs.F].column_names == ["coin", "time", "px"]


def test_a_catalog_answers_from_its_frontier_and_a_file_with_rows_outside_its_day_is_refused(tmp_path):
    root = rs.write(tmp_path / "store")
    store, now = LakeStore(root), F0 + 10 * H + 30_000               # F 10:00:30
    assert store.catalog_at(F0 - 1)["end"] == rs.F and store.catalog_at(F0)["end"] == "2026-06-02"
    assert scanned(store, "trades", now, start=rs.F) == [(c, t) for d, c, t in rs.rows(root, "trades")
                                                         if d == rs.F and t + D <= now] != []
    # what the extension's catalog knows of later days stays hidden: EEE trades again on 06-01, DDD from F 10:00
    assert {c["coin"]: c["last_day"] for c in store.coins("trades", now)["coins"]}["EEE"] == "2026-05-29"
    assert "DDD" not in store.describe(now)["datasets"]["trades"]["coins"]
    assert "DDD" in store.describe(now + 30_000)["datasets"]["trades"]["coins"]

    path = st.day_path(root, "funding", "2026-05-29")
    good = pq.read_table(path)
    coins = json.loads(good.schema.metadata[b"ow.coins"])
    day = (good.column("coin").combine_chunks(), {n: good.column(n).combine_chunks() for n in good.column_names[1:]},
           {f.name: st.scale_of(f) for f in good.schema}, coins)
    st.write_day(tmp_path / "x.parquet", "funding", "2026-05-29", *day)          # rows of its own day: written
    with pytest.raises(ValueError):
        st.write_day(tmp_path / "x.parquet", "funding", "2026-05-28", *day)      # the day before them: refused
    coins["AAA"][2] = rs.ms("2026-05-30")                            # a file written another way: AAA's footer says
    pq.write_table(good.replace_schema_metadata({**good.schema.metadata, b"ow.coins": json.dumps(coins)}), path)
    with pytest.raises(LakeError) as e:                              # it has a row of the next day
        LakeStore(root).scan("funding", None, "2026-05-29", "2026-05-29", None, rs.ms("2026-06-03"))
    assert e.value.status == 500
