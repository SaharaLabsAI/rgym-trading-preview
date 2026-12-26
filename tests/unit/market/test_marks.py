"""A world with Hyperliquid's own marks (a marks/ stream: the mark and the oracle at each of the venue's updates,
about every 3 s): triggers at the mark's updates, funding on the last update's oracle truncated to 6 decimals, a
delisting's settlement, and the info API's mark, oracle and mid."""
from decimal import Decimal

import pytest

from hl_support import D24, H, write_world

import hl_store as store
from hl_info import Info, World
from hl_paper import Invalid, Paper, Rules

T = D24 + 5 * H                                                            # 2026-06-24 05:00
D = Decimal
BOOKS = [("AAA", T, [("99.9", "5")], [("100.1", "5")]), ("BBB", T, [("99.9", "50")], [("100.1", "50")])]


def order(p: Paper, t: int, **body):
    p.advance(t)
    return p.place(t, body)


def test_triggers_fire_at_the_marks_update(tmp_path):
    fine = [("AAA", T, "100", "100"), ("AAA", T + 25_000, "98.9", "98.9"), ("AAA", T + 50_000, "100", "100")]
    for name, rows, fired in (("updates", fine, T + 25_000), ("minutes", (), None)):
        p = Paper(World(write_world(tmp_path / name, books=BOOKS, fine=rows)), Rules.of(None))
        order(p, T + 5000, coin="AAA", side="buy", size="1", type="market")
        stop, _, _ = order(p, T + 6000, coin="AAA", side="sell", size="1", type="market", reduce_only=True,
                           trigger={"kind": "stop", "trigger_px": "99"})
        p.advance(T + 2 * 60_000)
        assert stop.triggered == fired                  # the minutes' mark stays 100: only the update at :25 crosses 99
        if fired:
            assert stop.status == "filled" and p.fills[-1]["time"] == fired and p.fills[-1]["px"] == D("99.9")


def test_funding_pays_on_the_last_update_before_the_settlement(tmp_path):
    f = T + H + 40
    p = Paper(World(write_world(tmp_path, books=BOOKS, funding=[("AAA", f, "0.0001")], fine=[
        ("AAA", T, "100", "100"), ("AAA", f - 500, "100.123457", "100.1"), ("AAA", f, "200", "200")])), Rules.of(None))
    order(p, T + 1000, coin="AAA", side="buy", size="1", type="market")
    p.advance(f + 1)
    pay = p.payments[-1]
    assert (pay["oracle"], pay["usdc"]) == (D("100.123457"), D("-0.010012"))  # −0.0100123457 truncated toward zero


def test_a_delisting_settles_and_the_info_api_serves_the_marks(tmp_path):
    settle = T + 30 * 60_000
    root = write_world(tmp_path, books=BOOKS, mids=True, delistings={"BBB": {"settled_at": settle, "settled_px": "90"}},
                       fine=[("AAA", T, "100.5", "100.4"), ("AAA", T + 20_000, "100.6", "100.7"), ("BBB", T, "100", "100")])
    p = Paper(World(root), Rules.of(None))
    order(p, T + 1000, coin="BBB", side="buy", size="2", type="market")
    rest, _, _ = order(p, T + 2000, coin="BBB", side="buy", size="1", type="limit", limit_px="95")
    p.advance(settle + 1)
    last = p.fills[-1]
    assert "BBB" not in p.pos and (last["px"], last["fee"], last["settlement"]) == (D("90"), 0, True)
    assert last["realized"] == 2 * (D("90") - D("100.1")) and (rest.status, rest.reason) == ("canceled", "delisted")
    with pytest.raises(Invalid, match="not listed"):
        p.place(settle + 2, {"coin": "BBB", "side": "buy", "size": "1", "type": "market"})
    assert [m["coin"] for m in p.markets(settle + 2)] == ["AAA"]
    status, (meta, ctxs), _, rule = Info(World(root)).answer({"type": "metaAndAssetCtxs"}, T + 26_000)
    aaa = ctxs[[u["name"] for u in meta["universe"]].index("AAA")]
    assert (aaa["markPx"], aaa["oraclePx"], aaa["midPx"], rule) == ("100.7", "100.6", "100.0", "market:ctx-marks")
    _, (meta, _), _, _ = Info(World(root)).answer({"type": "metaAndAssetCtxs"}, settle + 2)
    assert [u for u in meta["universe"] if u["name"] == "BBB"][0].get("isDelisted") is True


def test_a_coin_delisted_before_the_world_is_neither_quoted_nor_listed(tmp_path):
    """The source archive writes a delisted coin's mid, premium and impact prices as zeros: the info API answers the API's
    nulls, flags the coin delisted and leaves it out of allMids; the exchange does not list it, so it never fills it at
    a zero impact price."""
    root = write_world(tmp_path, books=BOOKS[:1], mids=True, dead=("BBB",))
    info = Info(World(root))
    meta, ctxs = info.answer({"type": "metaAndAssetCtxs"}, T + 1000)[1]
    bbb = ctxs[[u["name"] for u in meta["universe"]].index("BBB")]
    assert (bbb["midPx"], bbb["premium"], bbb["impactPxs"], bbb["openInterest"]) == (None, None, None, "0.0")
    assert [u.get("isDelisted") for u in meta["universe"]] == [None, True]
    assert sorted(info.answer({"type": "allMids"}, T + 1000)[1]) == ["AAA"]
    p = Paper(World(root), Rules.of(None))
    assert [m["coin"] for m in p.markets(T + 1000)] == ["AAA"]
    with pytest.raises(Invalid, match="not listed"):
        order(p, T + 1000, coin="BBB", side="buy", size="1", type="market")


def test_a_settled_coins_candles_end_with_the_bar_of_its_settlement(tmp_path):
    """The world's 1m rows of a delisted coin go on at its last close; the info API's candles stop with the bar its
    settlement falls in, as the API's do, so no flat series makes the coin look alive."""
    settle = T + 30 * 60_000
    root = write_world(tmp_path, books=BOOKS, delistings={"BBB": {"settled_at": settle, "settled_px": "90"}})
    with store.PackWriter(root / "candles_1m" / "20260624") as w:
        for coin in ("AAA", "BBB"):
            rows = [{"t": m, "o": "100", "h": "100", "l": "100", "c": "100", "v": "0.0", "n": 0, "_np": 0}
                    for m in range(D24, D24 + 24 * H, 60_000)]
            w.add(coin, rows, [r["t"] for r in rows])
    info = Info(World(root))
    bars = lambda coin: [b["t"] for b in info.answer(  # noqa: E731
        {"type": "candleSnapshot", "req": {"coin": coin, "interval": "1h", "startTime": D24}}, D24 + 10 * H)[1]]
    assert bars("AAA") == [D24 + k * H for k in range(11)]
    assert bars("BBB") == [D24 + k * H for k in range(6)]                 # to 05:00, the bar of 05:30's settlement


def test_the_world_holds_at_most_open_packs_files_open(tmp_path, monkeypatch):
    """A span of months has thousands of packs: past OPEN_PACKS the least recently read one closes its file, and reading
    it again reopens it."""
    import hl_info
    root = write_world(tmp_path, books=BOOKS, mids=True, fine=[("AAA", T + 1000, "100.1", "100.2")])
    monkeypatch.setattr(hl_info, "OPEN_PACKS", 2)
    w = World(root)
    stems = sorted(str(p.relative_to(root))[: -len(store.INDEX_SUFFIX)] for p in root.rglob("*" + store.INDEX_SUFFIX))
    assert len(stems) > 2
    for s in stems + stems[:1]:
        pk = w.pack(s)
        pk.raw(pk.keys()[0])
    assert sum(pk is not None and pk._fd is not None for pk in w._packs.values()) == 2
    assert w._packs[stems[0]]._fd is not None
