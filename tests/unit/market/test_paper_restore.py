"""The paper exchange started on a restored state, as a run that is continued or forked starts it
(hl_paper_api.PaperDesk.check_restored): every account rebuilt from its journal to its saved view's time matches the
view, the restored exchange answers as the original, the check journals nothing and leaves the accounts unbuilt, and a
world that is not the parent's fails it."""
import asyncio
import json

from hl_support import D24, H, env_spec, write_world

from rgym.env.conformance import assert_restart_equivalence, extract_snapshot, running
from rgym.env.runtime import RESTORED

T = D24 + 5 * H                                                            # 2026-06-24 05:00
HOST = "proxy-papertrade.internal"
LINEAGE = {"parent": "e-1", "checkpoint": "ck-1", "t_ns": 0}


def at(t: str) -> str:
    return f"2026-06-24T{t}.000000Z"


def spec_on(root) -> dict:
    return env_spec(data_dir=str(root))


def world(tmp_path, name="world", ask="100.1"):
    return write_world(tmp_path / name, books=[("AAA", T, [("99.9", "3")], [(ask, "3")])],
                       trades=[("AAA", T + H, "99.0", "1", "A")])


def make(spec):
    from market_env import MarketEnv
    return lambda d: MarketEnv(spec, mode="sim", state_dir=d, agent="a0", episode="e-test")


async def trade(h) -> None:
    """A fill, a resting order, then a refused order and a refused cancel: the view stays at the resting order's time."""
    post = lambda path, body, now: h.request("POST", HOST, path, data=json.dumps(body),  # noqa: E731
                                             headers={"Content-Type": "application/json"}, now=now)
    assert (await post("/v1/orders", {"coin": "AAA", "side": "buy", "size": "1", "type": "market"},
                       at("05:00:01"))).status == 201
    assert (await post("/v1/orders", {"coin": "AAA", "side": "buy", "size": "1", "type": "limit", "limit_px": "99.5"},
                       at("05:00:02"))).status == 201
    assert (await post("/v1/orders", {"coin": "AAA", "side": "buy", "size": "1", "type": "limit", "limit_px": "9"},
                       at("05:00:03"))).status == 422
    assert (await h.request("DELETE", HOST, "/v1/orders/99", now=at("05:00:04"))).status == 404
    assert (await h.request("GET", HOST, "/v1/account", now=at("05:30:00"))).status == 200


async def test_a_restored_exchange_checks_its_accounts_and_answers_as_the_original(tmp_path):
    spec = spec_on(world(tmp_path))
    got = await assert_restart_equivalence(make(spec), tmp_path / "state", setup=trade, requests=[
        ("GET", HOST, "/v1/account", {"now": at("06:30:00")}),          # the resting buy has filled on the 06:00 trade
        ("GET", HOST, "/v1/orders?status=all", {"now": at("06:30:00")}),
        ("GET", HOST, "/v1/fills", {"now": at("06:30:00")})])
    assert got["restored"]["state"] == "ok" and "1 of 1" in got["restored"]["detail"]
    assert got["answers"][0][2]["positions"][0]["size"] == "2" and len(got["answers"][2][2]["fills"]) == 2
    a, b = tmp_path / "state" / "a0", tmp_path / "state-restored" / "a0"
    assert (a / "journal.jsonl").read_bytes() == (b / "journal.jsonl").read_bytes()     # nothing journaled
    assert len((b / "journal.jsonl").read_text().splitlines()) == 4
    assert json.loads((b / "account.json").read_text())["as_of"] == "2026-06-24T05:00:02.000Z"


async def test_the_check_leaves_the_accounts_to_the_first_request(tmp_path):
    spec = spec_on(world(tmp_path))
    async with running(make(spec)(tmp_path / "state")) as h:
        await trade(h)
        snap = await (await h.client.get("/rgym/snapshot")).read()
    dest = extract_snapshot(snap, tmp_path / "restored")
    (dest / RESTORED).write_text(json.dumps(LINEAGE))
    view = (dest / "a0" / "account.json").read_bytes()
    env = make(spec)(dest)
    async with running(env) as h:
        res = await env.check_restored(LINEAGE)                 # the hook itself, beside the runtime's run of it
        assert res["ok"] is True and res["accounts"] == {"a0": "matches"}
        assert env.papers == {} and (dest / "a0" / "account.json").read_bytes() == view
        r = await h.request("GET", HOST, "/v1/account", now=at("05:30:00"))
        assert r.status == 200 and (await r.json())["open_orders"] == 1 and set(env.papers) == {"a0"}


async def test_a_world_that_is_not_the_parents_fails_the_check(tmp_path):
    async with running(make(spec_on(world(tmp_path)))(tmp_path / "state")) as h:
        await trade(h)
        snap = await (await h.client.get("/rgym/snapshot")).read()
    dest = extract_snapshot(snap, tmp_path / "restored")
    (dest / RESTORED).write_text(json.dumps(LINEAGE))
    other = spec_on(world(tmp_path, "other", ask="100.2"))      # the market buy fills at another price
    async with running(make(other)(dest)) as h:
        for _ in range(500):
            doc = await (await h.client.get("/rgym/health")).json()
            if doc["restored"]["state"] != "checking":
                break
            await asyncio.sleep(0.01)
    assert doc["ok"] is True and doc["restored"]["state"] == "failed"
    assert doc["restored"]["detail"].startswith("a0: ") and "saved" in doc["restored"]["detail"]
    assert json.loads((dest / ".rgym-restored.done.json").read_text())["state"] == "failed"
