"""The program's bars (bars.py) built through its lake reader from made-up contexts rows: the minute's price is the mid
or else the mark; an hourly or daily close is the last recorded price, a missing hour repeats it; a coin's bars cover
its listed span only; no row of a day at or after the market's end is read; a day that completes in the lake during
the build changes neither the requests nor the bars."""
import io
import json

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import bars
import fake_services
import lake as L

SUN, MON, TUE = "2026-01-04", "2026-01-05", "2026-01-06"


def at(day, hhmm):
    return L.ms(pd.Timestamp(f"{day} {hhmm}", tz="UTC"))


# (time, day_ntl_vlm, mark, mid); None: an empty field
ROWS = [
    (at(SUN, "00:00"), 100, 10.1, 10),
    (at(SUN, "00:30"), 110, 12, None),                  # no mid: price = mark 12
    (at(SUN, "00:59"), 120, 11.2, 11),
    # 01:00-01:59 has no rows: a missing hour
    (at(SUN, "02:10"), 130, 9.1, 9),
    (at(SUN, "02:15"), 140, 14, 0),                     # mid 0: price = mark 14
    (at(SUN, "23:59"), 500, 13, 13),                    # the day's last row
    (at(MON, "00:00"), 600, 20, 20),
    (at(MON, "12:00"), 700, 21, 21),
    (at(MON, "23:30"), 900, 22, 22),
    (at(TUE, "00:00"), 99999, 1000, 1000),              # at the market's end: huge values
    (at(TUE, "10:00"), 99999, 1100, 1100),
]
# a coin listed on Sunday at 00:30 and delisted at 01:20: before, a mark with no mid and no volume; after, a frozen
# mark with no mid and no volume
DEAD = [
    (at(SUN, "00:00"), 0, 4, 0),
    (at(SUN, "00:01"), 0, 4, 0),
    (at(SUN, "00:30"), 50, 5.1, 5),                     # the first minute with a mid
    (at(SUN, "01:10"), 60, 6, 0),                       # no mid inside the span: price = mark 6
    (at(SUN, "01:20"), 70, 5.5, 5.5),                   # the last minute with a mid
    (at(SUN, "01:21"), 0, 5.45, 0),
    (at(SUN, "05:00"), 0, 5.45, 0),
    (at(MON, "03:00"), 0, 5.45, 0),
    (at(TUE, "00:00"), 0, 5.45, 0),
]
DATA = {"AAA": ROWS, "DEAD": DEAD}


class Reply:
    def __init__(self, body: bytes):
        self.body, self.status_code = body, 200

    def json(self):
        return json.loads(self.body)

    def iter_content(self, n):
        for i in range(0, len(self.body), n):
            yield self.body[i:i + n]

    def raise_for_status(self):
        pass

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


def fake_get(self, url, params=None, stream=False):
    path = url.split("://", 1)[1].split("/", 1)[1]
    if path == "v1/coins":
        return Reply(json.dumps({"coins": [{"coin": c, "first_day": SUN, "last_day": TUE} for c in DATA]}).encode())
    if path == "v2/datasets":
        return Reply(json.dumps({"datasets": {"contexts": {"last_day": TUE}}}).encode())
    lo, hi = L.ms(params["start"]), L.ms(params["end"]) + 86_400_000
    names = params["coins"].split(",") if "coins" in params else sorted(DATA)
    rows = [(c, *r) for c in names for r in DATA[c] if lo <= r[0] < hi]
    cols = dict(zip(["coin", "time", "day_ntl_vlm", "mark_px", "mid_px"], zip(*rows)))
    types = {"coin": pa.string(), "time": pa.int64()}
    table = pa.table({k: pa.array(cols[k], types.get(k, pa.float64())) for k in ["coin", *params["columns"].split(",")]})
    buf = io.BytesIO()
    pq.write_table(table, buf)
    return Reply(buf.getvalue())


@pytest.fixture(scope="module")
def market(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("bars")
    mp = pytest.MonkeyPatch()
    mp.setattr(L.Lake, "_get", fake_get)
    mp.setattr(L, "CACHE", str(tmp / "lake"))
    bars._LAKES.clear()
    try:
        yield bars.build(SUN, TUE, str(tmp / "tables"), jobs=1, log=lambda *a: None)
    finally:
        mp.undo()
        bars._LAKES.clear()


def test_closes_volume_and_nothing_at_or_after_end(market):
    sun = pd.Timestamp(SUN, tz="UTC")
    h = market.h1.c["AAA"]
    assert len(h) == 48 and h.index[0] == sun and list(market.d1.c.index) == [sun, sun + pd.Timedelta("1D")]
    assert h.loc[sun] == 11                                             # the hour's last price
    assert h.loc[sun + pd.Timedelta("1h")] == 11                        # a missing hour repeats the close
    assert h.loc[sun + pd.Timedelta("2h")] == 14                        # mid 0 falls back to the mark
    assert market.d1.c["AAA"].tolist() == [13, 22]
    assert market.d1.ntl["AAA"].tolist() == [500, 900]                  # the volume at the day's last row
    assert market.h1.c.max().max() < 1000 and market.d1.ntl.max().max() < 99999
    assert market.h1.c.index.max() < pd.Timestamp(TUE, tz="UTC")


def test_bars_cover_the_listed_span_only(market):
    sun = pd.Timestamp(SUN, tz="UTC")
    c = market.h1.c["DEAD"]
    assert c.loc[sun] == 5                                              # the leading marks (4) are not read
    assert c.loc[sun + pd.Timedelta("1h")] == 5.5                       # no mid inside the span: the mark, then 5.5
    assert c.loc[sun + pd.Timedelta("2h"):].isna().all()                # nothing after the delisting hour
    assert market.d1.c["DEAD"].tolist()[0] == 5.5 and np.isnan(market.d1.c["DEAD"].tolist()[1])
    assert market.d1.ntl.loc[sun, "DEAD"] == 70                         # the last traded minute's volume


def test_a_day_that_completes_during_the_build_costs_no_second_fetch(tmp_path, monkeypatch):
    """An entry at 00:00 builds while the lake completes the day before, at 00:01: the coins are parsed from the files
    the build fetched, one request a month, whichever last day the lake gives by then."""
    built = {}
    for seconds in (0, 40):                                             # what each data request takes
        world = fake_services.World(coins=4, days=60)
        world.now = pd.Timestamp("2030-02-20T00:00Z")
        before = world.last_day()

        def get(self, url, params=None, stream=False, world=world, seconds=seconds):
            reply = world.lake_get(url, params, stream)
            world.now += pd.Timedelta(seconds=seconds if url.endswith("/v2/data") else 0)
            return reply

        monkeypatch.setattr(L.Lake, "_get", get)
        monkeypatch.setattr(L, "CACHE", str(tmp_path / f"lake-{seconds}"))
        bars._LAKES.clear()
        m = bars.build("2030-01-05", "2030-02-19", str(tmp_path / f"tables-{seconds}"), jobs=1, log=lambda *a: None)
        assert (world.last_day() > before) == (seconds > 0)
        built[seconds] = (m, [r for r in world.lake_requests if r["path"] == "v2/data"])
    bars._LAKES.clear()
    (a, asked), (b, asked_late) = built[0], built[40]
    assert asked == asked_late and [r["start"] for r in asked] == ["2030-01-01", "2030-02-01"]
    assert a.h1.c.equals(b.h1.c) and a.d1.c.equals(b.d1.c) and a.d1.ntl.equals(b.d1.ntl)
