"""Open file descriptors of the market service's readers stay bounded: a program that reads several thousand lake
files in one run must not end the service with "Too many open files", which would take the info API and the paper
exchange with it. A lake of 80 coins, each a daily dataset split into six month parts, with two extensions, written
by hl_lake's own writers, is read file by file under a low RLIMIT_NOFILE; so is a market world's every pack through
hl_info.World with a small pack bound. No network."""
import json
import os
import resource
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

import pytest

import hl_info
import hl_lake
from hl_lake import Lake

COINS = [f"C{i:03d}" for i in range(80)]                  # more than Lake's 64 cached bundles
MONTHS = ["2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06"]
EXTS = ["2026-07-01", "2026-07-03"]                       # frontiers; each adds two days
FREE = 24                                                 # descriptors left free under the lowered limit


def _fds() -> set[int]:
    d = "/proc/self/fd" if Path("/proc/self/fd").is_dir() else "/dev/fd"
    return {int(x) for x in os.listdir(d)}


@contextmanager
def few_descriptors(free: int = FREE):
    """RLIMIT_NOFILE lowered so that only `free` more descriptors can be opened, restored afterwards."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    taken, n, left = _fds(), 0, free
    while left:
        left -= n not in taken
        n += 1
    resource.setrlimit(resource.RLIMIT_NOFILE, (n, hard))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


def _rows(coin: str, day: str) -> bytes:
    return f"time,coin,funding\n{day}T00:00:00Z,{coin},0.0000125\n".encode()


def _catalog(name: str, last: str, **extra) -> dict:
    coins = {c: ["2026-01-01", last] for c in COINS}
    return {"format": hl_lake.LAKE_FORMAT, "name": name, "datasets": {"contexts": {"coins": coins}}, **extra}


@pytest.fixture(scope="module")
def lake(tmp_path_factory) -> tuple[Path, list[tuple[str, str]]]:
    """(root, [(coin, period)]): month parts of the base (days 01 and 15 of each month), then two extensions' packs."""
    root = tmp_path_factory.mktemp("lake-handles")
    files = []
    for c in COINS:
        with hl_lake.MonthWriter(root / "contexts" / c) as w:
            for m in MONTHS:
                for d in ("01", "15"):
                    w.add(f"{m}-{d}", _rows(c, f"{m}-{d}"), 1, 0, 0)
                    files.append((c, f"{m}-{d}"))
    (root / "lake.json").write_text(json.dumps(_catalog("base", "2026-06-30")))
    for f in EXTS:
        days = [(date.fromisoformat(f) + timedelta(k)).isoformat() for k in (0, 1)]
        with hl_lake.PackWriter(root / "ext" / f / "contexts", "contexts", f) as w:
            for c in COINS:
                for d in days:
                    w.add(c, d, _rows(c, d), 1, 0, 0)
                    files.append((c, d))
        cat = _catalog(f"m-{f}", days[-1], valid_from=hl_lake.ms_iso(hl_lake.visible_from(f)),
                       end=(date.fromisoformat(days[-1]) + timedelta(1)).isoformat())
        (root / "ext" / f / "lake.json").write_text(json.dumps(cat))
    return root, files


def test_every_lake_file_reads_under_a_low_descriptor_limit(lake):
    root, files = lake
    now = hl_lake.day_ms(date(2026, 8, 1))
    lk = Lake(root)
    with few_descriptors():
        got = {(c, p): lk.read("contexts", c, p, now) for c, p in files}       # through the cache of 64 bundles
        listed = sum(len(lk.files("contexts", c, None, None, now, "u")["files"]) for c in COINS)
        for c in COINS:                                                      # the unfiltered path: views
            v = lk.view("contexts", c)
            assert all(v.read(p) for p in v.periods)
    assert all(x is not None and x[0] == hl_lake.gz(_rows(c, p)) for (c, p), x in got.items())
    assert listed == len(files) == len(COINS) * (len(MONTHS) * 2 + 2 * len(EXTS))


def test_a_lake_holds_no_descriptor_between_reads(lake):
    root, files = lake
    before = _fds()
    lk = Lake(root)
    now = hl_lake.day_ms(date(2026, 8, 1))
    for c, p in reversed(files):                                             # ends on the base's month parts
        assert lk.read("contexts", c, p, now) is not None
    assert len(lk._bundles) == 64
    assert len(_fds() - before) <= 1                                         # listing /dev/fd itself, at most


def test_a_world_keeps_at_most_its_pack_bound_open(tmp_path, monkeypatch):
    """hl_info.World closes the least recent pack's file past OPEN_PACKS: 30 day packs read with a bound of 4."""
    import hl_store as store
    w = tmp_path / "world"
    span = [date(2026, 6, 1) + timedelta(k) for k in range(30)]
    for d in span:
        with store.PackWriter(w / "mids" / d.strftime("%Y%m%d")) as pw:
            pw.add("00", [{"coin": "AAA", "time": [hl_lake.day_ms(d)], "mid": ["1.0"]}], span=(0, 0))
    (w / "build.json").write_text(json.dumps({"span": {"start": "2026-06-01T00:00:00Z", "end": "2026-07-01T00:00:00Z",
                                                       "lookback_start": "2026-06-01T00:00:00Z"}}))
    (w / "meta.json").write_text(json.dumps({"universe": [{"name": "AAA", "szDecimals": 1, "maxLeverage": 3}]}))
    (w / "coins.json").write_text("{}")
    monkeypatch.setattr(hl_info, "OPEN_PACKS", 4)
    world = hl_info.World(w, cache=0)
    before = _fds()
    with few_descriptors(8):
        for d in span:
            assert world.mids(hl_lake.day_ms(d) + 1) == {"AAA": "1.0"}
    assert len(_fds() - before) <= 4 + 1
