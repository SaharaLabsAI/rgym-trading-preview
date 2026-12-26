"""The market environment's data lake on the lake store (envs/hyperliquid-market/market_env.py): a committed store
of made-up rows (tests/fixtures/market/lake_store_tiny/four_days) served beside the committed two-coin market world
(tests/fixtures/market/world_two_coins, 2026-06-24). /v2/data gives the same rows in each format and in several
chunks, cuts at now and answers bad parameters with 400; the old routes' listings describe the bytes they serve.

The store's rows: contexts, funding and the coin list for 2026-06-20 to 2026-06-23; AAA on all four days, BBB on the
first three, CCC on the last. A coin's day of contexts has 12 minute rows (hours 0, 7 and 23, four minutes each),
with no open interest at 07:01; a day of funding has three rows."""
import gzip
import hashlib
import io
from datetime import datetime, timezone

import pyarrow as pa
import pyarrow.csv as pa_csv
import pyarrow.ipc as pa_ipc
import pyarrow.parquet as pq

from hl_support import LAKE_STORES, WORLD, env_spec

EARLY, LATE = "2026-06-24T00:00:59.000000Z", "2026-06-24T06:00:00.000000Z"   # before and after 06-23 is complete
COLS = ["time", "mid_px", "funding", "open_interest"]


def ms(d: str) -> int:
    return int(datetime.fromisoformat(d).replace(tzinfo=timezone.utc).timestamp() * 1000)


def spec_of(**config) -> dict:
    return env_spec(data_dir=str(WORLD), lake_dir=str(LAKE_STORES / "four_days"), lake_threads=2, **config)


def decode(fmt: str, raw: bytes, schema: pa.Schema) -> pa.Table:
    if fmt == "parquet":
        return pq.read_table(io.BytesIO(raw))
    if fmt == "arrow":
        return pa_ipc.open_stream(raw).read_all()
    return pa_csv.read_csv(io.BytesIO(gzip.decompress(raw)),
                           convert_options=pa_csv.ConvertOptions(column_types=schema))


async def test_each_format_gives_the_same_rows_in_chunks(tmp_path, monkeypatch):
    import market_env
    from rgym.env.conformance import running
    monkeypatch.setattr(market_env, "CHUNK_ROWS", 10)                     # a reply of many chunks
    async with running(market_env.MarketEnv, spec_of(), mode="sim", state_dir=tmp_path / "state") as h:
        want = None
        for fmt in ("parquet", "arrow", "csv"):
            r = await h.request("GET", "proxy-datalake.internal", "/v2/data?dataset=contexts&coins=AAA,BBB&columns="
                                + ",".join(COLS) + f"&format={fmt}", now=LATE)
            assert r.status == 200 and r.headers["X-RGYM-Provenance"] == "archive"
            raw = await r.read()
            if fmt == "parquet":
                assert pq.ParquetFile(io.BytesIO(raw)).metadata.num_row_groups > 2
                want = decode(fmt, raw, None)
                assert want.schema.names == ["coin", "time", "funding", "open_interest", "mid_px"]   # the dataset's order
                assert want.num_rows == 12 * (4 + 3)
                assert want.column("open_interest").null_count == 7
                rows = want.to_pylist()
                assert rows == sorted(rows, key=lambda x: (x["time"] // 86_400_000, x["coin"], x["time"]))
            else:
                assert decode(fmt, raw, want.schema).equals(want), fmt
        r = await h.request("GET", "proxy-datalake.internal", "/v2/data?dataset=contexts_1h&format=arrow", now=LATE)
        hours = pa_ipc.open_stream(await r.read()).read_all()
        assert set(hours.column("coin").to_pylist()) == {"AAA", "BBB", "CCC"} and "mid_px_close" in hours.schema.names


async def test_the_time_cut_holds(tmp_path):
    from market_env import MarketEnv
    from rgym.env.conformance import running
    async with running(MarketEnv, spec_of(), mode="sim", state_dir=tmp_path / "state") as h:
        for now, last in ((EARLY, "2026-06-22"), (LATE, "2026-06-23")):
            r = await h.request("GET", "proxy-datalake.internal", "/v2/data?dataset=contexts&format=arrow&end=2026-12-31",
                                now=now)
            t = pa_ipc.open_stream(await r.read()).read_all()
            assert max(t.column("time").to_pylist()) == ms("2026-06-23T23:03:00")       # the last row there is
            assert int(r.headers["X-Lake-Through"]) == ms(now[:19]) - 60_000
            d = await (await h.request("GET", "proxy-datalake.internal", "/v2/datasets", now=now)).json()
            assert d["datasets"]["contexts"]["last_day"] == last
        for now, coins in ((EARLY, ["AAA", "BBB"]), (LATE, ["AAA", "BBB", "CCC"])):       # CCC's one day is 06-23
            r = await h.request("GET", "proxy-datalake.internal", "/v2/data?dataset=contexts&coins=CCC", now=now)
            assert r.status == 200 and pq.read_table(io.BytesIO(await r.read())).num_rows == 12
            r = await h.request("GET", "proxy-datalake.internal", "/v1/coins?dataset=contexts", now=now)
            assert [c["coin"] for c in (await r.json())["coins"]] == coins                # /v1: complete days


async def test_bad_parameters_are_400(tmp_path):
    from market_env import MarketEnv
    from rgym.env.conformance import running
    async with running(MarketEnv, spec_of(), mode="sim", state_dir=tmp_path / "state") as h:
        get = lambda q, now=LATE: h.request("GET", "proxy-datalake.internal", "/v2/data?" + q, now=now)  # noqa: E731
        for q in ("dataset=contexts&coin=AAA", "dataset=contexts&format=xlsx", "dataset=contexts&columns=time,nope",
                  "dataset=contexts&coins=ZZZ", "dataset=contexts&start=2026-6-1", "dataset=nope", "coins=AAA",
                  "dataset=universe&coins=AAA"):
            r = await get(q)
            assert r.status == 400 and "error" in await r.json(), q
        assert (await get("dataset=contexts", now="2026-06-25T00:00:00.000000Z")).status == 503   # outside the world
        assert (await h.request("GET", "proxy-datalake.internal", "/v2/nope", now=LATE)).status == 404


async def test_old_routes_listings_match_the_bytes_served(tmp_path):
    from market_env import MarketEnv
    from rgym.env.conformance import running
    base = "http://127.0.0.1:8090/datalake"
    async with running(MarketEnv, spec_of(lake_base_url=base + "/"), mode="sim",
                       state_dir=tmp_path / "state") as h:
        get = lambda path: h.request("GET", "proxy-datalake.internal", path, now=LATE)  # noqa: E731
        seen = 0
        for q in ("dataset=contexts&coin=AAA", "dataset=funding&coin=BBB", "dataset=universe&start=2026-06-22"):
            files = (await (await get(f"/v1/files?{q}")).json())["files"]
            assert files
            for f in files:
                assert f["url"].startswith(base + "/v1/files/")
                r = await get(f["url"][len(base):])
                raw = await r.read()
                assert r.status == 200 and r.headers["Content-Type"] == "application/gzip"
                assert hashlib.sha256(raw).hexdigest() == f["sha256"] and len(raw) == f["size"]
                assert len(gzip.decompress(raw).decode().splitlines()) == f["rows"] + 1
                seen += 1
        assert seen == 4 + 3 + 2
        assert (await get("/v1/files/contexts/AAA/2026-06-23.csv.gz")).status == 200
        r = await h.request("GET", "proxy-datalake.internal", "/v1/files/contexts/AAA/2026-06-23.csv.gz", now=EARLY)
        assert r.status == 404                                                 # not yet visible
