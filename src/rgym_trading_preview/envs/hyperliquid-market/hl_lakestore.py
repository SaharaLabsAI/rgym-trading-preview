"""The lake store: the Hyperliquid data lake as columnar files, one Parquet file per dataset and day holding every coin.
It is the format the lake is published in. It is converted from the lake's first format (hl_lake.py, `ow-hl-lake-1`)
and answers the old API's four calls with the old JSON shapes plus a new `scan`. pyarrow only (no pandas, no numpy).

The store:

    store.json                      {"format": "ow-hl-lakestore-1", "name", "datasets": {ds: {"about", "cadence",
                                     "per_coin", "fields": [{"name", "unit", "about", "type"}]}}}
    catalogs/<END>.json             one per window, END its exclusive end day: {"format": "ow-hl-lakecatalog-1",
                                     "store", "end", "previous", "valid_from", "datasets": {ds: {"coins", "notes",
                                     "short_days", "gaps", "files": {day: [size, sha256, rows]}}}}; cumulative, never
                                     rewritten (check_extends)
    <dataset>/<YYYY-MM-DD>.parquet  a day: `coin` (dictionary) first for a per-coin dataset, then the fields; rows by
                                     coin, then time (the source's order among equal times); row groups of at most
                                     32,768 rows; zstd. A `dec` field is int64 = value x 10^k (field metadata
                                     `ow.scale` = k, DELTA_BINARY_PACKED) when every value of the file is exact at
                                     some k <= 12 with |int| < 2^53, else float64. Key-value metadata: ow.format,
                                     ow.dataset, ow.day, ow.coins ({coin: [rows, t_first, t_last]}, per-coin only),
                                     ow.source (the converter's digest of the source files, for resuming)

Field types: `ms` (int64 milliseconds), `int` (int64), `str` (string), `dec` (a decimal number); every one nullable
(an empty CSV cell is null). Exactness is decided from decimal text, never from floats.

Visibility: a row is readable at now (ms) once it closed DELAY (hl_lake.py, a minute) or longer before now. An event
(a trade, a contexts minute, a funding settlement, a positioning row) closes at its time; a candle or an hourly or
daily summary at the end of its interval on the UTC grid, also when it opened off the grid (a coin's first candle, or
one that follows a stretch without data, opens at its first minute with data); a day of `universe`, which has no time
column, when the day ends. So a day is complete at D+1 00:01 UTC. Each catalog answers from its frontier, the END of
the catalog before it (00:00 UTC), not from its stored `valid_from`. Every listing obeys the same rule:

- a coin once its first row is served, its last day null until its first day is complete; then the last day with rows
  at or before the last complete day;
- a dataset once its first row is served; a short day once it is complete; a gap once its end is served;
- `through` says up to when rows are served.

The old API (/v1) serves whole files of complete days, so it lists a coin, and a dataset, once it has a complete day
with rows (a dataset an extension adds, once the catalog of the last complete day has it). Its files are generated
from the day files (today's header, the coin's rows of the period in time order, gzip level 6, mtime 0); a monthly
dataset lists whole visible months and the open month's days, never both, as hl_lake.Lake does.

The days a run was given: a run may hold only a part of the store's day files, the days from `first` to `last`
(`days`; rgym fetches that range and says so). The store then serves those days and no other, whatever else the folder
holds: every catalog is read as if it listed only them, the newest day served is `last` however late the now, a month
is served as one file only when all of it lies in the range, and a coin's first and last day are cut to the range.
A listed day in the range whose file is absent fails the start with the file's path. Without `days` the store is read
whole, as every catalog lists it.

    store = LakeStore(root, catalog=None, cache_dir=None, days=None)
    store.datasets(now); store.coins(ds, now); store.files(ds, coin, start, end, now, base)
    store.read(ds, coin, period, now) -> (bytes, sha256) | None
    store.describe(now); store.scan(ds, coins, start, end, columns, now) -> (schema, iterator of record batches)
    store.through(ds, now) -> ms

File descriptors: none is held between calls; a scan holds one day file open while it reads it. The decoded table of
each day not yet complete is kept in memory (at most PARTIAL_DAYS per dataset), so a poll of today's rows filters a
table instead of decoding the file again.
"""
from __future__ import annotations

import bisect
import hashlib
import io
import json
import os
import re
import sys
import threading
from array import array
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from decimal import Context, Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Any, Iterator

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from hl_lake import (DATASETS, DELAY, FILES_TIME_CUT, RE_DAY, LakeError, day_ms, gz, header, iso_ms,  # noqa: F401
                     last_visible_day, ms_iso, visible_from)

__all__ = ["STORE_FORMAT", "CATALOG_FORMAT", "DAY_FORMAT", "SPECS", "LakeStore", "check_extends", "store_spec",
           "encode_text", "encode_values", "write_day", "summarize_day", "day_path", "parse_bound"]

STORE_FORMAT = "ow-hl-lakestore-1"
CATALOG_FORMAT = "ow-hl-lakecatalog-1"
DAY_FORMAT = "ow-hl-lakeday-1"
ROW_GROUP = 32_768
MAX_SCALE = 12
EXACT = 1 << 53
DAY_CACHE = 2048                                # day files' footers kept (about 10 KB each)
CACHE_MAX_BYTES = 1 << 30                       # the old API's generated files kept under cache_dir
_EXACT_CTX = Context(prec=120)                  # scaling a decimal without rounding it to the default 28 digits
_NO_TIME = -(1 << 62)                           # a coin's first or last time when it has none
DAY = 86_400_000
HOUR = 3_600_000
SUMMARIES = {"contexts_1h": HOUR, "contexts_1d": DAY}
KLINES = {"klines_1m": 60_000, "klines_5m": 300_000, "klines_15m": 900_000, "klines_1h": HOUR, "klines_4h": 4 * HOUR,
          "klines_1d": DAY}                    # a candle's length
PARTIAL_DAYS = 2                               # the days not yet complete whose tables are kept, per dataset
FINALS_KEPT = 64                               # (dataset, last complete day) pairs whose coins' last days with rows
                                               # are kept (_last_rows)

# ---------------------------------------------------------------------------------------------- dataset specs

_INT = {"trades", "long_accounts", "short_accounts", "tid", "twap", "builder", "sz_decimals", "max_leverage",
        "minutes"}
_STR = {"coin", "first_day", "last_trade_day", "delisted_by", "side", "liquidation"}


def _type_of(name: str, unit: str) -> str:
    if unit == "ms":
        return "ms"
    if name in _INT:
        return "int"
    if name in _STR or unit == "date":
        return "str"
    return "dec"


_PX, _SZ = "USDC", "coin"


def _summary_spec(span: str) -> dict:
    """The spec of contexts_1h or contexts_1d: per coin and hour (or UTC day), the open, high, low and close of the
    three prices, the last value of the other fields of the minute rows, the mean funding rate and the number of
    minute rows."""
    fields: list[dict] = [{"name": "time", "unit": "ms", "about": f"the {span}'s start (UTC)", "type": "ms"}]
    for px, what in (("mid_px", "mid price"), ("mark_px", "mark price"), ("oracle_px", "oracle price")):
        for part, how in (("open", "the first"), ("high", "the highest"), ("low", "the lowest"),
                          ("close", "the last")):
            fields.append({"name": f"{px}_{part}", "unit": _PX, "about": f"{how} {what} of the {span}", "type": "dec"})
    for name, unit, what in (("open_interest", _SZ, "open interest"), ("day_ntl_vlm", _PX, "24-hour notional volume"),
                             ("prev_day_px", _PX, "price about 24 h earlier"), ("premium", "rate", "premium"),
                             ("funding", "rate", "hourly funding rate the market implies"),
                             ("impact_bid_px", _PX, "impact bid price"), ("impact_ask_px", _PX, "impact ask price")):
        fields.append({"name": name, "unit": unit, "about": f"the last {what} of the {span}", "type": "dec"})
    fields.append({"name": "funding_mean", "unit": "rate",
                   "about": f"the mean of the {span}'s minute funding rates", "type": "dec"})
    fields.append({"name": "minutes", "unit": "count", "about": f"the number of minutes with a row in the {span}",
                   "type": "int"})
    return {"about": f"{'hourly' if span == 'hour' else 'daily (UTC)'} summary of contexts, the per-minute market "
                     f"state of a perpetual: one row per coin and {span} with at least one minute row",
            "cadence": "monthly", "per_coin": True, "fields": fields}


def store_spec() -> dict[str, dict]:
    """Every dataset's spec as store.json carries it: hl_lake.DATASETS with a type per field, then the summaries."""
    out: dict[str, dict] = {}
    for ds, spec in DATASETS.items():
        out[ds] = {"about": spec["about"], "cadence": spec["cadence"], "per_coin": spec["per_coin"],
                   "fields": [{"name": n, "unit": u, "about": a, "type": _type_of(n, u)} for n, u, a in spec["fields"]]}
    out["contexts_1h"] = _summary_spec("hour")
    out["contexts_1d"] = _summary_spec("day")
    return out


SPECS = store_spec()


def time_field(spec: dict) -> str | None:
    """The dataset's time column: its first field when that is in ms (universe has none)."""
    f = spec["fields"][0]
    return f["name"] if f["type"] == "ms" else None


def day_path(root: str | os.PathLike, ds: str, day: str) -> Path:
    return Path(root) / ds / f"{day}.parquet"


def _period_end(period: str) -> date:
    if RE_DAY.fullmatch(period):
        return date.fromisoformat(period) + timedelta(1)
    y, m = int(period[:4]), int(period[5:7])
    return date(y + (m == 12), m % 12 + 1, 1)


RE_PERIOD = re.compile(r"^\d{4}-\d{2}(-\d{2})?$", re.ASCII)


def _a_period(period: str) -> bool:
    """Whether a /v1 file's period is a day (YYYY-MM-DD) or a month (YYYY-MM) that exists, in ASCII digits. Any other
    name is an absent file (404), never an error: RE_DAY takes any digit, and 2026-02-30 matches it."""
    if not RE_PERIOD.fullmatch(period):
        return False
    try:
        date.fromisoformat(period if len(period) == 10 else period + "-01")
    except ValueError:
        return False
    return True


def _joined(t: pa.Table | None, more: pa.Table) -> pa.Table:
    """t with the columns of `more` that it lacks appended (both read from one day file: the same rows in the same
    order); `more` itself when t is None."""
    if t is None:
        return more
    for f, col in zip(more.schema, more.columns):
        if f.name not in t.column_names:
            t = t.append_column(f, col)
    return t


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------------------------- encoding

_RE_SIMPLE = r"^-?\d+(\.\d*)?$"
_RE_PARTS = r"^(?P<s>-?)(?P<i>\d+)(?:\.(?P<f>\d*?)0*)?$"


def _dec_of(text: str) -> Decimal:
    try:
        return Decimal(text)
    except InvalidOperation:
        raise ValueError(f"not a decimal number: {text!r}") from None


def _norm_text(arr: pa.Array) -> pa.Array:
    """Decimal text without trailing fraction zeros (most texts of one value become one string)."""
    arr = pc.replace_substring_regex(arr, r"^(-?\d+)\.(\d*?)0*$", r"\1.\2")
    arr = pc.replace_substring_regex(arr, r"\.$", "")
    return pc.replace_substring_regex(arr, r"^-0$", "0")


def float_lossy(text: pa.Array, floats: pa.Array) -> int:
    """How many values' text is not the decimal value of its float's repr (the text the old API would serve)."""
    reprs = pa.array([None if x is None else repr(x) for x in floats.to_pylist()], pa.string())
    eq = pc.fill_null(pc.equal(_norm_text(reprs), _norm_text(text)), True)
    if pc.all(eq).as_py():
        return 0
    bad = 0
    for i in pc.indices_nonzero(pc.invert(eq)).to_pylist():
        r, t = reprs[i].as_py(), text[i].as_py()
        d = _dec_of(t)
        if d.is_finite() and _dec_of(r) != d:
            bad += 1
    return bad


def _shape(v: Decimal) -> tuple[int, int]:
    """(fraction digits, integer digits) a finite decimal needs, trailing zeros dropped; exact at any length
    (Decimal.normalize rounds to the context's 28 digits)."""
    t = v.as_tuple()
    digits, exp = list(t.digits), t.exponent
    while len(digits) > 1 and digits[-1] == 0:
        digits.pop()
        exp += 1
    if digits == [0]:
        return 0, 1
    return max(0, -exp), max(len(digits) + exp, 1)


def encode_values(values: list) -> tuple[pa.Array, int | None, int]:
    """Decimals (or None) -> (array, k, lossy), by encode_text's rules."""
    k: int | None = 0
    for v in values:
        if v is None:
            continue
        if not v.is_finite():
            k = None
            break
        k = max(k, _shape(v)[0])
        if k > MAX_SCALE:
            k = None
            break
    if k is not None:
        ints = [None if v is None else int(v.scaleb(k, _EXACT_CTX)) for v in values]
        if all(i is None or -EXACT < i < EXACT for i in ints):
            return pa.array(ints, pa.int64()), k, 0
    floats = pa.array([None if v is None else float(v) for v in values], pa.float64())
    lossy = sum(1 for v, f in zip(values, floats.to_pylist()) if v is not None and v.is_finite()
                and Decimal(repr(f)) != v)
    return floats, None, lossy


def encode_text(arr: pa.Array) -> tuple[pa.Array, int | None, int]:
    """A dec column's source text (string array, nulls for empty cells) -> (array, k, lossy), decided from the text.
    int64 = value x 10^k at the smallest k (the most fraction digits any value needs, trailing zeros dropped) when
    k <= 12 and every |int| < 2^53: a scaled column, k returned, every value exact. Otherwise float64, each value the
    nearest float of its text; `lossy` counts the values whose text has more digits than that float gives back (in
    the candles' volumes about 2 in 10,000, with up to 23 digits). A column is never stored as a decimal type: such a
    column reads about twenty times slower than these, and one long value would put a whole day's column there."""
    arr = arr.combine_chunks() if isinstance(arr, pa.ChunkedArray) else arr
    n_valid = len(arr) - arr.null_count
    if n_valid == 0:
        return pa.nulls(len(arr), pa.int64()), 0, 0
    if pc.sum(pc.match_substring_regex(arr, _RE_SIMPLE)).as_py() != n_valid:
        return encode_values([None if s is None else _dec_of(s) for s in arr.to_pylist()])
    parts = pc.extract_regex(arr, _RE_PARTS)
    s, i, f = (pc.struct_field(parts, x) for x in ("s", "i", "f"))   # null where the text is null
    k = pc.max(pc.utf8_length(f)).as_py() or 0
    if k <= MAX_SCALE:
        digits = pc.binary_join_element_wise(s, i, pc.utf8_rpad(f, width=k, padding="0"), "")
        try:
            ints = pc.cast(digits, pa.int64())
        except (pa.ArrowInvalid, OverflowError):
            ints = None
        if ints is not None and -EXACT < pc.min(ints).as_py() and pc.max(ints).as_py() < EXACT:
            return ints, k, 0
    try:
        floats = pc.cast(arr, pa.float64())
    except pa.ArrowInvalid:
        floats = pa.array([None if x is None else float(x) for x in arr.to_pylist()], pa.float64())
    return floats, None, float_lossy(arr, floats)


def encode_int_text(arr: pa.Array) -> pa.Array:
    arr = arr.combine_chunks() if isinstance(arr, pa.ChunkedArray) else arr
    try:
        return pc.cast(arr, pa.int64())
    except pa.ArrowInvalid:
        out = []
        for x in arr.to_pylist():
            if x is None:
                out.append(None)
                continue
            d = _dec_of(x)
            if d != d.to_integral_value():
                raise ValueError(f"not an integer: {x!r}")
            out.append(int(d))
        return pa.array(out, pa.int64())


def format_scaled(arr: pa.Array, k: int) -> pa.Array:
    """int64 = value x 10^k -> the shortest decimal text: no exponent, no trailing zeros; null stays null."""
    if k == 0:
        return pc.cast(arr, pa.string())
    a = pc.utf8_lpad(pc.cast(pc.abs(arr), pa.string()), width=k + 1, padding="0")
    ip = pc.utf8_slice_codeunits(a, 0, -k)
    fp = pc.utf8_rtrim(pc.utf8_slice_codeunits(a, -k), characters="0")
    txt = pc.if_else(pc.equal(fp, ""), ip, pc.binary_join_element_wise(ip, fp, "."))
    neg = pc.binary_join_element_wise(pa.scalar("-"), txt, "")
    return pc.if_else(pc.less(arr, 0), neg, txt)


def format_column(arr: pa.Array, typ: str, k: int | None) -> pa.Array:
    """A stored column as the old API's CSV text (null: null, written empty)."""
    arr = arr.combine_chunks() if isinstance(arr, pa.ChunkedArray) else arr
    if typ == "dec":
        if k is None:                                           # a float column: the shortest text that gives the float
            return pa.array([None if x is None else ("NaN" if x != x else repr(x)) for x in arr.to_pylist()],
                            pa.string())                        # back; not-a-number as the lake writes it
        return format_scaled(arr, k)
    if typ == "str":
        return arr.cast(pa.string()) if arr.type != pa.string() else arr
    return pc.cast(arr, pa.string())


def scale_of(field: pa.Field) -> int | None:
    md = field.metadata or {}
    v = md.get(b"ow.scale")
    return int(v) if v is not None else None


# ---------------------------------------------------------------------------------------------- writing a day

def arrow_schema(ds: str, scales: dict[str, int | None]) -> pa.Schema:
    spec = SPECS[ds]
    fields = [pa.field("coin", pa.dictionary(pa.int32(), pa.string()))] if spec["per_coin"] else []
    for f in spec["fields"]:
        t = f["type"]
        if t in ("ms", "int"):
            fields.append(pa.field(f["name"], pa.int64()))
        elif t == "str":
            fields.append(pa.field(f["name"], pa.string()))
        else:
            k = scales.get(f["name"])
            fields.append(pa.field(f["name"], pa.int64(), metadata={"ow.scale": str(k)}) if k is not None
                          else pa.field(f["name"], pa.float64()))
    return pa.schema(fields)


def write_day(path: str | os.PathLike, ds: str, day: str, coin_col: pa.Array | None, cols: dict[str, pa.Array],
              scales: dict[str, int | None], coins: dict[str, list] | None, source: str | None = None) -> int:
    """Writes one day file (rows already in order) atomically; returns its size. Deterministic: the same rows give
    the same bytes. Refuses (ValueError) a file whose time column leaves the day, [D 00:00, D+1 00:00) UTC: a day's
    rows are served from the day's start on, so a row of a later day in it would be served early."""
    spec = SPECS[ds]
    tf = time_field(spec)
    if tf is not None and len(cols[tf]) > cols[tf].null_count:
        lo, span = day_ms(date.fromisoformat(day)), pc.min_max(cols[tf]).as_py()
        if span["min"] < lo or span["max"] >= lo + DAY:
            raise ValueError(f"{ds}/{day}: rows timed from {ms_iso(span['min'])} to {ms_iso(span['max'])}, outside "
                             "the day")
    schema = arrow_schema(ds, scales)
    md = {"ow.format": DAY_FORMAT, "ow.dataset": ds, "ow.day": day}
    if spec["per_coin"]:
        md["ow.coins"] = json.dumps(coins or {}, separators=(",", ":"), sort_keys=True)
    if source is not None:
        md["ow.source"] = source
    arrays = ([coin_col] if spec["per_coin"] else []) + [cols[f["name"]] for f in spec["fields"]]
    table = pa.Table.from_arrays(arrays, schema=schema.with_metadata(md))
    dict_cols = (["coin"] if spec["per_coin"] else []) + [f["name"] for f in spec["fields"] if f["type"] == "str"]
    delta = {f["name"]: "DELTA_BINARY_PACKED" for f in spec["fields"] if pa.types.is_integer(schema.field(f["name"]).type)}
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.part")
    try:
        pq.write_table(table, tmp, row_group_size=ROW_GROUP, compression="zstd", use_dictionary=dict_cols,
                       column_encoding=delta or None, write_statistics=True, store_schema=True)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return path.stat().st_size


def coin_column(coins_rows: list[tuple[str, int]]) -> pa.Array:
    """The `coin` column of rows grouped by coin (coins ascending): a dictionary array."""
    names = [c for c, n in coins_rows if n]
    idx: list[int] = []
    for j, (_, n) in enumerate((c, n) for c, n in coins_rows if n):
        idx.extend([j] * n)
    return pa.DictionaryArray.from_arrays(pa.array(idx, pa.int32()), pa.array(names, pa.string()))


# ---------------------------------------------------------------------------------------------- summaries

def _as_dec(v, k: int | None) -> Decimal | None:
    if v is None or isinstance(v, Decimal):
        return v
    return Decimal(v).scaleb(-k) if k is not None else Decimal(repr(v))


def summarize_day(table: pa.Table, bucket: int) -> tuple[pa.Array, dict[str, pa.Array], dict[str, int | None],
                                                          dict[str, list]]:
    """A contexts day as read from the store (raw stored columns) -> a summary day's (coin column, columns, scales,
    ow.coins) for buckets of `bucket` ms. Values come from the stored values (exact decimals for scaled columns,
    the served text for float ones), so the converter and a later update compute the same rows."""
    scales = {f.name: scale_of(f) for f in table.schema}
    coins = table.column("coin").cast(pa.string()).to_pylist() if table.num_rows else []
    times = table.column("time").to_pylist() if table.num_rows else []
    col = {name: table.column(name).to_pylist() for name in table.column_names if name not in ("coin", "time")}
    groups: list[tuple[str, int, int, int]] = []                # coin, bucket start, row from, row to
    for i, (c, t) in enumerate(zip(coins, times)):
        b = t - t % bucket
        if groups and groups[-1][0] == c and groups[-1][1] == b:
            groups[-1] = (c, b, groups[-1][2], i + 1)
        else:
            groups.append((c, b, i, i + 1))
    out: dict[str, list] = {f["name"]: [] for f in SPECS["contexts_1h"]["fields"]}
    for c, b, lo, hi in groups:
        out["time"].append(b)
        out["minutes"].append(hi - lo)
        for px in ("mid_px", "mark_px", "oracle_px"):
            vals = [v for v in col[px][lo:hi] if v is not None]
            k = scales[px]
            for part, v in (("open", vals[0] if vals else None), ("high", max(vals) if vals else None),
                            ("low", min(vals) if vals else None), ("close", vals[-1] if vals else None)):
                out[f"{px}_{part}"].append(_as_dec(v, k))
        for name in ("open_interest", "day_ntl_vlm", "prev_day_px", "premium", "funding", "impact_bid_px",
                     "impact_ask_px"):
            last = next((v for v in reversed(col[name][lo:hi]) if v is not None), None)
            out[name].append(_as_dec(last, scales[name]))
        fv = [v for v in col["funding"][lo:hi] if v is not None]
        if not fv:
            out["funding_mean"].append(None)
        else:
            with localcontext() as ctx:
                ctx.prec = 60
                k = scales["funding"]
                total = Decimal(sum(fv)).scaleb(-k) if k is not None else sum(_as_dec(v, None) for v in fv)
                out["funding_mean"].append(total / len(fv))
    cols: dict[str, pa.Array] = {}
    sc: dict[str, int | None] = {}
    for f in SPECS["contexts_1h"]["fields"]:
        name = f["name"]
        if f["type"] in ("ms", "int"):
            cols[name] = pa.array(out[name], pa.int64())
        elif name == "funding_mean":                             # a mean: stored as a float
            cols[name], sc[name] = pa.array([None if v is None else float(v) for v in out[name]], pa.float64()), None
        else:
            cols[name], sc[name], _ = encode_values(out[name])
    meta: dict[str, list] = {}                                  # coin -> [rows, t_first, t_last]
    for c, b, _, _ in groups:
        m = meta.setdefault(c, [0, b, b])
        m[0], m[2] = m[0] + 1, b
    return coin_column([(c, m[0]) for c, m in meta.items()]), cols, sc, meta


# ---------------------------------------------------------------------------------------------- catalogs

def check_extends(prev: dict, new: dict) -> None:
    """Raises ValueError unless `new` keeps every file entry of `prev` unchanged and adds only days at or after
    prev's end."""
    if new.get("end", "") <= prev.get("end", ""):
        raise ValueError(f"catalog {new.get('end')} does not end after {prev.get('end')}")
    for ds, d in prev["datasets"].items():
        nf = new["datasets"].get(ds, {}).get("files", {})
        for day, e in d.get("files", {}).items():
            if nf.get(day) != e:
                raise ValueError(f"catalog {new.get('end')}: {ds}/{day} is {nf.get(day)}, was {e} in {prev['end']}")
    for ds, d in new["datasets"].items():
        old = prev["datasets"].get(ds, {}).get("files", {})
        for day in d.get("files", {}):
            if day not in old and day < prev["end"]:
                raise ValueError(f"catalog {new.get('end')}: new file {ds}/{day} is before {prev['end']}")


# ---------------------------------------------------------------------------------------------- when a row is served

def last_served(ds: str, now: int) -> int:
    """The last value of the dataset's time column served at now. An event is served once its time + DELAY <= now; a
    candle or a summary once its interval on the UTC grid ended DELAY or longer before now: open times up to
    ((now - DELAY) // interval) * interval - 1. A candle that opens off the grid closes with its grid interval."""
    t, interval = now - DELAY, KLINES.get(ds, SUMMARIES.get(ds, 0))
    return (t // interval) * interval - 1 if interval else t


ROWS_TIME_CUT = (                                                # /v2/datasets' `time_cut` (served to agents)
    "a row appears about a minute after it closes: a trade, a contexts row, a funding settlement or a positioning row "
    "about a minute after its time; a candle, and an hourly or daily summary, about a minute after its interval ends, "
    "intervals on the UTC grid (a candle that is a coin's first or follows a stretch without data opens at its first "
    "minute with data and ends with its interval); a day's coin list (universe) about a minute after the day ends. A "
    "day is complete about a minute after midnight UTC. last_day is the last complete day; through is the time (ms) up "
    "to which rows are served: every row that closed at or before it, none after")

RE_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", re.ASCII)
RE_MS = re.compile(r"^\d{1,15}$", re.ASCII)
BOUNDS_TEXT = ("start and end are days (YYYY-MM-DD), times (YYYY-MM-DDTHH:MM:SSZ) or milliseconds since the epoch, "
               "both included")


def parse_bound(text: str, end: bool) -> tuple[int, bool]:
    """A /v2/data bound -> (ms, whether it is a time). Both bounds are included: a day covers the whole day (as start
    its first ms, as end its last), a time or a number of ms is that ms. ValueError for anything else."""
    if RE_DAY.fullmatch(text):
        lo = day_ms(date.fromisoformat(text))
        return (lo + DAY - 1 if end else lo), False
    if RE_TIME.fullmatch(text):
        return iso_ms(text), True
    if RE_MS.fullmatch(text):
        return int(text), True
    raise ValueError(text)


# ---------------------------------------------------------------------------------------------- the reader

class _DayInfo:
    """A day file's footer, kept small: the row groups' boundaries and, per coin (names ascending), its rows, first
    and last time and row offset; `span`, the first and last time of any coin (None without times)."""
    __slots__ = ("rows", "groups", "names", "span", "_n", "_a", "_b", "_off")

    def __init__(self, path: Path, per_coin: bool):
        md = pq.read_metadata(path)
        kv = md.metadata or {}
        self.rows = md.num_rows
        self.groups = [0]
        for i in range(md.num_row_groups):
            self.groups.append(self.groups[-1] + md.row_group(i).num_rows)
        names: list[str] = []
        self._n, self._a, self._b, self._off = array("q"), array("q"), array("q"), array("q")
        self.span: tuple[int, int] | None = None
        if per_coin:
            off = 0
            for c, (n, a, b) in sorted(json.loads(kv[b"ow.coins"]).items()):
                names.append(sys.intern(c))
                self._n.append(n)
                self._a.append(_NO_TIME if a is None else a)
                self._b.append(_NO_TIME if b is None else b)
                self._off.append(off)
                off += n
                if a is not None and b is not None:
                    self.span = (min(a, self.span[0]), max(b, self.span[1])) if self.span else (a, b)
        self.names = tuple(names)

    def _at(self, coin: str) -> int:
        i = bisect.bisect_left(self.names, coin)
        return i if i < len(self.names) and self.names[i] == coin else -1

    def has(self, coin: str) -> bool:
        return self._at(coin) >= 0

    def of(self, coin: str) -> tuple[int, int | None, int | None, int]:
        """(rows, first time, last time, row offset) of a coin the file holds."""
        i = self._at(coin)
        if i < 0:
            raise KeyError(coin)
        a, b = self._a[i], self._b[i]
        return self._n[i], None if a == _NO_TIME else a, None if b == _NO_TIME else b, self._off[i]


class LakeStore:
    """The store at a now (module docstring). `catalog` names the newest catalog to use (an END; None: the newest);
    `cache_dir` keeps the old API's generated files (None: only their descriptions are kept, in memory); `days` is
    the range of days the run was given, {"first": "YYYY-MM-DD", "last": "YYYY-MM-DD"} (None: the whole store)."""

    def __init__(self, root: str | os.PathLike, catalog: str | None = None, cache_dir: str | os.PathLike | None = None,
                 cache_max_bytes: int = CACHE_MAX_BYTES, days: dict | None = None):
        self.root = Path(root)
        meta = json.loads((self.root / "store.json").read_text())
        if meta.get("format") != STORE_FORMAT:
            raise ValueError(f"{self.root}: format {meta.get('format')!r}, expected {STORE_FORMAT!r}")
        self.name: str = meta["name"]
        self.specs: dict[str, dict] = meta["datasets"]
        ends = sorted(p.stem for p in (self.root / "catalogs").glob("*.json") if RE_DAY.fullmatch(p.stem))
        if catalog is not None:
            if catalog not in ends:
                raise ValueError(f"{self.root}: no catalog {catalog!r} (have {ends})")
            ends = [e for e in ends if e <= catalog]
        if not ends:
            raise ValueError(f"{self.root}: no catalogs")
        self._cats: list[tuple[int | None, dict]] = []           # (its frontier, the catalog), oldest first
        for i, e in enumerate(ends):
            c = json.loads((self.root / "catalogs" / f"{e}.json").read_text())
            if c.get("format") != CATALOG_FORMAT or c.get("end") != e:
                raise ValueError(f"{self.root}/catalogs/{e}.json: format {CATALOG_FORMAT!r} and end {e!r} expected")
            before = c.get("previous") or (ends[i - 1] if i else None)
            self._cats.append((day_ms(date.fromisoformat(before)) if before else None, c))
        self.end: str = ends[-1]
        self._partial: dict[str, OrderedDict[str, pa.Table]] = {}   # days not yet complete, decoded (_today)
        self._finals: OrderedDict[tuple[str, str], dict[str, str]] = OrderedDict()   # _last_rows' answers
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        self.cache_max_bytes = cache_max_bytes                   # generated files kept on disk, the oldest dropped
        self._cached: OrderedDict[Path, int] = OrderedDict()     # (a dropped file is generated again: the same bytes)
        self._cached_bytes = 0
        self._lock = threading.Lock()
        self._days: OrderedDict[tuple[str, str], _DayInfo] = OrderedDict()   # the newest DAY_CACHE footers
        self._sorted: dict[tuple[str, str], list[str]] = {}
        self._gen: dict[tuple, dict] = {}
        # the days the run was given (the module docstring): None, or the first and the last day served
        self.first_day: str | None = None
        self.last_day: str | None = None
        self._last_date: date | None = None
        self._until: int | None = None                           # the end of last_day, ms
        self._clip_from: str | None = None                       # first_day, when it cuts days off a catalog
        if days is not None:
            self._given(days)

    def _given(self, days: dict) -> None:
        """Keep the range of days the run was given and check that every listed day in it has its file."""
        try:
            a, b = date.fromisoformat(days["first"]), date.fromisoformat(days["last"])
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"{self.root}: days must be {{'first': 'YYYY-MM-DD', 'last': 'YYYY-MM-DD'}}, "
                             f"not {days!r}") from None
        if b < a:
            raise ValueError(f"{self.root}: days end ({b}) before they start ({a})")
        first, last = a.isoformat(), b.isoformat()
        listed = [d for _, c in self._cats for e in c["datasets"].values() for d in e.get("files", {})]
        if any(d < first for d in listed):
            self._clip_from = first
        self.first_day, self.last_day, self._last_date = first, last, b
        self._until = day_ms(b + timedelta(1))
        for _, c in self._cats:
            for ds in c["datasets"]:
                for d in self._cat_days(c, ds):
                    path = day_path(self.root, ds, d)
                    if not path.is_file():
                        raise FileNotFoundError(f"{path}: catalog {c['end']} lists {ds} for {d}, a day the run was "
                                                f"given ({first} to {last}), and the file is absent")

    def _last(self, now: int) -> date:
        """The last complete day at now, and never after the last day given."""
        lv = last_visible_day(now)
        return lv if self._last_date is None else min(lv, self._last_date)

    # ------------------------------------------------------------------ catalogs and day files

    def catalog_at(self, now: int) -> dict:
        cat = self._cats[0][1]
        for v, c in self._cats:
            if v is None or v <= now:
                cat = c
        return cat

    def _day(self, ds: str, day: str) -> _DayInfo:
        info = self._footer(ds, day)
        if info.span is not None:
            lo = day_ms(date.fromisoformat(day))
            if not lo <= info.span[0] <= info.span[1] < lo + DAY:
                # a day's rows are served from the day's start on: a row of a later day would come early (write_day
                # refuses such a file; this guards a file written another way)
                raise LakeError(500, f"{ds}: the file of {day} is not served (it holds rows outside its day)")
        return info

    def _footer(self, ds: str, day: str) -> _DayInfo:
        key = (ds, day)
        with self._lock:
            info = self._days.get(key)
            if info is not None:
                self._days.move_to_end(key)
                return info
        info = _DayInfo(day_path(self.root, ds, day), self.specs[ds]["per_coin"])
        with self._lock:
            self._days[key] = info
            self._days.move_to_end(key)
            while len(self._days) > DAY_CACHE:
                self._days.popitem(last=False)
        return info

    def _cat_days(self, cat: dict, ds: str) -> list[str]:
        key = (cat["end"], ds)
        got = self._sorted.get(key)
        if got is None:
            got = sorted(cat["datasets"].get(ds, {}).get("files", {}))
            if self.last_day is not None:                        # the days the run was given, and no other
                got = [d for d in got if self.first_day <= d <= self.last_day]
            with self._lock:
                self._sorted[key] = got
        return got

    def _days_of(self, ds: str, coin: str | None, cat: dict, lo: str, hi: str) -> list[str]:
        """The days in [lo, hi] of the catalog's files of ds that hold the coin (a per-day dataset: every file)."""
        days = [d for d in self._cat_days(cat, ds) if lo <= d <= hi]
        if coin is None:
            return days
        return [d for d in days if self._day(ds, d).has(coin)]

    def _coin_rows(self, ds: str, coin: str | None, day: str, columns: list[str] | None = None) -> pa.Table:
        """One coin's rows of a day file (raw stored columns, no coin column), read by its row range."""
        info = self._day(ds, day)
        names = [f["name"] for f in self.specs[ds]["fields"]] if columns is None else columns
        path = day_path(self.root, ds, day)
        if coin is None:
            return pq.read_table(path, columns=names)
        n, _, _, off = info.of(coin)
        if n == 0:
            return pq.read_table(path, columns=names).slice(0, 0)
        groups = [i for i in range(len(info.groups) - 1) if info.groups[i] < off + n and info.groups[i + 1] > off]
        pf = pq.ParquetFile(path)
        try:
            t = pf.read_row_groups(groups, columns=names)
        finally:
            pf.close()
        return t.slice(off - info.groups[groups[0]], n)

    # ------------------------------------------------------------------ what is served and listed at a now

    def through(self, ds: str | None, now: int) -> int:
        """Every row that closed at or before this ms is served, and none that closed after: now minus DELAY, at most
        the end of the last day given; for `universe` (a day's file, whole) the end of its last complete day."""
        if ds in self.specs and time_field(self.specs[ds]) is None:
            return day_ms(self._last(now) + timedelta(1))
        return now - DELAY if self._until is None else min(now - DELAY, self._until)

    def _coin_days(self, cat: dict, ds: str) -> Iterator[tuple[str, str, str]]:
        """(coin, first day, last day) of the catalog's coins. Given days that start after the catalog's first day cut
        a coin's first day to theirs, and leave out a coin whose last day is before them (ISO days compare as text)."""
        clip = self._clip_from
        for coin, (first, final) in cat["datasets"][ds]["coins"].items():
            if clip is None:
                yield coin, first, final
            elif final >= clip:
                yield coin, max(first, clip), final

    def _cat_of_day(self, day: str, now: int) -> dict:
        """The oldest catalog whose END is after the day, and never a newer one than catalog_at(now): the one that
        says whether a dataset was there before the frontier (_listed)."""
        newest = self.catalog_at(now)
        for _, c in self._cats:
            if c["end"] > day or c is newest:
                return c
        return newest

    def _first_served(self, ds: str, coin: str, first: str, cat: dict, now: int) -> bool:
        """Whether a coin's first row, on its first day (not complete at now), is served at now; its time comes from
        the day file's ow.coins (no data is read)."""
        if time_field(self.specs[ds]) is None:
            return False
        cut = last_served(ds, now)
        if day_ms(date.fromisoformat(first)) > cut or first not in self._cat_days(cat, ds):
            return False
        info = self._day(ds, first)
        if not info.has(coin):
            return False
        t = info.of(coin)[1]
        return t is not None and t <= cut

    def _last_rows(self, ds: str, coin: str, first: str, final: str, last: str, cat: dict) -> str:
        """A coin's last day with rows at or before the last complete day `last`. That is the catalog's last day of
        the coin when it is not after `last`. When it is (the catalog knows the days after it), the coin's days are
        walked back from `last` by their files' footers, so a pause before the coin trades again is not shown early.
        Kept per (dataset, last complete day)."""
        if final <= last:
            return final
        with self._lock:
            got = self._finals.get((ds, last), {}).get(coin)
        if got is not None:
            return got
        days, per_coin = self._cat_days(cat, ds), self.specs[ds]["per_coin"]
        got = first
        for d in reversed(days[:bisect.bisect_right(days, last)]):
            if d < first:
                break
            info = self._footer(ds, d)
            if not per_coin or (info.has(coin) and info.of(coin)[0] > 0):
                got = d
                break
        with self._lock:
            self._finals.setdefault((ds, last), {})[coin] = got
            self._finals.move_to_end((ds, last))
            while len(self._finals) > FINALS_KEPT:
                self._finals.popitem(last=False)
        return got

    def _coins_at(self, ds: str, last: date, now: int, whole: bool = False) -> dict[str, list]:
        """{coin: [first day, last day]} of the coins listed at now. A coin is listed once its first row is served. Its
        last day is its last day with rows at or before the last complete day `last` (_last_rows); null while its
        first day is not complete. `whole` (/v1, whole files only): only the coins that have a complete day, so every
        last day there is a day."""
        day, cat = last.isoformat(), self.catalog_at(now)
        out: dict[str, list] = {}
        for coin, first, final in self._coin_days(cat, ds):
            if first <= day:
                out[coin] = [first, self._last_rows(ds, coin, first, final, day, cat)]
            elif not whole and self._first_served(ds, coin, first, cat, now):
                out[coin] = [first, None]
        return out

    def _listed(self, ds: str, now: int, whole: bool = False) -> bool:
        """Whether a dataset of catalog_at(now) is listed at now. In /v2, once its first row is served, which is when
        its first coin is listed (_coins_at): a dataset whose rows start after the store's first day waits for that
        row, and so does one an extension adds, not for the frontier. In /v1 (`whole`, whole files), once it has a
        complete day with rows and the catalog of the last complete day has it (a dataset an extension adds with days
        before its frontier waits for that catalog). Until then /v2/data, /v1/coins and /v1/files answer as for an
        unknown dataset, and its files are absent."""
        day, cat = self._last(now).isoformat(), self.catalog_at(now)
        if whole:
            return (ds in self._cat_of_day(day, now)["datasets"]
                    and any(first <= day for _, first, _ in self._coin_days(cat, ds)))
        return any(first <= day or self._first_served(ds, coin, first, cat, now)
                   for coin, first, _ in self._coin_days(cat, ds))

    def _extras(self, cat: dict, last: date, now: int) -> dict:
        """A dataset's notes, its short days once complete, and its gaps, each once its end is served (and when it
        ends inside the days given). A gap's end is written to the second and the trade that ends it may come up to
        999 ms after that, so a gap is listed once the whole second of its end is served: end + 1 s + DELAY <= now."""
        out: dict[str, Any] = {}
        if cat.get("notes"):
            out["notes"] = cat["notes"]
        short = [s for s in cat.get("short_days", []) if s["day"] <= last.isoformat()]
        if short:
            out["short_days"] = short
        top = now - DELAY - 1000 if self._until is None else min(now - DELAY - 1000, self._until)
        gaps = [g for g in cat.get("gaps", []) if iso_ms(g[1]) <= top]
        if gaps:
            out["gaps"] = gaps
        return out

    def _drop_complete(self, ds: str, now: int) -> None:
        """Forgets the tables of the dataset's days that are complete at now (_today); every scan of the dataset calls
        it, so a table is dropped at the first read after its day is complete."""
        with self._lock:
            held = self._partial.get(ds)
            for d in [d for d in held or () if visible_from(d) <= now]:
                del held[d]

    def _today(self, ds: str, day: str, cols: list[str]) -> pa.Table:
        """The decoded table of a day not yet complete with at least `cols` (raw stored columns, in the file's row
        order). Kept: at most PARTIAL_DAYS days per dataset, each dropped once complete (_drop_complete); a column not
        held yet is read from the file and added. A poll then filters a table instead of decoding the file again. The
        table returned is this request's own: what it found held and what it read. What is held may change between the
        two lock sections (another request adds columns, or a scan at a later now drops the day), so it is merged
        into, never trusted for the reply."""
        with self._lock:
            t = self._partial.get(ds, {}).get(day)
        missing = [c for c in cols if t is None or c not in t.column_names]
        if not missing:
            return t
        mine = _joined(t, pq.read_table(day_path(self.root, ds, day), columns=missing))
        with self._lock:
            held = self._partial.setdefault(ds, OrderedDict())
            held[day] = _joined(held.get(day), mine)            # what is held now, with the columns only mine has
            held.move_to_end(day)
            while len(held) > PARTIAL_DAYS:
                held.popitem(last=False)
        return mine

    # ------------------------------------------------------------------ the old API

    def _ds(self, ds: str | None, now: int, whole: bool = False) -> dict:
        """The dataset's entry of the catalog, or a LakeError when it is not listed at now; `whole`: by /v1."""
        if not ds:
            raise LakeError(400, "give dataset=<name>; GET /v2/datasets lists them")
        cat = self.catalog_at(now)
        if ds not in self.specs or ds not in cat["datasets"] or not self._listed(ds, now, whole):
            raise LakeError(400, f"unknown dataset {ds!r}; GET /{'v1' if whole else 'v2'}/datasets lists them")
        return cat["datasets"][ds]

    @staticmethod
    def _files_text(spec: dict) -> str:
        if not spec["per_coin"]:
            return "one per day"
        return "one per coin and " + ("day" if spec["cadence"] == "daily" else "month (daily for the current month)")

    def datasets(self, now: int) -> dict:
        last = self._last(now)
        out = {}
        catalog = self.catalog_at(now)
        for ds, spec in self.specs.items():
            cat = catalog["datasets"].get(ds)
            if cat is None or not self._listed(ds, now, whole=True):   # as _ds (/v1/coins, /v1/files) and read do
                continue
            coins = self._coins_at(ds, last, now, whole=True)
            days = list(coins.values())
            entry = {"about": spec["about"], "files": self._files_text(spec),
                     "fields": [{"name": f["name"], "unit": f["unit"], "about": f["about"]} for f in spec["fields"]],
                     "first_day": min(d[0] for d in days), "last_day": max(d[1] for d in days)}
            if spec["per_coin"]:
                entry["coins"] = len(coins)
            entry.update(self._extras(cat, last, now))
            out[ds] = entry
        return {"datasets": out, "time_cut": FILES_TIME_CUT}

    def coins(self, ds: str | None, now: int) -> dict:
        self._ds(ds, now, whole=True)
        if not self.specs[ds]["per_coin"]:
            raise LakeError(400, f"{ds} has one file per day, not per coin")
        coins = self._coins_at(ds, self._last(now), now, whole=True)
        return {"dataset": ds, "coins": [{"coin": c, "first_day": a, "last_day": b} for c, (a, b) in sorted(coins.items())]}

    def _periods(self, ds: str, coin: str | None, start: date, end: date, now: int) -> list[tuple[str, list[str]]]:
        """Lake._listing's rules over the day files: (period, its days); complete days only."""
        spec = self.specs[ds]
        cat = self.catalog_at(now)
        lv = self._last(now)
        last = min(lv, end)
        if spec["cadence"] == "daily":
            if start > last:
                return []
            return [(d, [d]) for d in self._days_of(ds, coin, cat, start.isoformat(), last.isoformat())]
        days = self._days_of(ds, coin, cat, "0000", lv.isoformat())
        by: dict[str, list[str]] = {}
        for d in days:
            by.setdefault(d[:7], []).append(d)
        out = []
        for m, ds_ in by.items():
            first, after = date.fromisoformat(m + "-01"), _period_end(m)
            if self._whole(m, cat, now):                         # a whole month, visible, overlapping [start, end]
                if first <= end and after > start:
                    out.append((m, ds_))
            else:                                                # the open month, or one the catalog ends inside:
                for d in ds_:                                    # its days, never a partial month under a month's name
                    if start <= date.fromisoformat(d) <= last:
                        out.append((d, [d]))
        return out

    def _whole(self, month: str, cat: dict, now: int) -> bool:
        """Whether a monthly dataset serves this month as one file at now: all of it visible, inside the catalog and
        inside the days the run was given (the open month, a month the catalog ends inside and a month the given
        days start or end inside are served by their days)."""
        end = date.fromisoformat(cat["end"])
        if self._last_date is not None:
            end = min(end, self._last_date + timedelta(1))
        if self._clip_from is not None and month + "-01" < self._clip_from:
            return False
        return visible_from(month) <= now and _period_end(month) <= end

    def _key(self, ds: str, days: list[str], cat: dict) -> str:
        files = cat["datasets"][ds]["files"]
        return _sha(json.dumps([[d, files[d][1]] for d in days]).encode())[:16]

    def _generate(self, ds: str, coin: str | None, days: list[str]) -> tuple[bytes, dict]:
        spec = self.specs[ds]
        tf = time_field(spec)
        lines: list[str] = []
        first = last = None
        for d in days:
            t = self._coin_rows(ds, coin, d)
            if t.num_rows == 0:
                continue
            scales = {f.name: scale_of(f) for f in t.schema}
            texts = [format_column(t.column(f["name"]), f["type"], scales.get(f["name"])) for f in spec["fields"]]
            joined = pc.binary_join_element_wise(*texts, ",", null_handling="replace", null_replacement="")
            lines.extend(joined.to_pylist())
            if tf is not None:
                col = t.column(tf)
                first = col[0].as_py() if first is None else first
                last = col[-1].as_py()
        hdr = (",".join(f["name"] for f in spec["fields"]) + "\n").encode()
        body = hdr + "".join(x + "\n" for x in lines).encode()
        data = gz(body)
        return data, {"size": len(data), "sha256": _sha(data), "rows": len(lines), "first_time": first,
                      "last_time": last}

    def _file(self, ds: str, coin: str | None, period: str, days: list[str], cat: dict,
              want_bytes: bool) -> tuple[bytes | None, dict]:
        key = (ds, coin or "all", period, self._key(ds, days, cat))
        meta = self._gen.get(key)
        cpath = (self.cache_dir / ds / (coin or "all") / f"{period}.{key[3]}.csv.gz") if self.cache_dir else None
        if meta is not None and not want_bytes:
            return None, meta
        jpath = cpath.with_name(cpath.name[: -len(".csv.gz")] + ".json") if cpath is not None else None
        if cpath is not None:
            try:                                                 # another thread may drop the file meanwhile
                kept = json.loads(jpath.read_text())
                data = cpath.read_bytes() if want_bytes else None
                if data is None or _sha(data) == kept["sha256"]:
                    with self._lock:
                        self._gen[key] = kept
                        if cpath in self._cached:
                            self._cached.move_to_end(cpath)
                    return data, kept
            except (OSError, ValueError):
                pass
        data, made = self._generate(ds, coin, days)
        if meta is not None and made["sha256"] != meta["sha256"]:   # listed before, dropped, generated again
            raise RuntimeError(f"{ds}/{coin or 'all'}/{period}: generated bytes differ from the listing's")
        if cpath is not None:
            cpath.parent.mkdir(parents=True, exist_ok=True)
            tag = f".{os.getpid()}.{threading.get_ident()}.part"
            for q, b in ((cpath, data), (jpath, json.dumps(made).encode())):
                tmp = q.with_name(q.name + tag)
                tmp.write_bytes(b)
                os.replace(tmp, q)
        drop: list[Path] = []
        with self._lock:
            self._gen[key] = made
            if cpath is not None:
                self._cached_bytes += len(data) - self._cached.pop(cpath, 0)
                self._cached[cpath] = len(data)
                while self._cached_bytes > self.cache_max_bytes and len(self._cached) > 1:
                    old, n = self._cached.popitem(last=False)
                    self._cached_bytes -= n
                    drop.append(old)
        for old in drop:
            old.unlink(missing_ok=True)
            old.with_name(old.name[: -len(".csv.gz")] + ".json").unlink(missing_ok=True)
        return data, made

    def files(self, ds: str | None, coin: str | None, start: str | None, end: str | None, now: int,
              base: str) -> dict:
        self._ds(ds, now, whole=True)
        spec = self.specs[ds]
        if spec["per_coin"] and not coin:
            raise LakeError(400, f"{ds} needs coin=<name>; GET /v1/coins?dataset={ds} lists them")
        try:
            a = date.fromisoformat(start) if start else date(1970, 1, 1)
            b = date.fromisoformat(end) if end else date(9999, 12, 31)
        except ValueError:
            raise LakeError(400, "start and end are dates, YYYY-MM-DD (both included)") from None
        if spec["per_coin"] and coin not in self._coins_at(ds, self._last(now), now, whole=True):
            periods = []
        else:
            periods = self._periods(ds, coin if spec["per_coin"] else None, a, b, now)
        cat = self.catalog_at(now)
        where = f"{ds}/{coin}" if spec["per_coin"] else ds
        files = []
        for p, days in periods:
            _, m = self._file(ds, coin if spec["per_coin"] else None, p, days, cat, want_bytes=False)
            files.append({"period": p, "url": f"{base}/v1/files/{where}/{p}.csv.gz", "size": m["size"],
                          "sha256": m["sha256"], "rows": m["rows"], "first_time": m["first_time"],
                          "last_time": m["last_time"]})
        return {"dataset": ds, **({"coin": coin} if spec["per_coin"] else {}), "files": files}

    def read(self, ds: str, coin: str | None, period: str, now: int) -> tuple[bytes, str] | None:
        """A file's bytes and sha256, or None when it is absent or not visible at now (one answer for both)."""
        spec = self.specs.get(ds)
        cat = self.catalog_at(now)
        if spec is None or ds not in cat["datasets"] or (spec["per_coin"] != (coin is not None)):
            return None
        if not _a_period(period) or not self._listed(ds, now, whole=True) or visible_from(period) > now:
            return None                                         # no day or month, or a dataset /v1 does not list yet
        if RE_DAY.fullmatch(period):
            if spec["cadence"] == "monthly" and self._whole(period[:7], cat, now):
                return None                                     # a daily file of a whole month is not listed
            days = self._days_of(ds, coin, cat, period, period)
        else:
            if spec["cadence"] == "daily" or not self._whole(period, cat, now):
                return None                                     # nor a month that is served by its days
            days = self._days_of(ds, coin, cat, period + "-01", period + "-31")
        if not days:
            return None
        data, meta = self._file(ds, coin, period, days, cat, want_bytes=True)
        return data, meta["sha256"]

    # ------------------------------------------------------------------ the new API

    def describe(self, now: int) -> dict:
        last = self._last(now)
        catalog = self.catalog_at(now)
        out = {}
        out_type = {"ms": "int64 (ms)", "int": "int64", "str": "string", "dec": "float64"}
        for ds, spec in self.specs.items():
            cat = catalog["datasets"].get(ds)
            if cat is None:
                continue
            coins = self._coins_at(ds, last, now)
            if not coins:
                continue                                        # not before its first served row (_listed)
            entry: dict[str, Any] = {
                "about": spec["about"], "cadence": spec["cadence"], "per_coin": spec["per_coin"],
                "fields": [{"name": f["name"], "unit": f["unit"], "about": f["about"], "type": out_type[f["type"]]}
                           for f in spec["fields"]],
                "first_day": min(d[0] for d in coins.values()),
                "last_day": max((d[1] for d in coins.values() if d[1] is not None), default=None),
                "through": self.through(ds, now)}
            if spec["per_coin"]:
                entry["coins"] = sorted(coins)
            entry.update(self._extras(cat, last, now))
            out[ds] = entry
        return {"datasets": out, "time_cut": ROWS_TIME_CUT}

    def schema(self, ds: str, columns: list[str] | None = None) -> pa.Schema:
        spec = self.specs[ds]
        names = [f["name"] for f in spec["fields"]] if columns is None else columns
        out = [pa.field("coin", pa.string())] if spec["per_coin"] else []
        typ = {f["name"]: f["type"] for f in spec["fields"]}
        for n in names:
            t = typ[n]
            out.append(pa.field(n, pa.float64() if t == "dec" else pa.string() if t == "str" else pa.int64()))
        return pa.schema(out)

    def scan(self, ds: str | None, coins: list[str] | None, start: str | None, end: str | None,
             columns: list[str] | None, now: int) -> tuple[pa.Schema, Iterator[pa.RecordBatch]]:
        """Rows of any coins and columns served at now, as record batches in order of day, then coin, then time; dec
        columns as float64. `start` and `end` are days, times or ms, both included (parse_bound; a time on `universe`
        is refused); a missing end reaches `through`. The days read: every one the bounds reach that has a row served
        at now; a day not complete is read up to the cut. Every day file's footer is checked (rows inside their day)
        before the reply starts."""
        self._ds(ds, now)
        spec = self.specs[ds]
        known = [f["name"] for f in spec["fields"]]
        if columns is not None:
            bad = [c for c in columns if c not in known and not (c == "coin" and spec["per_coin"])]
            if bad:
                raise LakeError(400, f"unknown column {bad[0]!r} for {ds}; its columns: {', '.join(known)}")
            want = set(columns)
            names = [n for n in known if n in want]
        else:
            names = known
        if coins is not None:
            if not spec["per_coin"]:
                raise LakeError(400, f"{ds} is not per coin: leave coins out")
            visible = self._coins_at(ds, self._last(now), now)
            bad = [c for c in coins if c not in visible]
            if bad:
                raise LakeError(400, f"unknown coin {bad[0]!r} for {ds}; GET /v2/datasets lists its coins")
            coins = sorted(set(coins))
        timed = time_field(spec) is not None
        try:
            lo, lo_time = parse_bound(start, False) if start else (None, False)
            hi, hi_time = parse_bound(end, True) if end else (None, False)
        except ValueError:
            raise LakeError(400, BOUNDS_TEXT) from None
        if not timed and (lo_time or hi_time):
            raise LakeError(400, f"{ds} has no time column: start and end are days, YYYY-MM-DD (both included)")
        self._drop_complete(ds, now)
        cut = last_served(ds, now) if timed else None            # the time column's last served value
        days = []
        for d in self._cat_days(self.catalog_at(now), ds):
            d0 = day_ms(date.fromisoformat(d))
            if (lo is not None and d0 + DAY <= lo) or (hi is not None and d0 > hi):
                continue
            if visible_from(d) <= now:
                days.append((d, True))
            elif cut is not None and d0 <= cut:
                days.append((d, False))
        for d, _ in days:
            self._day(ds, d)
        schema = self.schema(ds, names)
        return schema, self._scan(ds, days, coins, names, schema, lo, hi, cut)

    def _scan(self, ds: str, days: list[tuple[str, bool]], coins: list[str] | None, names: list[str],
              schema: pa.Schema, lo: int | None, hi: int | None, cut: int | None) -> Iterator[pa.RecordBatch]:
        """The rows of `days` (day, whether it is complete): a complete day row group by row group; a day not complete
        from its table in memory (_today), each coin's rows sliced by its offset, cut at `cut`, in slices of a row
        group's size (a reply of the day so far streams as one of a complete day does). The time column is filtered by
        the bounds (both included) where they fall inside the day, and read for that even when not asked for."""
        spec = self.specs[ds]
        per_coin, tf = spec["per_coin"], time_field(spec)
        typ = {f["name"]: f["type"] for f in spec["fields"]}
        want = pa.array(coins, pa.string()) if coins is not None else None
        for d, complete in days:
            info = self._day(ds, d)
            if coins is not None and not any(info.has(c) for c in coins):
                continue
            d0 = day_ms(date.fromisoformat(d))
            a = lo if lo is not None and lo > d0 else None
            b = hi if hi is not None and hi < d0 + DAY - 1 else None
            if not complete:
                b = cut if b is None else min(b, cut)
            cols = (["coin"] if per_coin else []) + names
            if (a is not None or b is not None) and tf not in cols:
                cols.append(tf)
            if complete:
                for t in self._groups(ds, d, coins, cols):
                    out = self._rows_out(t, per_coin, names, typ, schema, want, a, b, tf)
                    if out is not None:
                        yield from out.to_batches()
                continue
            t = self._today(ds, d, cols)
            spans = [(info.of(c)[3], info.of(c)[0]) for c in coins if info.has(c)] if coins is not None \
                else [(0, t.num_rows)]
            for off, n in spans:                                 # one mask over the span (b is never open here: the
                part = t.slice(off, n)                           # cut), then a row group's worth of rows at a time
                mask = self._within(part.column(tf), a, b)
                for i in range(0, n, ROW_GROUP):
                    m = mask.slice(i, ROW_GROUP)
                    if pc.any(m).as_py():
                        out = self._rows_out(part.slice(i, ROW_GROUP).filter(m), per_coin, names, typ, schema, None,
                                             None, None, tf)
                        if out is not None:
                            yield from out.to_batches()

    def _groups(self, ds: str, day: str, coins: list[str] | None, cols: list[str]) -> Iterator[pa.Table]:
        """A day file's row groups (raw stored columns), skipping those that cannot hold the coins."""
        pf = pq.ParquetFile(day_path(self.root, ds, day))
        try:
            for i in range(pf.metadata.num_row_groups):
                if coins is not None:
                    st = pf.metadata.row_group(i).column(0).statistics
                    if st is not None and st.has_min_max and not any(st.min <= c <= st.max for c in coins):
                        continue
                yield pf.read_row_group(i, columns=cols)
        finally:
            pf.close()

    @staticmethod
    def _within(col: pa.ChunkedArray, a: int | None, b: int | None) -> pa.ChunkedArray | None:
        """The mask of a time column's values within a..b (both included; None: open), None when both are open."""
        mask = None
        for bound, keep in ((a, pc.greater_equal), (b, pc.less_equal)):
            if bound is not None:
                m = keep(col, pa.scalar(bound, pa.int64()))
                mask = m if mask is None else pc.and_(mask, m)
        return mask

    @staticmethod
    def _rows_out(t: pa.Table, per_coin: bool, names: list[str], typ: dict[str, str], schema: pa.Schema,
                  want: pa.Array | None, a: int | None, b: int | None, tf: str | None) -> pa.Table | None:
        """Raw stored rows -> the reply's columns (a dec column divided by its scale), kept where the coin is wanted
        and the time column is within a..b (both included; None: open); None when no row is left. The coin column is
        decoded after the filter unless the filter needs it (a poll keeps a few rows of a day's table)."""
        mask = coin = None
        if want is not None:
            coin = t.column("coin").cast(pa.string())
            mask = pc.is_in(coin, value_set=want)
        if a is not None or b is not None:
            m = LakeStore._within(t.column(tf), a, b)
            mask = m if mask is None else pc.and_(mask, m)
        if mask is not None:
            t = t.filter(mask)
            coin = coin.filter(mask) if coin is not None else None
        if t.num_rows == 0:
            return None
        if per_coin and coin is None:
            coin = t.column("coin").cast(pa.string())
        arrays = [coin] if per_coin else []
        for n in names:
            col = t.column(n)
            if typ[n] == "dec":
                k = scale_of(t.schema.field(n))
                if k is not None:
                    col = pc.cast(col, pa.float64())
                    col = pc.divide(col, 10.0 ** k) if k else col
            arrays.append(col)
        return pa.Table.from_arrays(arrays, schema=schema)


def read_back_check(path: Path, ds: str, texts: dict[str, pa.Array]) -> None:
    """Every value of a written day file equals its source text's value: Decimal for scaled columns (via the shortest
    text, then Decimal for any cell whose text differs), float() for float columns, int for ms and int columns."""
    t = pq.read_table(path)
    spec = SPECS[ds]
    for f in spec["fields"]:
        name, typ = f["name"], f["type"]
        src = texts[name]
        src = src.combine_chunks() if isinstance(src, pa.ChunkedArray) else src
        col = t.column(name).combine_chunks()
        if len(col) != len(src):
            raise ValueError(f"{name}: {len(col)} rows stored, {len(src)} in the source")
        if typ == "dec" and scale_of(t.schema.field(name)) is None:
            got, exp = col.to_pylist(), [None if x is None else float(x) for x in src.to_pylist()]
            bad = [i for i, (g, e) in enumerate(zip(got, exp)) if not (g == e or (g != g and e != e))]
            if bad:
                raise ValueError(f"{name} row {bad[0]}: stored {got[bad[0]]!r}, source {src[bad[0]].as_py()!r}")
            continue
        if typ == "str":
            if not col.equals(src.cast(col.type) if src.type != col.type else src):
                raise ValueError(f"{name}: stored strings differ from the source")
            continue
        txt = format_column(col, typ, scale_of(t.schema.field(name)))
        eq = pc.equal(txt, src)
        same_null = pc.equal(pc.is_null(txt), pc.is_null(src))
        if not pc.all(same_null).as_py():
            raise ValueError(f"{name}: empty cells moved")
        if pc.all(pc.fill_null(eq, True)).as_py():
            continue
        bad_idx = pc.indices_nonzero(pc.invert(pc.fill_null(eq, True))).to_pylist()
        for i in bad_idx:
            g, e = txt[i].as_py(), src[i].as_py()
            if _dec_of(g) != _dec_of(e):
                raise ValueError(f"{name} row {i}: stored {g!r}, source {e!r}")


def parse_csv(body: bytes, names: list[str]) -> pa.Table:
    """Rows of CSV text (no header) -> a table of strings, empty cells null."""
    import pyarrow.csv as pcsv
    if not body:
        return pa.table({n: pa.array([], pa.string()) for n in names})
    return pcsv.read_csv(io.BytesIO(body),
                         read_options=pcsv.ReadOptions(column_names=names, use_threads=False, block_size=1 << 26),
                         parse_options=pcsv.ParseOptions(newlines_in_values=False),
                         convert_options=pcsv.ConvertOptions(column_types={n: pa.string() for n in names},
                                                             strings_can_be_null=True, null_values=[""],
                                                             quoted_strings_can_be_null=True))


def ms_day(t: int) -> str:
    return datetime.fromtimestamp(t // 1000, tz=timezone.utc).date().isoformat()

