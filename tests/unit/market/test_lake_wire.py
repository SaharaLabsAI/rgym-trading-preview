"""The lake store on the wire, at proxy-datalake.internal: a committed store of made-up rows
(tests/fixtures/market/lake_store_tiny/from_trades) served beside the committed two-coin market world
(tests/fixtures/market/world_two_coins, 2026-06-24). The self-description, the old routes' listings and files, 400 and
404, no rate limit, and 503 outside the world. (/v2, the chunked replies and `lake_base_url` are
test_lake_api_v2.py's.)

The store's rows: every dataset for 2026-05-30 to 2026-06-01, converted once from an old-format lake of two coins,
AAA and BBB, whose trades come from three source formats with both seams between them. Funding has May as one file
and June's one day as a day file."""
import csv
import gzip
import io

from hl_support import LAKE_STORES, WORLD, env_spec


def rows_of(data: bytes) -> list[dict]:
    return list(csv.DictReader(io.StringIO(gzip.decompress(data).decode())))


async def test_the_wire_on_the_converted_lake(tmp_path):
    from market_env import MarketEnv
    from rgym.env.conformance import running
    spec = env_spec(data_dir=str(WORLD), lake_dir=str(LAKE_STORES / "from_trades"), lake_threads=2)
    async with running(MarketEnv, spec, mode="sim", state_dir=tmp_path / "state") as h:
        get = lambda path, now="2026-06-24T06:00:00.000000Z": h.request("GET", "proxy-datalake.internal", path, now=now)  # noqa: E731
        r = await get("/")
        about = (await r.read()).decode().lower()
        assert r.status == 200 and not any(w in about for w in ("replay", "archive", "simulat", "recorded", "historical", "2026"))
        r = await get("/v1/datasets")
        body = await r.json()
        assert r.status == 200 and body["datasets"]["klines_1h"]["coins"] == 2 and r.headers["X-RGYM-Provenance"] == "archive"
        r = await get("/v1/files?dataset=funding&coin=AAA&start=2026-05-01")
        files = (await r.json())["files"]
        assert [f["period"] for f in files] == ["2026-05", "2026-06-01"]       # May's file; June's days
        r = await get(files[1]["url"].replace("https://proxy-datalake.internal", ""))
        assert r.status == 200 and r.headers["Content-Type"] == "application/gzip"
        assert len(rows_of(await r.read())) == 2
        r = await get("/v1/files?dataset=nope&coin=AAA", now="2026-06-24T06:01:00.000000Z")
        assert r.status == 400
        r = await get("/v1/files/trades/AAA/2026-06-30.csv.gz", now="2026-06-24T06:01:00.000000Z")
        assert r.status == 404
        for _ in range(700):                                                    # no rate limit
            assert (await get("/v1/datasets", now="2026-06-24T06:01:00.000000Z")).status == 200
        assert (await get("/v1/datasets", now="2026-06-25T00:00:00.000000Z")).status == 503   # outside the world
