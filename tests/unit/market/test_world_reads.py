"""The world's reads of the frozen API series and the 1m candles (hl_info.World): kept as raw lines with their times
and parsed only where asked, they answer what filtering every row would, and the same with caches of one entry, where
every read pushes the last one out."""
import pytest

from hl_support import D24, H, M, write_world

import hl_info
import hl_store as store
from hl_info import DAY, Info, World

COINS = ("AAA", "BBB")


def bar(coin: str, t: int, iv: str, step: int, k: int) -> dict:
    o = 100 + (k * 7 + len(coin)) % 13
    return {"t": t, "T": t + step - 1, "s": coin, "i": iv, "o": f"{o}.0", "c": f"{o + 1}.5", "h": f"{o + 3}.0",
            "l": f"{o - 2}.25", "v": f"{k % 5}.5", "n": k % 4 + 1}


@pytest.fixture
def world(tmp_path):
    """Funding for two days before the span; frozen 1h bars from 06-10 and 1d bars from 06-01, to the span's end; 1m
    rows over the lookback day and the span."""
    funding = [(c, D24 - DAY + k * H + 48, f"0.0000{k % 9 + 1}") for c in COINS for k in range(48)]
    root = write_world(tmp_path, funding=funding)
    for name, iv, step, start in (("candles_1h", "1h", H, D24 - 14 * DAY), ("candles_1d", "1d", DAY, D24 - 23 * DAY)):
        with store.PackWriter(root / "api" / name) as w:
            for c in COINS:
                rows = [bar(c, t, iv, step, k) for k, t in enumerate(range(start, D24 + DAY, step))]
                w.add(c, rows, [r["t"] for r in rows])
    for d in (D24 - DAY, D24):
        with store.PackWriter(root / "candles_1m" / hl_info.day_of(d)) as w:
            for c in COINS:
                rows = [{**bar(c, t, "1m", M, k), "_np": k % 4} for k, t in enumerate(range(d, d + DAY, M))]
                w.add(c, rows, [r["t"] for r in rows])
    return root


def every_row(root, stem: str, coin: str) -> list[dict]:
    return store.Pack(root / stem, cache=0).rows(coin)


def test_the_series_and_minutes_answer_the_rows_asked_for_through_eviction(world, monkeypatch):
    monkeypatch.setattr(hl_info, "SERIES_CACHE", 1)
    monkeypatch.setattr(hl_info, "FUNDING_PAGE", 5)
    w = World(world, cache=1)
    info = Info(w)
    for a, b in ((0, D24), (D24 - 3 * H, D24 - H + 48), (D24 + DAY, D24 + 2 * DAY), (D24 - 2 * H + 48, D24 - 2 * H + 48)):
        for c in COINS + ("NOPE",):                      # coin after coin: each read pushes the last one out
            rows = every_row(world, "api/funding", c) if c != "NOPE" else []
            assert w.funding(c, a, b) == [r for r in rows if a <= r["time"] <= b]
            got = info.answer({"type": "fundingHistory", "coin": c, "startTime": a, "endTime": b}, D24 + 9 * H)[1]
            assert got == [r for r in rows if a <= r["time"] <= min(b, D24 + 9 * H)][:5]
    for c in COINS:
        assert w.frozen_first("candles_1d", c) == D24 - 23 * DAY and w.frozen_first("candles_4h", c) is None
        for a, b in ((D24 - 90 * M, D24 + 30 * M), (D24 - DAY, D24 + DAY), (D24 + 5 * H, D24 + 5 * H)):
            rows = every_row(world, "candles_1m/20260623", c) + every_row(world, "candles_1m/20260624", c)
            assert w.minutes(c, a, b) == [r for r in rows if a <= r["t"] < b]


def test_candle_snapshots_are_the_same_with_any_cache(world, monkeypatch):
    big = Info(World(world))
    monkeypatch.setattr(hl_info, "SERIES_CACHE", 1)
    small = Info(World(world, cache=1))
    now = D24 + 13 * H + 17 * M + 4321
    n = 0
    for iv in ("1m", "15m", "1h", "2h", "4h", "1d", "3d", "1w"):
        for start in (0, D24 - 20 * DAY, D24 - DAY - 7 * M, D24 + 5 * H):
            for c in COINS:
                body = {"type": "candleSnapshot", "req": {"coin": c, "interval": iv, "startTime": start}}
                want = big.answer(body, now)
                assert small.answer(body, now) == want
                n += len(want[1])
    assert n > 1000
