"""A small lake store for the tests of when a row is served (tests/unit/market/test_lake_rows.py), written straight
with hl_lakestore.write_day: every dataset of the store's spec, four days 2026-05-29 to 06-01, two catalogs, every
value made up. The base ends 05-31 (files of 05-29 and 05-30); the extension's frontier F is 05-31, a month's last
day, and it ends 06-02.

- Rows: each dataset has a few row times a day (SLOTS), at the day's edges too (00:00:00.000, 23:59:59.999, the
  first and last bars); a coin's rows on its first day start at its first moment, and there its first candle of each
  interval opens at that moment, off the interval's grid (as the lake's first candles of a coin do).
- Coins: AAA every day; BBB the base's days; CCC first seen mid-day on 05-30 (13:37), inside the base; DDD first seen
  on F at 09:05, new in the extension; EEE trades on 05-29 and 06-01 only (its last day must not move to 05-30 while
  F runs, though the extension's catalog lists it through 06-01).
- `positioning`: a dataset the extension adds, with days before its frontier (AAA from 05-29; CCC and DDD from F);
  only the extension's catalog has it.
- `contexts_1h` starts after the store's first day, at 05-30 13:00, in both catalogs: no row of it before then (START).
- Gaps (trades and klines): 05-30 10:00-10:05 (no trade between; the trade that ends it is at 10:05:00.500, as the
  lake writes a gap's end to the second) in both catalogs, 06-01 05:00-05:10 in the extension. Short days (contexts
  and its summaries): 05-30, and 06-01 in the extension.

available(ds, t, day) is when a row timed t is served: a minute after its time, or after the end of its interval on
the UTC grid (`positioning` not before the extension's catalog answers); rows(root, ds) reads every row of a dataset
back from the day files, with its day."""
import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

import hl_lakestore as st

H, M, DAY = 3_600_000, 60_000, 86_400_000
D = 60_000                                                          # a row is served this long after it closes
DAYS = ["2026-05-29", "2026-05-30", "2026-05-31", "2026-06-01"]
F = "2026-05-31"
ENDS = {F: None, "2026-06-02": F}                                    # catalog END -> the END before it
FIRST = {"AAA": ("2026-05-29", 0), "BBB": ("2026-05-29", 0), "CCC": ("2026-05-30", 13 * H + 37 * M),
         "DDD": (F, 9 * H + 5 * M), "EEE": ("2026-05-29", 0)}
LAST = {"BBB": "2026-05-30"}
START = {"contexts_1h": ("2026-05-30", 13 * H)}                      # a dataset's first moment, after the first day
SLOTS = {"trades": [0, 30_000, H - 1, 10 * H, 10 * H + 5 * M + 500, 13 * H + 37 * M, 20 * H, DAY - 1],
         "contexts": [0, M, 59 * M, 10 * H, 13 * H + 37 * M, 13 * H + 38 * M, DAY - M],
         "funding": [78, H + 78, 8 * H + 78, 23 * H + 78],
         "positioning": [8 * H, 23 * H],
         "klines_1m": [0, M, 59 * M, 13 * H + 37 * M, DAY - M],
         "klines_5m": [0, 5 * M, 13 * H + 35 * M, DAY - 5 * M],
         "klines_15m": [0, 15 * M, 13 * H + 30 * M, DAY - 15 * M],
         "klines_1h": [0, H, 13 * H, 23 * H],
         "klines_4h": [0, 4 * H, 12 * H, 20 * H],
         "klines_1d": [0],
         "contexts_1h": [0, H, 13 * H, 23 * H],
         "contexts_1d": [0]}
LENGTH = {**st.KLINES, **st.SUMMARIES}                               # a bar's or a summary's length
GAPS = [["2026-05-30T10:00:00Z", "2026-05-30T10:05:00Z", "hole"], ["2026-06-01T05:00:00Z", "2026-06-01T05:10:00Z",
                                                                    "hole"]]
SHORT = [{"day": "2026-05-30", "minutes": 7}, {"day": "2026-06-01", "minutes": 7}]


def ms(day: str) -> int:
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp() * 1000)


def iso(t: int) -> str:
    return datetime.fromtimestamp(t / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def available(ds: str, t: int | None, day: str) -> int:
    """When a row is served (the module docstring); a `universe` day at the day's end + D."""
    if ds == "universe":
        return ms(day) + DAY + D
    at = (t // LENGTH[ds] * LENGTH[ds] + LENGTH[ds] if ds in LENGTH else t) + D
    return max(at, ms(F)) if ds == "positioning" else at


def coins_of(ds: str, day: str) -> list[str]:
    if ds in START and day < START[ds][0]:
        return []
    if ds == "trades":
        coins = [c for c in FIRST if c != "EEE" or day in ("2026-05-29", "2026-06-01")]
    elif ds == "positioning":
        coins = ["AAA"] + (["CCC", "DDD"] if day >= F else [])         # AAA's days before F: back-filled
    else:
        coins = [c for c in FIRST if c != "EEE"]
    return [c for c in coins if FIRST[c][0] <= day <= LAST.get(c, "9999")]


def times_of(ds: str, coin: str, day: str) -> list[int]:
    """A coin's row times of a day: the slots from its first moment (or the dataset's, START) on; a bar or summary
    whose interval holds that moment is kept, a candle's opening at the moment (off the grid), a summary's at its grid
    start."""
    first, start = FIRST[coin]
    lo = start if day == first else 0
    if ds in START and day == START[ds][0]:
        lo = max(lo, START[ds][1])
    if ds not in LENGTH:
        return [ms(day) + s for s in SLOTS[ds] if s >= lo]
    return [ms(day) + (max(s, lo) if ds in st.KLINES else s) for s in SLOTS[ds] if s + LENGTH[ds] > lo]


def _value(f: dict, coin: str, day: str, t: int | None):
    name, typ = f["name"], f["type"]
    if typ == "ms":
        return t if t is not None and name in ("time", "open_time") else None
    if typ == "int":
        return 2 if name == "sz_decimals" else 1
    if typ == "str":
        return {"coin": coin, "first_day": FIRST.get(coin, (day,))[0], "side": "B", "liquidation": "0"}.get(name, "")
    return Decimal("10.25") if name != "funding_rate" else Decimal("0.0000125")


def write(root: Path) -> Path:
    """The store at root (module docstring)."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "store.json").write_text(json.dumps({"format": st.STORE_FORMAT, "name": "t-rows", "datasets": st.SPECS}))
    files: dict[str, dict[str, list]] = {ds: {} for ds in st.SPECS}
    spans: dict[str, dict[str, list[str]]] = {ds: {} for ds in st.SPECS}
    for ds, spec in st.SPECS.items():
        for day in DAYS:
            if ds == "universe":
                listed = [c for c in FIRST if FIRST[c][0] <= day]
                rows = [(c, None) for c in listed]
            else:
                rows = [(c, t) for c in sorted(coins_of(ds, day)) for t in times_of(ds, c, day)]
            if not rows:
                continue
            cols, scales = {}, {}
            for f in spec["fields"]:
                vals = [_value(f, c, day, t) for c, t in rows]
                if f["type"] == "dec":
                    cols[f["name"]], scales[f["name"]], _ = st.encode_values(vals)
                elif f["type"] == "str":
                    cols[f["name"]] = pa.array(vals, pa.string())
                else:
                    cols[f["name"]] = pa.array(vals, pa.int64())
            meta, coin_col = None, None
            if spec["per_coin"]:
                meta = {}
                for c, t in rows:
                    m = meta.setdefault(c, [0, t, t])
                    m[0], m[2] = m[0] + 1, t
                coin_col = st.coin_column([(c, m[0]) for c, m in sorted(meta.items())])
            path = st.day_path(root, ds, day)
            size = st.write_day(path, ds, day, coin_col, cols, scales, meta)
            files[ds][day] = [size, hashlib.sha256(path.read_bytes()).hexdigest(), len(rows)]
            for c in (meta or {"all": None}):
                spans[ds].setdefault(c, [day, day])[1] = day
    (root / "catalogs").mkdir()
    for end, prev in ENDS.items():
        dsets = {}
        for ds in st.SPECS:
            if ds == "positioning" and end <= F:
                continue                                             # the extension adds it
            coins = {c: [a, max(d for d in files[ds] if d < end and (c == "all" or _has(root, ds, d, c)))]
                     for c, (a, _) in spans[ds].items() if a < end}
            timed = ds == "trades" or ds.startswith("klines_")
            noted = ds in ("trades", "positioning", "universe")
            dsets[ds] = {"coins": coins, "notes": [f"about {ds}"] if noted else [],
                         "short_days": [s for s in SHORT if s["day"] < end] if ds.startswith("contexts") else [],
                         "gaps": [g for g in GAPS if g[1] < end] if timed else [],
                         "files": {d: e for d, e in files[ds].items() if d < end}}
        cat = {"format": st.CATALOG_FORMAT, "store": "t-rows", "end": end, "previous": prev,
               "valid_from": None if prev is None else "2026-06-01T01:00:00Z", "datasets": dsets}   # (not read)
        (root / "catalogs" / f"{end}.json").write_text(json.dumps(cat, indent=1, sort_keys=True))
    return root


def _has(root: Path, ds: str, day: str, coin: str) -> bool:
    md = pq.read_metadata(st.day_path(root, ds, day)).metadata
    return coin in json.loads(md[b"ow.coins"])


def rows(root: Path, ds: str) -> list[tuple[str, str | None, int | None]]:
    """Every row of a dataset as (day, coin, time), from the day files (universe: its coin, no time)."""
    out = []
    tf = st.time_field(st.SPECS[ds])
    for p in sorted((root / ds).glob("*.parquet")):
        t = pq.read_table(p, columns=["coin"] + ([tf] if tf else []))
        coins = t.column("coin").cast(pa.string()).to_pylist()
        times = t.column(tf).to_pylist() if tf else [None] * len(coins)
        out += [(p.stem, c, x) for c, x in zip(coins, times)]
    return out


def last_complete(now: int) -> str:
    return (date(1970, 1, 1) + timedelta(days=(now - D - DAY) // DAY)).isoformat()
