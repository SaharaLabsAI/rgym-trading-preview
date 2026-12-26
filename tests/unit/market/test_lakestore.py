"""The lake store (envs/hyperliquid-market/hl_lakestore.py) on a committed store of made-up rows
(tests/fixtures/market/lake_store_tiny/two_catalogs). That store was converted once from the small `ow-hl-lake-1` lake
that make_lake below writes with hl_lake's writers: a base to 05-31 with universe, a daily dataset and a monthly one,
and an extension pack to 06-03. The store answers as the old-format Lake does on that lake, cuts and prunes its scans,
keeps every decimal exactly, summarises a hand-made hour, and refuses a changed catalog."""
import csv
import gzip
import io
import json
import shutil
from datetime import datetime, timezone
from decimal import Decimal

import pyarrow.parquet as pq
import pytest

from hl_support import LAKE_STORES

import hl_lake
import hl_lakestore
from hl_lake import Lake, visible_from
from hl_lakestore import LakeStore, check_extends

H, M, DAY = 3_600_000, 60_000, 86_400_000
F = "2026-05-31"                                                       # the extension's frontier
BASE_DAYS = ["2026-05-28", "2026-05-29", "2026-05-30"]
EXT_DAYS = ["2026-05-31", "2026-06-01", "2026-06-02"]
SPAN = {"AAA": ("2026-05-28", "2026-06-02"), "BBB": ("2026-05-28", "2026-05-29"), "CCC": ("2026-06-01", "2026-06-02")}


def ms(d: str) -> int:
    return int(datetime.fromisoformat(d).replace(tzinfo=timezone.utc).timestamp() * 1000)


def coins_on(day: str) -> list[str]:
    return [c for c, (a, b) in SPAN.items() if a <= day <= b]


def ctx_lines(day: str, coin: str) -> list[str]:
    """Minute rows: hours 0, 10 and 23, three minutes each; AAA's 05-28 10:00 hour is the hand-made one."""
    lo, out = ms(day), []
    for h in (0, 10, 23):
        for m in range(3):
            t = lo + h * H + m * M
            i = (h + m) % 7
            oi = "33848501.0999999992" if (coin, day, h, m) == ("BBB", "2026-05-29", 0, 1) else f"{100 + i}.50"
            if (coin, day, h, m) == ("BBB", "2026-05-29", 0, 2):       # beside the long value, which makes its column
                oi = "506.77"                                         # floats: a scan must give exactly this float
            mid = f"{10 + i}.25"
            fund, last_oi = "0.0000125", oi
            if (coin, day, h) == ("AAA", "2026-05-28", 10):            # the hand-made hour
                mid = ("10.0", "12.5", "")[m]
                fund = ("0.00001", "0.00002", "")[m]
                last_oi = ("101", "", "")[m]
            out.append(f"{t},{fund},{last_oi},10.0,1354234082.0355613,-0.0001,10.1,10.10,{mid},"
                       f"{'' if m == 2 else '9.9'},10.3")
    return out


def fund_lines(day: str) -> list[str]:
    return [f"{ms(day) + h * H + 78},0.0000125,-0.00{h}" for h in (1, 9, 17)]


def body(ds: str, lines: list[str]) -> bytes:
    return hl_lake.header(ds) + "".join(x + "\n" for x in lines).encode()


def times(lines: list[str]) -> tuple:
    return (int(lines[0].split(",")[0]), int(lines[-1].split(",")[0])) if lines else (None, None)


def uni_lines(day: str) -> list[str]:
    return [f"{c},{SPAN[c][0]},,{ms('2026-05-30') if c == 'BBB' and day >= '2026-05-30' else ''},"
            f"{'last_activity' if c == 'BBB' and day >= '2026-05-30' else ''},2,10" for c in SPAN if SPAN[c][0] <= day]


def make_lake(root):
    for coin in ("AAA", "BBB"):
        with hl_lake.MonthWriter(root / "contexts" / coin) as w:
            for d in BASE_DAYS:
                if coin in coins_on(d):
                    x = ctx_lines(d, coin)
                    w.add(d, body("contexts", x), len(x), *times(x))
        with hl_lake.BundleWriter(root / "funding" / coin) as w:      # the partial month, then the window's days
            days = [d for d in BASE_DAYS if coin in coins_on(d)]
            allx = [r for d in days for r in fund_lines(d)]
            w.add("2026-05", body("funding", allx), len(allx), *times(allx))
            for d in days:
                w.add(d, body("funding", fund_lines(d)), 3, *times(fund_lines(d)))
    with hl_lake.BundleWriter(root / "universe" / "all") as w:
        for d in BASE_DAYS:
            w.add(d, body("universe", uni_lines(d)), len(uni_lines(d)), None, None)
    ext = root / "ext" / F
    with hl_lake.PackWriter(ext / "contexts", "contexts", F) as w:
        for coin in ("AAA", "CCC"):
            for d in EXT_DAYS:
                if coin in coins_on(d):
                    x = ctx_lines(d, coin)
                    w.add(coin, d, body("contexts", x), len(x), *times(x))
    with hl_lake.PackWriter(ext / "funding", "funding", F) as w:
        for coin in ("AAA", "CCC"):
            if coin == "AAA":                                         # May becomes complete: base days and new
                allx = [r for d in BASE_DAYS + ["2026-05-31"] for r in fund_lines(d)]
                w.add(coin, "2026-05", body("funding", allx), len(allx), *times(allx))
            for d in EXT_DAYS:
                if coin in coins_on(d):
                    w.add(coin, d, body("funding", fund_lines(d)), 3, *times(fund_lines(d)))
    with hl_lake.PackWriter(ext / "universe", "universe", F) as w:
        for d in EXT_DAYS:
            w.add("all", d, body("universe", uni_lines(d)), len(uni_lines(d)), None, None)

    def cat(last: str) -> dict:
        span = {c: [a, min(b, last)] for c, (a, b) in SPAN.items() if a <= last}
        return {"contexts": {"coins": span, "short_days": [{"day": d, "minutes": 9} for d in BASE_DAYS + EXT_DAYS
                                                           if d <= last]},
                "funding": {"coins": dict(span), "gaps": [["2026-05-29T00:00:00Z", "2026-05-29T01:00:00Z", "test"]],
                            "notes": ["hourly"]},
                "universe": {"coins": {"all": ["2026-05-28", last]}, "notes": ["the coin list"]}}
    (root / "lake.json").write_text(json.dumps({"format": hl_lake.LAKE_FORMAT, "name": "t-base", "gaps": [],
                                                "datasets": cat("2026-05-30")}))
    (ext / "lake.json").write_text(json.dumps({"format": hl_lake.LAKE_FORMAT, "name": "t-ext", "end": "2026-06-03",
                                               "valid_from": hl_lake.ms_iso(visible_from(F)),
                                               "datasets": cat("2026-06-02")}))


@pytest.fixture(scope="module")
def lakes(tmp_path_factory):
    """lake/: the old-format lake, written here; store/: a copy of the committed store, its conversion with four
    rows to a row group (many row groups, so a scan has some to skip)."""
    tmp = tmp_path_factory.mktemp("hl-lakestore")
    make_lake(tmp / "lake")
    shutil.copytree(LAKE_STORES / "two_catalogs", tmp / "store")
    return tmp


NOWS = [ms("2026-05-28"), ms("2026-05-29") + M, ms(F) - 1, ms(F) + DAY + M - 1, ms(F) + DAY + M,
        ms("2026-06-02") + 5 * H, ms("2026-06-03") + M]


def rows_of(data: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(gzip.decompress(data).decode())))


def same_number(old: str, new: str) -> bool:
    """Equal as decimals; a value of more digits than a float carries (17) is served as its nearest float."""
    a, b = Decimal(old), Decimal(new)
    return a == b or (len(a.normalize().as_tuple().digits) > 15 and float(old) == float(new))


def same_values(a: list[list[str]], b: list[list[str]]) -> bool:
    if a[0] != b[0] or len(a) != len(b):
        return False
    return all(u == v or (u and v and u[0] in "-0123456789" and same_number(u, v))
               for x, y in zip(a[1:], b[1:]) for u, v in zip(x, y, strict=True))


def test_datasets_and_coins_equal_the_lakes(lakes):
    old, new = Lake(lakes / "lake"), LakeStore(lakes / "store")
    assert new.datasets(NOWS[0])["datasets"] == {}                    # no complete day yet: no dataset is listed
    for now in NOWS[1:] + [ms("2026-07-02") + H]:
        mine = new.datasets(now)
        extra = {k: mine["datasets"].pop(k) for k in ("contexts_1h", "contexts_1d")}
        assert mine == old.datasets(now), now
        assert extra["contexts_1h"]["first_day"] == old.datasets(now)["datasets"]["contexts"]["first_day"]
        for ds in ("contexts", "funding", "contexts_1h"):
            assert new.coins(ds, now) == old.coins(ds if ds != "contexts_1h" else "contexts", now) | {"dataset": ds}
    assert new.catalog_at(ms(F) - 1)["end"] == F and new.catalog_at(ms(F))["end"] == "2026-06-03"    # its frontier


def test_files_and_read_give_the_lakes_rows(lakes, tmp_path):
    old, new = Lake(lakes / "lake"), LakeStore(lakes / "store", cache_dir=tmp_path / "cache")
    seen = set()
    for now in NOWS[1:]:
        for ds, coins in (("contexts", list(SPAN)), ("funding", list(SPAN)), ("universe", [None])):
            for coin in coins:
                a, b = old.files(ds, coin, None, None, now, "u"), new.files(ds, coin, None, None, now, "u")
                assert [f["period"] for f in a["files"]] == [f["period"] for f in b["files"]], (ds, coin, now)
                for fa, fb in zip(a["files"], b["files"]):
                    assert fa["url"] == fb["url"]
                    assert (fa["rows"], fa["first_time"], fa["last_time"]) == \
                        (fb["rows"], fb["first_time"], fb["last_time"])
                    data, sha = new.read(ds, coin, fb["period"], now)
                    assert sha == fb["sha256"] == hl_lakestore._sha(data) and len(data) == fb["size"]
                    assert same_values(rows_of(old.read(ds, coin, fa["period"], now)[0]), rows_of(data))
                    seen.add((ds, fb["period"]))
                for p in ("2026-05", "2026-05-29", "2026-06-01"):     # unlisted periods are absent, as in the lake
                    assert (old.read(ds, coin, p, now) is None) == (new.read(ds, coin, p, now) is None), (ds, p, now)
    assert ("funding", "2026-05") in seen and ("funding", "2026-06-01") in seen and ("universe", "2026-06-02") in seen
    again = LakeStore(lakes / "store", cache_dir=tmp_path / "cache")  # served from the cache, the same bytes
    assert again.read("funding", "AAA", "2026-05", NOWS[-1]) == new.read("funding", "AAA", "2026-05", NOWS[-1])


def test_scan_cuts_by_time_and_prunes_by_coin(lakes, monkeypatch):
    store = LakeStore(lakes / "store")
    now = ms("2026-05-30") + M - 1                                    # 05-28 and 05-29, and no minute of 05-30
    schema, it = store.scan("contexts", None, None, None, ["time", "mid_px"], now)
    rows = [r for b in it for r in b.to_pylist()]
    assert schema.names == ["coin", "time", "mid_px"] and str(schema.field("mid_px").type) == "double"
    assert rows and max(r["time"] for r in rows) < ms("2026-05-30")
    assert rows == sorted(rows, key=lambda r: (r["time"] // DAY, r["coin"], r["time"]))      # day, coin, time
    now, calls = now + 1, []                                          # 05-29 is complete: read from its file
    real = pq.ParquetFile.read_row_group
    monkeypatch.setattr(pq.ParquetFile, "read_row_group", lambda self, i, **kw: calls.append(i) or real(self, i, **kw))
    _, it = store.scan("contexts", ["BBB"], "2026-05-29", None, None, now)
    got = [r for b in it for r in b.to_pylist()]
    assert {r["coin"] for r in got} == {"BBB"} and len(got) == 9
    assert len(calls) == 3                                            # BBB's row groups only: 3 of the day's 5
    assert next(r for r in got if r["time"] == ms("2026-05-29") + M)["open_interest"] == float("33848501.0999999992")
    assert next(r for r in got if r["time"] == ms("2026-05-29") + 2 * M)["open_interest"] == 506.77    # not ...004
    for bad in (("nope", None, None), ("contexts", ["CCC"], None), ("contexts", None, ["bogus"])):
        with pytest.raises(hl_lake.LakeError) as e:
            store.scan(bad[0], bad[1], None, None, bad[2], now)       # CCC is not listed yet at now
        assert e.value.status == 400


def test_stored_values_equal_the_source_text(lakes):
    t = pq.read_table(lakes / "store" / "contexts" / "2026-05-29.parquet")
    names = [n for n, _, _ in hl_lake.DATASETS["contexts"]["fields"]]
    src = [dict(zip(names, x.split(","))) for c in ("AAA", "BBB") for x in ctx_lines("2026-05-29", c)]
    assert t.num_rows == len(src)
    kinds = set()
    for n in names[1:]:
        f = t.schema.field(n)
        k = hl_lakestore.scale_of(f)
        kinds.add("scaled" if k is not None else str(f.type))
        for v, s in zip(t.column(n).to_pylist(), src):
            if s[n] == "":
                assert v is None
            elif k is not None:
                assert v == Decimal(s[n]).scaleb(k), (n, v, s[n])     # exact integers
            else:
                assert v == float(s[n]), (n, v, s[n])                 # a float column: the text's nearest float
    assert kinds == {"scaled", "double"}                              # no other storage form
    assert str(t.schema.field("open_interest").type) == "double"      # the long value's column
    assert hl_lakestore.scale_of(t.schema.field("funding")) == 7 and hl_lakestore.scale_of(t.schema.field("mid_px")) == 2
    md = pq.read_metadata(lakes / "store" / "contexts" / "2026-05-29.parquet").metadata
    assert json.loads(md[b"ow.coins"])["BBB"] == [9, ms("2026-05-29"), ms("2026-05-29") + 23 * H + 2 * M]


def test_a_float_column_is_served_as_the_shortest_text_and_not_a_number_as_the_lake_writes_it():
    import pyarrow as pa
    got = hl_lakestore.format_column(pa.array([0.1, 1e-05, float("nan"), None, 33848501.1]), "dec", None).to_pylist()
    assert got == ["0.1", "1e-05", "NaN", None, "33848501.1"]


def test_summaries_of_a_hand_made_hour(lakes):
    t = pq.read_table(lakes / "store" / "contexts_1h" / "2026-05-28.parquet")
    row = next(r for r in t.to_pylist() if r["coin"] == "AAA" and r["time"] == ms("2026-05-28") + 10 * H)
    k = {f.name: hl_lakestore.scale_of(f) for f in t.schema}
    val = lambda n: None if row[n] is None else (Decimal(row[n]).scaleb(-k[n]) if k[n] is not None  # noqa: E731
                                                 else Decimal(repr(row[n])))
    assert [val(f"mid_px_{p}") for p in ("open", "high", "low", "close")] == [10, Decimal("12.5"), 10, Decimal("12.5")]
    assert val("open_interest") == 101 and val("impact_bid_px") == Decimal("9.9") and row["minutes"] == 3
    assert row["funding_mean"] == pytest.approx(0.000015) and val("funding") == Decimal("0.00002")
    d = pq.read_table(lakes / "store" / "contexts_1d" / "2026-05-28.parquet").to_pylist()
    assert {(r["coin"], r["minutes"]) for r in d} == {("AAA", 9), ("BBB", 9)} and all(r["time"] == ms("2026-05-28")
                                                                                      for r in d)


def test_catalogs_extend(lakes):
    cats = sorted((lakes / "store" / "catalogs").glob("*.json"))
    prev, new = (json.loads(p.read_text()) for p in cats)
    assert [prev["end"], new["end"], new["previous"], prev["valid_from"]] == [F, "2026-06-03", F, None]
    assert set(prev["datasets"]["contexts"]["files"]) == set(BASE_DAYS) and \
        set(new["datasets"]["contexts"]["files"]) == set(BASE_DAYS + EXT_DAYS)
    check_extends(prev, new)
    bad = json.loads(json.dumps(new))
    bad["datasets"]["contexts"]["files"]["2026-05-29"][1] = "0" * 64
    with pytest.raises(ValueError):
        check_extends(prev, bad)
    late = json.loads(json.dumps(new))
    late["datasets"]["funding"]["files"]["2026-05-01"] = [1, "0" * 64, 1]
    with pytest.raises(ValueError):
        check_extends(prev, late)


def test_a_month_the_catalog_ends_inside_is_listed_by_its_days(lakes):
    """June has two days when the store ends: after June is over they stay daily files, never a "2026-06" of two days."""
    store = LakeStore(lakes / "store")
    got = store.files("funding", "AAA", None, None, ms("2026-07-01") + H, "u")
    assert [f["period"] for f in got["files"]] == ["2026-05", "2026-06-01", "2026-06-02"]
    assert store.read("funding", "AAA", "2026-06", ms("2026-07-01") + H) is None


def test_the_generated_files_kept_on_disk_are_bounded(lakes, tmp_path):
    """A small bound: the oldest generated files leave the folder, and a dropped file is served again with the
    listing's checksum."""
    store = LakeStore(lakes / "store", cache_dir=tmp_path / "cache", cache_max_bytes=600)
    now = NOWS[-1]
    listed = store.files("contexts", "AAA", None, None, now, "u")["files"]
    assert len(listed) == 6
    for f in listed:
        data, sha = store.read("contexts", "AAA", f["period"], now)
        assert sha == f["sha256"] == hl_lakestore._sha(data)
    on_disk = sum(p.stat().st_size for p in (tmp_path / "cache").rglob("*.csv.gz"))
    assert 0 < on_disk <= 600 + max(f["size"] for f in listed)
    data, sha = store.read("contexts", "AAA", listed[0]["period"], now)      # dropped by now: generated again
    assert sha == listed[0]["sha256"] == hl_lakestore._sha(data)
