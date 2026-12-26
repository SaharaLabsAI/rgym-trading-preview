"""The `hyperliquid-market` environment: Hyperliquid's public info API at `proxy-hyperliquid.internal`, the paper
exchange at `proxy-papertrade.internal` and the data lake at `proxy-datalake.internal`. The first two are answered from
the market world artifact (hl_info.py, hl_paper.py) at the request's simulated now, the third from the lake store
(hl_lakestore.py). Sim only (env.yaml declares no real mode). One container for all three: the info API and the paper
exchange read the same artifact through one cache.

    python -m market_env               # PYTHONPATH=/opt/rgym-env (this directory); the artifacts at $RGYM_DATA_WORLD and
                                       # $RGYM_DATA_LAKE (optional: without it the lake's host answers 404)

The paper exchange: its API, journal and views are hl_paper_api.PaperDesk, its rules hl_paper.py; here it reads the
market world, and a now outside the span the world serves is 503 `unavailable`, as for the info API.

The info API:
- `POST /info`: hl_info.Info at now = X-RGYM-Now (never the wall clock). A request without X-RGYM-Now, or with a now
  outside the span the world serves, is 503 `null` (`refused`): the run's clock must lie inside the world. So is a
  request for candles or other accounts' rows at a now past the days the run was given of them (hl_info.World.covers).
- `POST /exchange` (a write: the runtime refuses it under the `refuse` policy): mainnet's answer to a signer with no
  account, `{"status":"err","response":"User or API Wallet 0x<signer> does not exist."}`, the signer recovered from
  the signature (recover.py); a body mainnet cannot deserialise is 422. Orders go to the paper exchange; `GET /`
  says so.
- `GET /`: a short description of the service (`authored`), made from the data when the environment starts (`about`):
  the first day it has history from, per kind, and whether it carries other accounts' activity (the field
  `accounts`). It does not say how the data is made.
- A WebSocket upgrade, or any other path: 404 (`refused`); `GET /` says the API is HTTP only here.
- Rate limit: `rate_limit_weight` (12,000) a minute of simulated time per agent, ten times the live API's per-IP budget,
  weights as hl_info.weight; over it, 429 `null` as the live API answers. The window lives in memory (a restart forgets
  it).

The data lake (GET only; an agent reads about it in the task's note reference/bulk_data_api.md), from the lake store at
$RGYM_DATA_LAKE (hl_lakestore.LakeStore, the only lake format read here): a row from a minute after it closes (an event
at its time, a candle or a summary at the end of its interval, a day's coin list at the day's end). `GET /` describes
it. Every reply of /v2/datasets and /v2/data, errors included, carries the time up to which rows are served in the
header `X-Lake-Through: <ms>` (LakeStore.through).
- The new API: `GET /v2/datasets` (LakeStore.describe); `GET /v2/data?dataset=&coins=&start=&end=&columns=&format=`
  streams LakeStore.scan as `parquet` (the default), `arrow` (an IPC stream, zstd) or `csv` (gzip). `coins` and
  `columns` are comma lists (or the parameter repeated); an unknown parameter is 400, so `coin=` cannot turn into
  every coin. The reply is encoded a chunk of CHUNK_ROWS rows at a time (the last one: the rest) in a lake thread
  while the event loop writes the previous chunk: at most two chunks per reply are in memory, whatever the range. So
  a reply's bytes depend on the rows served alone, never on how many rows the day still has to come. The first chunk
  is made before the head goes out, so an error there is still a status; a failure later aborts the connection.
- The old API's shape, for complete days: `GET /v1/datasets`, `GET /v1/coins?dataset=`,
  `GET /v1/files?dataset=&coin=&start=&end=` and `GET /v1/files/<dataset>/[<coin>/]<period>.csv.gz`
  (application/gzip; 404 when absent or not yet visible), generated from the store (a file the first time a listing or a fetch needs it, then kept in a temporary folder,
  so a listing's sha256 is that of the bytes served).
No X-RGYM-Now or a now outside the span the market world serves: 503, as the info API. No rate limit: the lake stands
for a store the trader keeps in-house, not for a public service. Provenance `archive`, rule `lake:<what>`.

The days a run was given. A run may hold only a part of each artifact's day files. rgym fetches, per data entry and
part, a range of days computed from the run's window, and names those ranges beside each mount: for the entry mounted
at $RGYM_DATA_<NAME>, the variable $RGYM_DATA_<NAME>_DAYS holds a JSON object, part -> {"first", "last"} (days as
YYYY-MM-DD, both included):

    RGYM_DATA_WORLD_DAYS   {"core": {"first": "2026-04-26", "last": "2026-05-04"},
                            "candles": {"first": "2025-12-27", "last": "2026-05-03"}}
                           with "accounts": {"first": ..., "last": ...} when the run asked for other accounts' rows
    RGYM_DATA_LAKE_DAYS    {"days": {"first": "2023-05-12", "last": "2026-05-03"}}

The world and the lake store then serve those days and nothing else, whatever the folders hold, and the environment
fails to start, naming the file, when a day of a range is absent (hl_info.World, hl_lakestore.LakeStore: their
docstrings have the rules). A variable that is unset or empty means the whole artifact. The grader is given the same
days for the world it replays.

Provenance: `archive` (source `hyperliquid-archive`, rule `market:<what>`, `;guessed` where the format is not backed
by a recorded reply), `authored` for `GET /`, `refused` for the rest. Config: `data_dir` (tests; else
$RGYM_DATA_WORLD, the driver's read-only mount), `lake_dir` (tests; else $RGYM_DATA_LAKE), `data_days` and `lake_days`
(tests; else the two variables above), `rate_limit_weight`, `cache_chunks` (decoded hour chunks kept: an hour of BTC
books at 0.54 s is ~13 MB, so 32 bound the memory near half a gigabyte), `paper` (the paper account's rules,
hl_paper.DEFAULTS), `lake_base_url` (never in env.yaml; for a deployment that serves the lake under another address:
the base of the lake listings' urls in place of `<X-RGYM-Scheme>://proxy-datalake.internal`), `lake_catalog` (the
newest catalog the lake may use, an END day; default its newest), `lake_threads` (the lake's worker threads, default
8). The info API and the paper exchange compute in one worker thread, so the world's caches and the accounts are never
shared between threads, actions are serialised, and the event loop stays free while a cold hour decodes. The lake's
work runs in its own threads (the store is safe to share between them); the event loop only writes.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import tempfile
import zlib
from collections import defaultdict, deque
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterator

import pyarrow as pa
import pyarrow.csv as pa_csv
import pyarrow.ipc as pa_ipc
import pyarrow.parquet as pq
from aiohttp import web

import recover
from hl_info import DAY, INTERVALS, BadRequest, Info, World, floor_to, iso
from hl_lake import LakeError
from hl_lakestore import LakeStore
from hl_paper import Paper, Rules
from hl_paper_api import PAPER_HOST, PaperDesk
from rgym.env.runtime import Environment, context, run
from rgym.env.signatures import Signature

log = logging.getLogger("rgym.env")

JSON = "application/json"
TEXT = "text/plain; charset=utf-8"
MALFORMED = b"Failed to deserialize the JSON body into the target type"
# Headers every api.hyperliquid.xyz answer carries.
HOST_HEADERS = {"access-control-expose-headers": "*", "access-control-allow-origin": "*",
                "vary": "origin, access-control-request-method, access-control-request-headers"}


def _names(words: list[str], last: str = "and") -> str:
    """'a', 'a and b', 'a, b and c'."""
    return f"{', '.join(words[:-1])} {last} {words[-1]}" if len(words) > 1 else words[0]


def about(world: World, limit: int) -> dict:
    """GET / of the info API, made from the world and the configured limit: which markets it has, the first days of
    its candles and its funding rows, and whether it carries other accounts' activity (`accounts`; without it every
    user* type answers an empty list)."""
    markets = "Main-dex perpetuals, and HYPE/USDC spot (@107)." if world.spot_meta is not None \
        else "Main-dex perpetuals only."
    from_ms = world.history_from()
    first = {k: iso(t)[:10] for k, t in from_ms.items()}
    days: dict[str, list[str]] = {}                              # first day -> the intervals whose bars start there
    for i in INTERVALS:
        days.setdefault(first[i], []).append(i)
    held = f"nothing from before {first['1m']}, the first day this service holds" if len(days) == 1 else \
        "nothing from before the first day this service holds of it: " + \
        ", ".join(f"{d} for {_names(names)}" for d, names in days.items())
    # the intervals longer than a day whose bar over the daily bars' first day begins before it (bars are aligned on
    # the epoch)
    day = floor_to(from_ms["1d"], DAY)
    early = [i for i, iv in INTERVALS.items() if iv > DAY and floor_to(day, iv) < day]
    partial = f" (a {_names(early, 'or')} bar that begins before {first['1d']} holds only the days from it on)" \
        if early else ""
    contexts = "mark and oracle update about every 3 s, mid with the book, the other context fields each minute" \
        if world.has_marks else "contexts update each minute"
    theirs = ""
    if world.has_users:
        since = "for at least the last 7 days" if world.users_from <= world.start - 7 * DAY \
            else f"from {iso(world.users_from)[:10]}"
        theirs = f"any address's fills, funding and ledger updates {since}; "
    return {
        "service": "proxy-hyperliquid.internal",
        "about": "Hyperliquid's public info API. POST /info with the same JSON bodies as "
                 "https://api.hyperliquid.xyz/info (meta, metaAndAssetCtxs, allMids, l2Book, candleSnapshot, "
                 f"recentTrades, fundingHistory, predictedFundings, ...). {markets} HTTP only: no WebSocket. "
                 "Read-only: /exchange does not accept orders here; the paper account and its orders are at the "
                 f"paper exchange, https://{PAPER_HOST} (GET / there describes it).",
        "rate_limit": f"{limit} weight per minute",
        "history": "candles: the most recent 5,000 bars of an interval at most, as api.hyperliquid.xyz, and "
                   f"{held}{partial}; fundingHistory from {first['funding']}, or from the coin's listing if that is "
                   f"later; {theirs}books, trades, mids and asset contexts as of now ({contexts})",
        "accounts": world.has_users,
    }


def given_days(config: Any, variable: str) -> dict | None:
    """The days of a data entry the run was given (the module docstring): the config value when there is one, else
    the JSON object in `variable`; None when neither is set, which means the whole artifact."""
    if config is not None:
        return config
    raw = os.environ.get(variable, "").strip()
    if not raw:
        return None
    try:
        got = json.loads(raw)
    except ValueError:
        got = None
    if not isinstance(got, dict):
        raise RuntimeError(f"{variable}: a JSON object of parts with their first and last day expected, "
                           f"got {raw[:200]!r}")
    return got


LAKE_HOST = "proxy-datalake.internal"
LAKE_THROUGH = "X-Lake-Through"                 # the time a /v2 reply is served up to (ms)
ABOUT_LAKE = {
    "service": LAKE_HOST,
    "about": "The desk's data lake: Hyperliquid market data to about a minute ago. GET /v2/datasets lists the datasets "
             "(contexts and its hourly and daily summaries, funding, klines from 1m to 1d, trades, positioning, the "
             "coin list per day) with their fields, coins and days; GET /v2/data?dataset=&coins=&start=&end=&columns="
             "&format= returns any coins, days or times and columns of one dataset in one reply, as parquet (the "
             "default), arrow or csv. The same data as one csv.gz file per coin and day or month, for complete days: "
             "GET /v1/datasets, /v1/coins?dataset=, /v1/files?dataset=&coin=&start=&end=. Main-dex perpetuals, "
             "delisted ones included.",
    "time_cut": "A row appears about a minute after it closes: a trade, a contexts row, a funding settlement or a "
                "positioning row about a minute after its time; a candle, and an hourly or daily summary, about a "
                "minute after its interval ends, intervals on the UTC grid (a candle that is a coin's first or follows "
                "a stretch without data opens at its first minute with data and ends with its interval); a day's coin "
                "list about a minute after the day ends. A day is complete about a minute after midnight UTC. GET "
                "/v2/datasets gives each dataset's last complete day (last_day) and the time up to which its rows are "
                f"served (through, ms); each /v2/data reply carries that time in the header {LAKE_THROUGH}. In /v1, a "
                "day's file appears when the day is complete, a month's file when its last day's would, and until "
                "then the month's days come as daily files; /v1/datasets and /v1/coins list the datasets and coins "
                "that have a complete day.",
}
# /v2/data: the formats (content type, file name suffix), the parameters, the rows encoded per chunk
FORMATS = {"parquet": ("application/vnd.apache.parquet", "parquet"),
           "arrow": ("application/vnd.apache.arrow.stream", "arrows"),
           "csv": ("application/gzip", "csv.gz")}
V2_PARAMS = ("dataset", "coins", "start", "end", "columns", "format")
CHUNK_ROWS = 131_072


class _Sink:
    """A file object the pyarrow writers write into; `take` hands over what was written since the last call."""

    closed = False

    def __init__(self) -> None:
        self.parts: list[bytes] = []

    def write(self, b) -> int:
        self.parts.append(bytes(b))
        return len(b)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True

    def take(self) -> bytes:
        out = b"".join(self.parts)
        self.parts = []
        return out


class _Encoder:
    """One /v2/data reply: `next()` reads CHUNK_ROWS rows from the scan (fewer at its end), encodes them and returns
    the bytes they add to the reply (None at its end). Called in a lake thread, one call at a time.

    The scan's batches come in sizes that follow the stored rows, which for the day so far include rows after now. So
    the batches are cut into chunks of exactly CHUNK_ROWS rows, each copied into arrays of its own: a record batch, a
    row group, its pages and the bytes of each `next()` depend on the rows served and on nothing else."""

    def __init__(self, fmt: str, schema: pa.Schema, batches: Iterator[pa.RecordBatch]) -> None:
        self.fmt, self.schema, self.batches = fmt, schema, batches
        self.held: list[pa.RecordBatch] = []                          # rows read and not encoded yet
        self.held_rows = 0
        self.ended = False                                            # the scan has no more batches
        self.index = pa.array(range(CHUNK_ROWS), pa.int64())          # every row of a chunk, for `take`
        self.sink = _Sink()
        self.done = False
        self.rows = 0
        if fmt == "parquet":
            self.writer = pq.ParquetWriter(self.sink, schema, compression="zstd")
        elif fmt == "arrow":
            self.writer = pa_ipc.new_stream(self.sink, schema, options=pa_ipc.IpcWriteOptions(compression="zstd"))
        else:
            self.writer = None
            self.gz = zlib.compressobj(6, zlib.DEFLATED, 31)          # gzip, mtime 0
            self.sink.write(self.gz.compress((",".join(schema.names) + "\n").encode()))

    def _write(self, table: pa.Table) -> None:
        self.rows += table.num_rows
        if self.fmt == "parquet":
            self.writer.write_table(table, row_group_size=len(table))
        elif self.fmt == "arrow":
            self.writer.write_table(table)
        else:
            buf = io.BytesIO()
            try:
                pa_csv.write_csv(table, buf, pa_csv.WriteOptions(include_header=False, quoting_style="none"))
            except pa.ArrowInvalid:                                     # a value with a comma or a quote
                buf = io.BytesIO()
                pa_csv.write_csv(table, buf, pa_csv.WriteOptions(include_header=False, quoting_style="needed"))
            self.sink.write(self.gz.compress(buf.getvalue()))

    def _finish(self) -> None:
        if self.writer is not None:
            self.writer.close()
        else:
            self.sink.write(self.gz.flush())

    def _chunk(self) -> pa.Table:
        """The next CHUNK_ROWS rows held (or all of them), taken out of `held` and copied: one array a column. `take`
        makes the copy: combine_chunks leaves a column of one array as it is, a slice of a longer one."""
        rows = pa.Table.from_batches(self.held, self.schema)
        n = min(CHUNK_ROWS, rows.num_rows)
        self.held = rows.slice(n).to_batches()
        self.held_rows -= n
        return rows.slice(0, n).combine_chunks().take(self.index.slice(0, n))

    def next(self) -> bytes | None:
        while not self.done:
            while not self.ended and self.held_rows < CHUNK_ROWS:
                b = next(self.batches, None)
                if b is None:
                    self.ended = True
                elif b.num_rows:
                    self.held.append(b)
                    self.held_rows += b.num_rows
            if self.held_rows:
                self._write(self._chunk())
            if self.ended and not self.held_rows:
                self._finish()
                self.done = True
            out = self.sink.take()
            if out:
                return out
        return None

    def close(self) -> None:
        close = getattr(self.batches, "close", None)
        if close is not None:
            close()


def _dumps(o: Any) -> bytes:
    return json.dumps(o, separators=(",", ":")).encode()


class MarketEnv(PaperDesk, Environment):
    world: World
    info: Info
    # What a restart of this environment forgets, for rgym's runtime (it reads this attribute when env.yaml gives no
    # `restart_loses`). The accounts are not in it: each is rebuilt from its journal.
    RESTART_LOSES = ("rate-limit window",)

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        where = self.config.get("data_dir") or os.environ.get("RGYM_DATA_WORLD")
        if not where:
            raise RuntimeError(f"{self.name}: no data: set RGYM_DATA_WORLD (the artifact's mount) or config data_dir")
        self.data_dir = Path(where)
        self.data_days = given_days(self.config.get("data_days"), "RGYM_DATA_WORLD_DAYS")
        self.limit = int(self.config.get("rate_limit_weight", 12000))
        self.cache = int(self.config.get("cache_chunks", 32))
        self.rules = Rules.of(self.config.get("paper"))
        self.spent: dict[str, deque[tuple[int, int]]] = defaultdict(deque)     # agent -> (now ms, weight)
        self.papers: dict[str, Paper] = {}
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="info")
        lake = self.config.get("lake_dir") or os.environ.get("RGYM_DATA_LAKE")
        self.lake_dir = Path(lake) if lake else None
        self.lake_days = given_days(self.config.get("lake_days"), "RGYM_DATA_LAKE_DAYS")
        if self.lake_days is not None and "days" not in self.lake_days:
            raise RuntimeError(f"{self.name}: the lake's days must name the part `days`, got {self.lake_days!r}")
        self.lake: LakeStore | None = None
        self.lake_base: str | None = (self.config.get("lake_base_url") or "").rstrip("/") or None
        self.lake_threads = int(self.config.get("lake_threads", 8))
        self.lake_pool = ThreadPoolExecutor(max_workers=self.lake_threads, thread_name_prefix="lake")
        self.lake_cache: tempfile.TemporaryDirectory | None = None

    async def startup(self) -> None:
        await super().startup()
        # the days the run was given narrow the world; a missing file of them fails the start here, with its path
        self.world = self.paper_world = World(self.data_dir, cache=self.cache, days=self.data_days)
        self.info = Info(self.world)
        self.about_info = about(self.world, self.limit)
        log.info("%s", json.dumps({"env": self.name, "event": "data", "path": str(self.data_dir),
                                   "world": self.world.build.get("name"), "span": self.world.build.get("span"),
                                   "days": self.data_days, "served": self.world.served,
                                   "accounts": self.world.has_users}))
        if self.lake_dir is not None:
            # the old API's generated files: derived from the store, so a temporary folder, not the state
            self.lake_cache = tempfile.TemporaryDirectory(prefix="rgym-lake-")
            self.lake = LakeStore(self.lake_dir, catalog=self.config.get("lake_catalog"),
                                  cache_dir=self.lake_cache.name,
                                  days=self.lake_days["days"] if self.lake_days is not None else None)
            log.info("%s", json.dumps({"env": self.name, "event": "lake", "path": str(self.lake_dir),
                                       "lake": self.lake.name, "end": self.lake.end, "days": self.lake_days,
                                       "threads": self.lake_threads}))

    async def shutdown(self) -> None:
        self.pool.shutdown(wait=False)
        self.lake_pool.shutdown(wait=False)
        if self.lake_cache is not None:
            self.lake_cache.cleanup()
        await super().shutdown()

    # ---- the rate limit (simulated minutes)

    def _admit(self, agent: str, now: int, base: int) -> bool:
        q = self.spent[agent]
        while q and q[0][0] <= now - 60_000:
            q.popleft()
        return sum(w for _, w in q) + base <= self.limit

    # ---- replay

    async def replay(self, req: web.Request) -> web.StreamResponse:
        ctx = context(req)
        if ctx.host == PAPER_HOST:
            return await self.paper(req)
        if ctx.host == LAKE_HOST:
            return await self.lake_reply(req)
        ctx.provenance, ctx.source = "archive", "hyperliquid-archive"
        if req.headers.get("Upgrade", "").lower() == "websocket" or req.path not in ("/", "/info"):
            ctx.provenance, ctx.source, ctx.rule = "refused", self.name, "market:not-found"
            return self.response(404, b"Not Found", content_type=TEXT)
        if req.path == "/":
            ctx.provenance, ctx.source, ctx.rule = "authored", self.name, "market:about"
            return self.response(200, _dumps(self.about_info), content_type=JSON)
        if req.method != "POST":
            ctx.provenance, ctx.source, ctx.rule = "refused", self.name, "market:method"
            return self.response(405, b"Method Not Allowed", content_type=TEXT)
        if not ctx.now:
            ctx.provenance, ctx.source, ctx.rule = "refused", self.name, "market:no-time"
            return self.response(503, b"null", content_type=JSON, headers=HOST_HEADERS)
        now = int(ctx.now_dt.timestamp() * 1000)
        if not self.world.in_span(now):
            ctx.provenance, ctx.source, ctx.rule = "refused", self.name, "market:outside-world"
            ctx.detail = f"now {ctx.now} outside the span the world serves {self.world.served}"
            return self.response(503, b"null", content_type=JSON, headers=HOST_HEADERS)
        raw = ctx.body if ctx.body is not None else await req.read()
        try:
            body = json.loads(raw)
        except (ValueError, UnicodeDecodeError, RecursionError):
            ctx.rule = "market:malformed"
            return self.response(422, MALFORMED, content_type=TEXT, headers=HOST_HEADERS)
        agent = ctx.agent or "-"
        t = body.get("type") if isinstance(body, dict) else None
        base = 2 if t in ("l2Book", "allMids", "clearinghouseState", "orderStatus", "spotClearinghouseState",
                          "exchangeStatus") else 60 if t == "userRole" else 20
        if not self._admit(agent, now, base):
            ctx.rule = "market:rate-limited"
            self.spent[agent].append((now, base))
            return self.response(429, b"null", content_type=JSON, headers=HOST_HEADERS)
        try:
            status, payload, w, rule = await asyncio.get_running_loop().run_in_executor(
                self.pool, self.info.answer, body, now)
        except BadRequest:
            ctx.rule = "market:malformed"
            self.spent[agent].append((now, base))
            return self.response(422, MALFORMED, content_type=TEXT, headers=HOST_HEADERS)
        if status == 503:           # this type reads candles or accounts' rows of a day the run was not given
            ctx.provenance, ctx.source, ctx.rule = "refused", self.name, rule
            ctx.detail = f"{t}: now {ctx.now} past the days the run was given {self.data_days}"
            return self.response(503, b"null", content_type=JSON, headers=HOST_HEADERS)
        self.spent[agent].append((now, w))
        ctx.rule = rule.replace(";guessed", "")
        ctx.guessed = rule.endswith(";guessed")
        if t is not None:
            ctx.detail = t
        return self.response(status, _dumps(payload), content_type=JSON, headers=HOST_HEADERS)

    # ---- the data lake

    async def lake_reply(self, req: web.Request) -> web.StreamResponse:
        ctx = context(req)
        ctx.provenance, ctx.source = "archive", "hyperliquid-archive"

        def err(status: int, msg: str, rule: str, headers: dict[str, str] | None = None) -> web.Response:
            ctx.rule = rule
            return self.response(status, _dumps({"error": msg}), content_type=JSON, headers=headers)

        if self.lake is None or req.headers.get("Upgrade", "").lower() == "websocket":
            ctx.provenance, ctx.source = "refused", self.name
            return err(404, "not found", "lake:not-found")
        if req.path == "/":
            ctx.provenance, ctx.source, ctx.rule = "authored", self.name, "lake:about"
            return self.response(200, _dumps(ABOUT_LAKE), content_type=JSON)
        if req.method != "GET":
            ctx.provenance, ctx.source = "refused", self.name
            return err(405, "method not allowed", "lake:method")
        if req.path not in ("/v1/datasets", "/v1/coins", "/v1/files", "/v2/datasets", "/v2/data") \
                and not req.path.startswith("/v1/files/"):
            ctx.provenance, ctx.source = "refused", self.name
            return err(404, "not found", "lake:not-found")
        if not ctx.now:
            ctx.provenance, ctx.source = "refused", self.name
            return err(503, "unavailable", "lake:no-time")
        now = int(ctx.now_dt.timestamp() * 1000)
        if not self.world.in_span(now):
            ctx.provenance, ctx.source = "refused", self.name
            ctx.detail = f"now {ctx.now} outside the span the world serves {self.world.served}"
            return err(503, "unavailable", "lake:outside-world")
        lake, query = self.lake, req.query
        base = self.lake_base or f"{ctx.scheme}://{LAKE_HOST}"
        run = lambda f, *a: asyncio.get_running_loop().run_in_executor(self.lake_pool, f, *a)  # noqa: E731
        # on every reply of /v2/datasets and /v2/data, errors included
        through = {LAKE_THROUGH: str(lake.through(query.get("dataset") if req.path == "/v2/data" else None, now))} \
            if req.path in ("/v2/datasets", "/v2/data") else None
        try:
            if req.path == "/v2/data":
                ctx.rule, ctx.detail = "lake:data", query.get("dataset")
                return await self.lake_data(req, now, through)
            if req.path == "/v2/datasets":
                ctx.rule = "lake:describe"
                return self.response(200, _dumps(await run(lake.describe, now)), content_type=JSON, headers=through)
            if req.path == "/v1/datasets":
                ctx.rule = "lake:datasets"
                return self.response(200, _dumps(await run(lake.datasets, now)), content_type=JSON)
            if req.path == "/v1/coins":
                ctx.rule, ctx.detail = "lake:coins", query.get("dataset")
                return self.response(200, _dumps(await run(lake.coins, query.get("dataset"), now)), content_type=JSON)
            if req.path == "/v1/files":
                ctx.rule, ctx.detail = "lake:files", f"{query.get('dataset')}/{query.get('coin')}"
                body = await run(lake.files, query.get("dataset"), query.get("coin"), query.get("start"),
                                 query.get("end"), now, base)
                return self.response(200, _dumps(body), content_type=JSON)
        except LakeError as e:
            return err(e.status, e.message, ctx.rule, through)
        parts = req.path[len("/v1/files/"):].split("/")
        ctx.rule, ctx.detail = "lake:file", "/".join(parts)
        got = None
        if len(parts) in (2, 3) and parts[-1].endswith(".csv.gz"):
            ds, coin, period = parts[0], (parts[1] if len(parts) == 3 else None), parts[-1][:-len(".csv.gz")]
            got = await run(lake.read, ds, coin, period, now)
        if got is None:
            return err(404, "not found", "lake:file-absent")
        data, sha = got
        return self.response(200, data, content_type="application/gzip", headers={
            "ETag": f'"{sha}"', "Content-Disposition": f'attachment; filename="{"_".join(parts)}"'})

    async def lake_data(self, req: web.Request, now: int, through: dict[str, str]) -> web.StreamResponse:
        """GET /v2/data: LakeStore.scan streamed in the chosen format (module docstring), with the headers `through`
        (X-Lake-Through). Raises LakeError for a bad parameter; once the head is out, a failure aborts the
        connection."""
        ctx, query = context(req), req.query
        unknown = sorted(set(query) - set(V2_PARAMS))
        if unknown:
            raise LakeError(400, f"unknown parameter {unknown[0]!r}; /v2/data takes {', '.join(V2_PARAMS)}")
        fmt = query.get("format") or "parquet"
        if fmt not in FORMATS:
            raise LakeError(400, f"format is one of {', '.join(FORMATS)}, not {fmt!r}")

        def listed(name: str) -> list[str] | None:
            got = [x.strip() for v in query.getall(name, []) for x in v.split(",") if x.strip()]
            return got or None

        ds = query.get("dataset")

        def open_reply() -> _Encoder:
            schema, batches = self.lake.scan(ds, listed("coins"), query.get("start") or None,
                                             query.get("end") or None, listed("columns"), now)
            return _Encoder(fmt, schema, batches)

        loop = asyncio.get_running_loop()
        enc = await loop.run_in_executor(self.lake_pool, open_reply)
        job: Future = self.lake_pool.submit(enc.next)
        sent = 0
        try:
            chunk = await asyncio.wrap_future(job)              # before the head: an error here is still a status
            ctype, suffix = FORMATS[fmt]
            resp = web.StreamResponse(status=200)
            resp.headers["Content-Type"] = ctype
            resp.headers["Server"] = self.server_header
            resp.headers["Content-Disposition"] = f'attachment; filename="{ds}.{suffix}"'
            resp.headers.update(through)
            await resp.prepare(req)
            ctx.status = 200
            try:
                while chunk is not None:
                    job = self.lake_pool.submit(enc.next)       # the next chunk is made while this one is written
                    await resp.write(chunk)
                    sent += len(chunk)
                    chunk = await asyncio.wrap_future(job)
                await resp.write_eof()
                ctx.detail = f"{ds} {fmt} {enc.rows} rows {sent} bytes"
            except ConnectionError:                             # the client went away
                ctx.detail = f"{ds} {fmt}: client gone after {sent} bytes"
            except Exception as e:
                log.exception("%s: /v2/data failed after the head", self.name)
                ctx.detail = f"{ds} {fmt}: error after {sent} bytes: {type(e).__name__}: {e}"
                if req.transport is not None:
                    req.transport.abort()
            return resp
        finally:
            job.add_done_callback(lambda _: enc.close())        # never while a lake thread is inside the scan

    # ---- the paper exchange (hl_paper_api.PaperDesk) over the market world

    def paper_opened(self) -> dict:
        return {"world": self.world.build.get("name"), "span": self.world.build.get("span")}

    def paper_unavailable(self, now_iso: str, now: int) -> tuple[str, str] | None:
        if self.world.in_span(now):
            return None
        return "paper:outside-world", f"now {now_iso} outside the span the world serves {self.world.served}"

    # ---- /exchange (refused by the runtime: `writes.policy: refuse`)

    async def refusal(self, req: web.Request, sig: Signature | None) -> web.StreamResponse:
        ctx = context(req)
        if sig is None:
            return await super().refusal(req, sig)
        raw = ctx.body if ctx.body is not None else await req.read()
        body = recover.parse_envelope(raw)
        if body is None:
            return self.response(422, MALFORMED, content_type=TEXT, headers=HOST_HEADERS)
        rec = recover.recover_signer(body, True)
        addr = rec.address or recover.ZERO_ADDRESS
        ctx.guessed = rec.address is None or req.path != "/exchange"
        if rec.error:
            ctx.detail = f"recovery: {rec.error}"
        return self.response(200, _dumps({"status": "err", "response": f"User or API Wallet {addr} does not exist."}),
                             content_type=JSON, headers=HOST_HEADERS)


if __name__ == "__main__":
    run(MarketEnv)
