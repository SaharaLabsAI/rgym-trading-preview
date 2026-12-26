"""The program's lake reader (lake.py) against an in-memory lake behind its one HTTP method: one data API request
per month for many coins, the month files kept and read again from disk, the month still filling fetched again once
the lake has a later day, a coin without rows remembered; every request names the contexts dataset and its four
columns."""
import io
import json
import os

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

import lake as L

H = 3_600_000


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


class FakeLake:
    """Contexts of a few coins: one made-up row an hour inside each coin's span, visible to the lake's `last` day."""

    def __init__(self, spans: dict[str, tuple[str, str]], last: str, holes: tuple[tuple[str, str], ...] = ()):
        self.spans, self.last, self.holes, self.requests = spans, last, set(holes), []

    def rows(self, coin: str, first: str, end: str) -> list[dict]:
        a = max(first, self.spans[coin][0])
        z = min(end, self.spans[coin][1], self.last)
        out = []
        for d in pd.date_range(a, z, freq="1D") if a <= z else []:
            if (coin, d.strftime("%Y-%m")) in self.holes:
                continue
            for h in range(24):
                t = L.ms(d) + h * H
                out.append({"coin": coin, "time": t, "day_ntl_vlm": 1e6 + h, "mark_px": t / 1e9, "mid_px": t / 1e9 + 0.5,
                            "open_interest": 7.0})
        return out

    def get(self, url, params=None, stream=False):
        path = url.split("://", 1)[1].split("/", 1)[1]
        if path == "v1/coins":
            assert params == {"dataset": "contexts"}
            coins = [{"coin": c, "first_day": a, "last_day": min(z, self.last)} for c, (a, z) in self.spans.items()
                     if a <= self.last]
            return Reply(json.dumps({"coins": coins}).encode())
        if path == "v2/datasets":
            return Reply(json.dumps({"datasets": {"contexts": {"last_day": self.last}}}).encode())
        assert path == "v2/data" and stream, path
        self.requests.append(dict(params))
        coins = params["coins"].split(",") if "coins" in params else sorted(self.spans)
        rows = [r for c in coins for r in self.rows(c, params["start"], params["end"])]
        rows.sort(key=lambda r: (L.day(pd.Timestamp(r["time"], unit="ms")), r["coin"], r["time"]))
        cols = ["coin", *params["columns"].split(",")]
        table = pa.table({c: [r[c] for r in rows] for c in cols}) if rows else \
            pa.table({c: pa.array([], pa.string() if c == "coin" else pa.float64()) for c in cols})
        buf = io.BytesIO()
        pq.write_table(table, buf)
        return Reply(buf.getvalue())


def reader(fake: FakeLake, cache) -> L.Lake:
    lake = L.Lake(base="http://lake", cache=str(cache), log=lambda *a: None)
    lake._get = fake.get
    return lake


def ts(s: str):
    return pd.Timestamp(s, tz="UTC")


def test_one_request_a_month_for_every_coin_then_the_kept_files(tmp_path):
    fake = FakeLake({"AAA": ("2026-04-01", "2026-06-10"), "BBB": ("2026-05-15", "2026-06-10"),
                     "CCC": ("2026-04-01", "2026-04-20")}, last="2026-06-10")
    lake = reader(fake, tmp_path)
    lake.fetch(["AAA", "BBB", "CCC"], ts("2026-04-01"), ts("2026-06-11"))
    assert sorted((r["start"], r["end"], "coins" in r) for r in fake.requests) == [
        ("2026-04-01", "2026-04-30", False), ("2026-05-01", "2026-05-31", False), ("2026-06-01", "2026-06-10", False)]
    assert {(r["dataset"], r["columns"]) for r in fake.requests} == {("contexts", "time,day_ntl_vlm,mark_px,mid_px")}
    for coin in ("AAA", "BBB", "CCC"):
        want = pd.DataFrame(fake.rows(coin, "2026-04-01", "2026-06-10"))[L.COLUMNS]
        got = lake.frames(coin, L.COLUMNS, ts("2026-04-01"), ts("2026-06-11"))
        pd.testing.assert_frame_equal(got, want, check_dtype=False)
    assert sorted(os.listdir(tmp_path / "contexts" / "AAA")) == ["2026-04.parquet", "2026-05.parquet",
                                                                   "2026-06.to-2026-06-10.parquet"]
    again = reader(fake, tmp_path)
    n = sum(len(again.frames(c, ["time"], ts("2026-05-01"), ts("2026-06-01"))) for c in ("AAA", "BBB"))
    assert len(fake.requests) == 3 and n == 31 * 24 + 17 * 24                 # from disk, clipped to the span


def test_a_few_coins_are_asked_for_by_name(tmp_path):
    fake = FakeLake({c: ("2026-05-01", "2026-05-31") for c in "ABCDEFGH"}, last="2026-06-10")
    lake = reader(fake, tmp_path)
    lake.fetch(["B", "D"], ts("2026-05-01"), ts("2026-06-01"))
    assert fake.requests[-1]["coins"] == "B,D"
    lake.fetch(["A", "B", "C", "D", "E"], ts("2026-05-01"), ts("2026-06-01"))
    assert fake.requests[-1]["coins"] == "A,C,E"                              # the missing three of eight
    lake.fetch(list("ABCDEFGH"), ts("2026-05-01"), ts("2026-06-01"))
    assert "coins" not in fake.requests[-1] or fake.requests[-1]["coins"] == "F,G,H"
    assert len(fake.requests) == 3


def test_the_month_still_filling_is_fetched_again_once_the_lake_has_a_later_day(tmp_path):
    fake = FakeLake({"AAA": ("2026-05-01", "2026-12-31")}, last="2026-06-10")
    assert len(reader(fake, tmp_path).frames("AAA", ["time"], ts("2026-05-01"), ts("2026-07-01"))) == 41 * 24
    fake.last = "2026-06-11"
    assert len(reader(fake, tmp_path).frames("AAA", ["time"], ts("2026-05-01"), ts("2026-07-01"))) == 42 * 24
    assert sorted(r["start"] for r in fake.requests) == ["2026-05-01", "2026-06-01", "2026-06-01"]   # May kept
    assert sorted(os.listdir(tmp_path / "contexts" / "AAA")) == ["2026-05.parquet", "2026-06.to-2026-06-11.parquet"]
    fake.last = "2026-07-02"                                                  # June closed
    reader(fake, tmp_path).frames("AAA", ["time"], ts("2026-06-01"), ts("2026-07-01"))
    assert sorted(os.listdir(tmp_path / "contexts" / "AAA")) == ["2026-05.parquet", "2026-06.parquet"]


def test_a_coin_without_rows_in_a_month_is_not_asked_for_again(tmp_path):
    fake = FakeLake({"AAA": ("2026-05-01", "2026-06-10"), "BBB": ("2026-05-01", "2026-06-10")}, last="2026-06-10",
                    holes=(("BBB", "2026-05"),))
    lake = reader(fake, tmp_path)
    lake.fetch(["AAA", "BBB"], ts("2026-05-01"), ts("2026-06-01"))
    assert len(fake.requests) == 1
    assert lake.frames("BBB", ["time"], ts("2026-05-01"), ts("2026-06-01")) is None
    assert len(fake.requests) == 1
    day = lake.frames("AAA", ["time", "mark_px"], ts("2026-05-10"), ts("2026-05-12"))
    assert len(day) == 48 and day.time.min() == L.ms("2026-05-10")
