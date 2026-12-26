"""The market environment's info API (envs/hyperliquid-market/hl_info.py, market_env.py): the time cut on the
committed two-coin world (tests/fixtures/market/world_two_coins), a leak sweep with a determinism check on it and on
the committed world with marks and other accounts' rows (world_two_coins_users), the reply formats against reply
shapes of the live API (tests/fixtures/market/live/replies.json), and the wire (rate limit, span, /exchange, the
self-description).

The two-coin world, all made up: AAA trades on 06-23 at 10:00 and 23:59:59.9 and on 06-24 at 00:00:10, with books at
05:00:01, 05:30, 05:59:59.999 and 06:00:05; BBB trades once, in the day's last second; contexts exist for 00:00,
00:01 and 05:01; frozen 1h bars, 4h bars from 06-21 16:00 and 1d bars for ten days before; CCC is listed later."""
import json
import random
import re
from pathlib import Path

import pytest

from hl_support import A1, A2, A3, D23, D24, FIXTURES, H, M, WORLD, WORLD_ACCOUNTS, env_spec

from hl_info import BadRequest, Info, World

LIVE = json.loads((FIXTURES / "live" / "replies.json").read_text())


@pytest.fixture(scope="module")
def world() -> Path:
    return WORLD


def ask(info: Info, body: dict, now: int):
    return info.answer(body, now)[1]


def test_answers_cut_at_now(world):
    info = Info(World(world))
    book = lambda now: ask(info, {"type": "l2Book", "coin": "AAA"}, now)  # noqa: E731
    assert book(D24 + 5 * H + 500) is None                                   # before the first snapshot
    assert book(D24 + 5 * H + 2000)["time"] == D24 + 5 * H + 1000
    assert book(D24 + 6 * H + 10)["time"] == D24 + 6 * H - 1                 # this hour's first is later: the hour before
    assert book(D24 + 9 * H)["time"] == D24 + 6 * H + 5000                  # three hours on: the latest, at its own time
    meta, ctxs = ask(info, {"type": "metaAndAssetCtxs"}, D24 + 30_000)
    assert [u["name"] for u in meta["universe"]] == ["AAA", "BBB"]           # CCC is listed later
    assert "isDelisted" not in meta["universe"][1]                           # BBB is delisted today, not at now
    assert ctxs[0]["openInterest"] == "100.0" and ctxs[0]["dayBaseVlm"] == "7.0" and ctxs[0]["impactPxs"] == ["9.9", "10.1"]
    one = lambda now: ask(info, {"type": "candleSnapshot", "req": {"coin": "AAA", "interval": "1m", "startTime": D24}}, now)  # noqa: E731
    assert one(D24 + 5_000) == [{"t": D24, "T": D24 + M - 1, "s": "AAA", "i": "1m", "o": "11.0", "c": "11.0", "h": "11.0",
                                 "l": "11.0", "v": "0.0", "n": 0}]            # the trade at +10 s is not yet
    assert one(D24 + 15_000)[0]["c"] == "12.0" and one(D24 + 15_000)[0]["n"] == 1
    hourly = ask(info, {"type": "candleSnapshot", "req": {"coin": "AAA", "interval": "1h", "startTime": D23}}, D24 + 15_000)
    assert [(b["t"], b["o"], b["v"], b["n"]) for b in hourly if b["n"]] == [
        (D23 + 10 * H, "10.0", "5.0", 2), (D23 + 23 * H, "11.0", "2.0", 1), (D24, "12.0", "1.0", 1)]
    before = lambda iv: [(b["t"], b["o"], b["c"]) for b in ask(  # noqa: E731
        info, {"type": "candleSnapshot", "req": {"coin": "AAA", "interval": iv, "startTime": D23 - 5 * 24 * H}}, D24) if b["t"] < D23]
    assert before("8h") == [(D23 - 32 * H, "8.0", "10.0"), (D23 - 24 * H, "10.0", "12.0"), (D23 - 16 * H, "12.0", "14.0"),
                            (D23 - 8 * H, "14.0", "16.0")]                  # from the 4h bars
    assert [t for t, _, _ in before("12h")] == [D23 - 24 * H, D23 - 12 * H]  # 06-21 12:00 would lack its first 4h bar
    assert before("2h") == []                                                # nor a 2h bar its first 1h bar
    fund = lambda now: ask(info, {"type": "fundingHistory", "coin": "AAA", "startTime": D23}, now)  # noqa: E731
    assert fund(D24 + H - 1) == [] and [r["time"] for r in fund(D24 + H)] == [D24 + H]
    for bad in ({"type": "nope"}, {"type": "l2Book"}, {"type": "candleSnapshot", "req": {"coin": "AAA", "interval": "7m",
                                                                                         "startTime": 0}}, []):
        with pytest.raises(BadRequest):
            info.answer(bad, D24)


def times_in(t: str, payload) -> list[int]:
    """Every visibility time in a reply (a candle's T is its label, the API's too; nextFundingTime is ahead by design)."""
    if t == "l2Book":
        return [payload["time"]] if payload else []
    if t in ("recentTrades", "fundingHistory", "userFills", "userFillsByTime", "userFunding",
             "userNonFundingLedgerUpdates"):
        return [r["time"] for r in payload]
    if t == "userTwapSliceFills":
        return [r["fill"]["time"] for r in payload]
    if t == "candleSnapshot":
        return [b["t"] for b in payload]
    return []


def sweep(root: Path, nows: list[int], coins: list[str], users: list[str] = ()) -> int:
    info, again = Info(World(root)), Info(World(root))
    rng = random.Random(7)
    n = 0
    for now in nows:
        coin = rng.choice(coins)
        acct = [{"type": "userFills", "user": u}, {"type": "userTwapSliceFills", "user": u},
                {"type": "userFillsByTime", "user": u, "startTime": now - 86_400_000},
                {"type": "userFunding", "user": u, "startTime": now - 86_400_000},
                {"type": "userNonFundingLedgerUpdates", "user": u, "startTime": now - 86_400_000}
                ] if (u := rng.choice(users) if users else None) else []
        for body in [{"type": "l2Book", "coin": coin}, {"type": "recentTrades", "coin": coin},
                     {"type": "fundingHistory", "coin": coin, "startTime": now - 2 * 86_400_000},
                     {"type": "candleSnapshot", "req": {"coin": coin, "interval": rng.choice(["1m", "5m", "1h"]),
                                                        "startTime": now - 3 * H}},
                     {"type": "metaAndAssetCtxs"}, {"type": "allMids"}] + acct:
            payload = ask(info, body, now)
            leaked = [x for x in times_in(body["type"], payload) if x > now]
            assert not leaked, (body, now, leaked)
            assert json.dumps(payload) == json.dumps(ask(again, body, now)), (body, now)
            if body["type"] == "candleSnapshot" and body["req"]["interval"] == "1m" and payload and payload[-1]["t"] + M > now:
                assert payload[-1]["n"] == len(info.w.trades_between(coin, payload[-1]["t"], now))   # the open minute
            n += 1
    return n


def test_no_reply_holds_anything_after_now(world):
    rng = random.Random(1)
    assert sweep(world, sorted(D24 + rng.randrange(86_400_000) for _ in range(200)), ["AAA", "BBB"]) == 1200


def test_no_reply_holds_anything_after_now_with_marks_and_accounts():
    root = WORLD_ACCOUNTS
    rng = random.Random(2)
    nows = sorted(D24 + rng.randrange(86_400_000) for _ in range(200)) + [D24 + 7 * H + 1000 + k for k in (-1, 0, 10, 20)]
    assert sweep(root, nows, ["AAA", "BBB", "@107"], [A1, A2, A3]) == 204 * 11


RE_NUM = re.compile(r"^-?\d+\.\d+$")


def shape(x):
    """A reply's structure: keys in order, JSON types, decimal strings as `num`; a list of one kind by its first
    element, a tuple-like list (`[meta, ctxs]`, `[coin, venues]`) element by element."""
    if isinstance(x, dict):
        return {k: shape(v) for k, v in x.items()}
    if isinstance(x, list):
        if len({type(e).__name__ for e in x}) > 1:
            return [shape(e) for e in x]
        return [shape(x[0])] if x else []
    if isinstance(x, str):
        return "num" if RE_NUM.fullmatch(x) else "str"
    return type(x).__name__


def test_formats_match_the_live_replies(world):
    info = Info(World(world))
    now = D24 + 5 * H + 60_000 + 30_000                                      # 05:01:30: a book, a context, trades before
    ours = {
        "metaAndAssetCtxs": ask(info, {"type": "metaAndAssetCtxs"}, now),
        "meta": ask(info, {"type": "meta"}, now),
        "l2Book": ask(info, {"type": "l2Book", "coin": "AAA"}, now),
        "candleSnapshot": ask(info, {"type": "candleSnapshot", "req": {"coin": "AAA", "interval": "1m", "startTime": now - H}}, now),
        "fundingHistory": ask(info, {"type": "fundingHistory", "coin": "AAA", "startTime": D23}, D24 + 2 * H),
        "predictedFundings": ask(info, {"type": "predictedFundings"}, now),
        "clearinghouseState": ask(info, {"type": "clearinghouseState", "user": "0x" + "1" * 40}, now),
        "allMids": ask(info, {"type": "allMids"}, now),
    }
    for t, live in LIVE.items():
        if t.startswith("_"):
            continue
        if t == "allMids":                                                   # coin -> mid: compare a value's form
            assert all(RE_NUM.fullmatch(v) for v in ours[t].values()) and all(RE_NUM.fullmatch(v) for v in live.values())
            continue
        assert shape(ours[t]) == shape(live), (t, shape(ours[t]), shape(live))


async def test_the_wire(world, tmp_path):
    from market_env import MarketEnv
    from rgym.env.conformance import assert_writes_contained, running
    spec = env_spec(data_dir=str(world), rate_limit_weight=42)
    at = lambda t: f"2026-06-24T{t}.000000Z"                                 # noqa: E731
    async with running(MarketEnv, spec, mode="sim", state_dir=tmp_path / "state") as h:
        post = lambda body, now: h.request("POST", "proxy-hyperliquid.internal", "/info", data=json.dumps(body),  # noqa: E731
                                           headers={"Content-Type": "application/json"}, now=now)
        r = await post({"type": "l2Book", "coin": "AAA"}, at("05:30:01"))
        assert r.status == 200 and (await r.json())["time"] == D24 + 5 * H + 1_800_000
        assert r.headers["Content-Type"] == "application/json" and r.headers["X-RGYM-Provenance"] == "archive"
        assert [(await post({"type": "meta"}, at("06:00:00"))).status for _ in range(3)] == [200, 200, 429]
        r = await post({"type": "meta"}, at("06:01:01"))                       # a simulated minute later
        assert r.status == 200
        r = await post({"type": "meta"}, "2026-06-25T00:00:00.000000Z")
        assert r.status == 503 and await r.read() == b"null"
        r = await h.request("POST", "proxy-hyperliquid.internal", "/info", data=b"{", now=at("07:00:00"))
        assert r.status == 422
        r = await h.request("GET", "proxy-hyperliquid.internal", "/", now=at("07:00:00"))
        about = (await r.read()).decode().lower()               # its history text names the first day it holds
        assert r.status == 200 and not any(w in about for w in ("replay", "archive", "simulat", "recorded"))
        r = await h.request("GET", "proxy-hyperliquid.internal", "/ws", headers={"Upgrade": "websocket", "Connection": "Upgrade"},
                            now=at("07:00:00"))
        assert r.status == 404
        r = await h.request("POST", "proxy-hyperliquid.internal", "/exchange", data=b"not json", now=at("07:00:00"))
        assert r.status == 422 and r.headers["X-RGYM-Provenance"] == "refused"
        await assert_writes_contained(h)
