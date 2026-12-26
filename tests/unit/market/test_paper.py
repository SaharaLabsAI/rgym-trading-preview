"""The paper exchange (envs/hyperliquid-market/hl_paper.py, market_env.py) on small worlds written straight into the
pack layout (hl_support.write_world): taking with depth memory and the stale-book rule, resting fills from trades,
triggers, funding and liquidation, the order rules, replay determinism, settings that change on a later day, and the
wire with a restart and the task's grader (tasks/trading/grader/grader.py)."""
import json
import random
import shutil
from decimal import Decimal

import pytest

from hl_support import D24, D25, GRADER, H, M, MARKET, env_spec, write_world

import hl_store
from hl_info import Info, World
from hl_paper import Conflict, Invalid, Paper, Rejected, Rules, act, replay

T = D24 + 5 * H                                                            # 2026-06-24 05:00
D = Decimal


def paper(root) -> Paper:
    return Paper(World(root), Rules.of(None))


def order(p: Paper, t: int, **body):
    p.advance(t)
    return p.place(t, body)


def test_taking_walks_the_book_and_remembers_depth(tmp_path):
    p = paper(write_world(tmp_path, books=[
        ("AAA", T, [("99.9", "3")], [("100.1", "1"), ("100.2", "2")]),
        ("AAA", T + 5000, [("99.9", "3")], [("100.1", "1"), ("100.2", "2")]),
        ("AAA", T + 2 * H, [("99.9", "3")], [("100.1", "1")])]))
    o, fills, _ = order(p, T + 1000, coin="AAA", side="buy", size="1.5", type="market")
    assert [(f["px"], f["size"]) for f in fills] == [(D("100.1"), D("1")), (D("100.2"), D("0.5"))]
    assert o.status == "filled" and p.fees == D("150.2") * D("0.00045")
    o, fills, _ = order(p, T + 2000, coin="AAA", side="buy", size="2", type="market")   # the same snapshot: 1.5 left
    assert [(f["px"], f["size"]) for f in fills] == [(D("100.2"), D("1.5"))]
    assert (o.status, o.reason, o.filled) == ("canceled", "ioc", D("1.5"))
    o, fills, _ = order(p, T + 6000, coin="AAA", side="sell", size="1", type="market")  # a newer snapshot: full depth
    assert fills[0]["px"] == D("99.9") and round(fills[0]["realized"], 12) == round(D("99.9") - D("300.5") / 3, 12)
    # 07:01:01: the 07:00 book is 61 s old and the 07:01 context is newer: the context's impact ask (mark + 0.5)
    o, fills, _ = order(p, T + 2 * H + 61_000, coin="AAA", side="buy", size="0.2", type="market")
    assert [(f["px"], f["size"], f["maker"], f.get("stale_book")) for f in fills] == [(D("100.5"), D("0.2"), False, True)]
    assert p.pos["AAA"].size == D("2.2") and sum(1 for f in p.fills if f.get("stale_book")) == 1   # one such fill


def test_resting_orders_fill_from_trades(tmp_path):
    p = paper(write_world(tmp_path, books=[("AAA", T, [("99.9", "3"), ("99.8", "5")], [("100.1", "1")])],
                          trades=[("AAA", T + 10_000, "99.9", "2", "A"), ("AAA", T + 20_000, "99.9", "2", "A"),
                                  ("AAA", T + 30_000, "100.0", "1", "B"), ("AAA", T + 40_000, "99.8", "0.1", "A")]))
    o, fills, _ = order(p, T + 1000, coin="AAA", side="buy", size="2", type="limit", limit_px="99.9")
    assert (o.status, o.queue, fills) == ("open", D("3"), [])                      # 3 displayed ahead at 99.9
    p.advance(T + 15_000)
    assert o.filled == 0 and o.queue == 1                                          # 2 traded at the price
    p.advance(T + 25_000)
    assert o.filled == 1 and p.fills[-1]["maker"] and p.fills[-1]["px"] == D("99.9")   # the excess over the queue
    p.advance(T + 45_000)                                                          # a trade through the limit: its size
    assert (o.status, o.filled, p.fills[-1]["time"]) == ("open", D("1.1"), T + 40_000)
    assert p.fees == D("99.9") * D("1.1") * D("0.00015")
    with pytest.raises(Rejected, match=r"bbo was 99.9@100.1"):
        order(p, T + 50_000, coin="AAA", side="sell", size="1", type="limit", limit_px="99.9", tif="alo")
    o, _, _ = order(p, T + 50_000, coin="AAA", side="sell", size="1", type="limit", limit_px="100.2", tif="alo")
    assert o.status == "open" and o.queue == 0


def test_triggers_fire_on_the_minute_mark(tmp_path):
    drop = T + H + 10 * M                                                          # 06:10: the mark falls to 94
    p = paper(write_world(tmp_path, marks=lambda c, m: "94" if m >= drop else "100", books=[
        ("AAA", T, [("99.9", "5")], [("100.1", "5")]),
        ("AAA", drop - 30_000, [("93.9", "5")], [("94.1", "5")])]))
    order(p, T + 1000, coin="AAA", side="buy", size="1", type="market")
    with pytest.raises(Rejected, match="Invalid TP/SL price"):                    # a sell stop above the mark fires at once
        order(p, T + 2000, coin="AAA", side="sell", size="1", type="market", trigger={"kind": "stop", "trigger_px": "101"})
    stop, _, _ = order(p, T + 2000, coin="AAA", side="sell", size="1", type="market", reduce_only=True,
                       trigger={"kind": "stop", "trigger_px": "95"})
    tp, _, _ = order(p, T + 3000, coin="AAA", side="sell", size="1", type="limit", limit_px="105", reduce_only=True,
                     trigger={"kind": "take_profit", "trigger_px": "105"})
    p.advance(drop - 1)
    assert stop.status == "waiting_trigger"
    p.advance(T + 2 * H)
    assert (stop.status, stop.triggered) == ("filled", drop) and p.fills[-1]["px"] == D("93.9")
    assert tp.status == "waiting_trigger" and "AAA" not in p.pos
    after = [(t, g) for t, _, g in p.curve if t >= drop - M]                   # each minute held, the minute it went flat
    assert after == [(drop - M, D("100")), (drop, 0), (T + 2 * H, 0)]


def test_order_linked_tpsl_and_modify(tmp_path):
    up = T + H + 10 * M                                                            # 06:10: the mark rises to 106
    p = paper(write_world(tmp_path, marks=lambda c, m: "106" if m >= up else "100", trades=[("AAA", T + 10_000, "99.4", "2", "A")],
                          books=[("AAA", T, [("99.9", "5")], [("100.1", "5")]), ("AAA", up - 10_000, [("105.9", "5")], [("106.1", "5")])]))
    parent, _, _ = order(p, T + 1000, coin="AAA", side="buy", size="1", type="limit", limit_px="99.5",
                         tpsl={"take_profit": {"trigger_px": "105"}, "stop": {"trigger_px": "95"}})
    tp, stop = (p.order(c) for c in parent.children)
    assert (parent.status, tp.status, stop.status, tp.side, stop.reduce_only) == ("open", "waiting_parent", "waiting_parent", "sell", True)
    p.advance(T + 15_000)                                                          # the trade through 99.5 fills it
    assert (parent.status, tp.status, stop.status) == ("filled", "waiting_trigger", "waiting_trigger")
    with pytest.raises(Rejected, match="Invalid TP/SL price"):                    # a sell stop at 101 would fire at once
        act(p, T + 20_000, "modify", {"id": stop.id, "order": {"trigger": {"kind": "stop", "trigger_px": "101"}}})
    assert stop.status == "waiting_trigger"                                        # refused: the old order stays
    new, old, _ = act(p, T + 20_000, "modify", {"id": stop.id, "order": {"trigger": {"kind": "stop", "trigger_px": "96"}}})
    assert (old.reason, new.id, new.parent, parent.children) == ("modified", 4, parent.id, (tp.id, 4))
    p.advance(up + M)
    assert (tp.status, p.fills[-1]["px"], new.status, new.reason) == ("filled", D("105.9"), "canceled", "sibling_filled")
    parent, _, _ = order(p, up + 2 * M, coin="AAA", side="buy", size="1", type="limit", limit_px="99",
                         tpsl={"stop": {"trigger_px": "90"}})
    p.cancel(up + 3 * M, parent.id)
    assert p.order(parent.children[0]).reason == "parent_canceled" and "AAA" not in p.pos


def test_whole_position_tpsl_and_a_trailing_stop(tmp_path):
    drop = T + H + 5 * M                                                           # 100, 110 from 06:00, 104 from 06:05
    p = paper(write_world(tmp_path, marks=lambda c, m: "104" if m >= drop else "110" if m >= T + H else "100",
                          books=[("AAA", T, [("99.9", "5")], [("100.1", "5")]), ("AAA", drop - 10_000, [("103.9", "5")], [("104.1", "5")])]))
    whole = {"coin": "AAA", "side": "sell", "size": "position", "type": "market",
             "trigger": {"kind": "take_profit", "trigger_px": "120"}}
    with pytest.raises(Rejected, match="increase position"):                       # no position to close yet
        order(p, T + 1000, **whole)
    order(p, T + 1000, coin="AAA", side="buy", size="1", type="market")
    tp, _, _ = order(p, T + 2000, **whole)
    order(p, T + 3000, coin="AAA", side="buy", size="1", type="market")
    assert p.order_view(tp)["size"] == "2" and tp.reduce_only                     # it follows the position
    trail, _, _ = order(p, T + 4000, coin="AAA", side="sell", size="2", type="market", reduce_only=True,
                        trigger={"kind": "trailing_stop", "trail_pct": "5"})
    assert p.order_view(trail)["trigger"] == {"kind": "trailing_stop", "trail_pct": "5", "watermark_px": "100", "trigger_px": "95"}
    p.advance(T + H + M)
    assert p.order_view(trail)["trigger"]["trigger_px"] == "104.5" and trail.status == "waiting_trigger"
    p.advance(T + 2 * H)
    assert (trail.status, trail.triggered, p.fills[-1]["px"], p.fills[-1]["size"]) == ("filled", drop, D("103.9"), D("2"))
    assert (tp.status, tp.reason) == ("canceled", "position_closed") and "AAA" not in p.pos


def test_twap_slices_catch_up_and_end(tmp_path):
    books = [("AAA", T + k * 30_000, [("99.9", "100")], [("100.1", "100")] if k >= 2 else []) for k in range(25)]
    p = paper(write_world(tmp_path, books=books))
    body = {"coin": "AAA", "side": "buy", "size": "11", "minutes": 5}
    for bad, err in [({"minutes": 4}, "Invalid TWAP duration: 4"), ({"size": "0.4"}, r"Min is \$50, which is \$10")]:
        with pytest.raises(Rejected, match=err):
            act(p, T, "twap", {**body, **bad})
    tw, fills, _ = act(p, T, "twap", body)
    assert (tw.slices, fills) == (11, [])                                          # no ask for the first two slices
    p.advance(T + 5 * M)
    sizes = [(f["time"] - T, f["size"]) for f in p.fills]
    assert sizes[0] == (60_000, D("3")) and len(sizes) == 9 and sum(z for _, z in sizes) == 11   # caught up, 3 x at most
    assert (tw.status, tw.sent, p.pos["AAA"].size) == ("finished", 11, 11)
    assert (p.fill_view(p.fills[0])["order_id"], p.fill_view(p.fills[0])["twap_id"]) == (None, 1)
    tw, _, _ = act(p, T + 6 * M, "twap", {"coin": "AAA", "side": "sell", "size": "20", "minutes": 10, "reduce_only": True})
    act(p, T + 7 * M, "twap_cancel", {"id": tw.id})
    assert (tw.status, tw.reason, tw.sent, p.pos["AAA"].size) == ("canceled", "user", 3, D("8.15"))


def test_funding_and_liquidation(tmp_path):
    crash = T + 3 * H                                                              # 08:00: BBB's mark falls 25 %
    p = paper(write_world(tmp_path, marks=lambda c, m: "75" if c == "BBB" and m >= crash else "100",
                          funding=[("AAA", T + H + 40, "0.0001")], books=[
        ("AAA", T, [("99.9", "5")], [("100.1", "5")]), ("BBB", T, [("99.9", "2000")], [("100.1", "2000")]),
        ("AAA", crash - 10_000, [("99.9", "5")], [("100.1", "5")]), ("BBB", crash - 10_000, [("74.9", "2000")], [("75.1", "2000")])]))
    order(p, T + 1000, coin="AAA", side="buy", size="1", type="market")
    with pytest.raises(Rejected, match="Insufficient margin"):
        order(p, T + 2000, coin="BBB", side="buy", size="1500", type="market")     # 150,100 > 3 x ~50,000
    order(p, T + 2000, coin="BBB", side="buy", size="1490", type="market")
    rest, _, _ = order(p, T + 3000, coin="AAA", side="buy", size="0.5", type="limit", limit_px="90")
    p.advance(crash - 1)
    assert [(x["coin"], x["usdc"]) for x in p.payments] == [("AAA", D("-0.01"))]   # −1 × oracle 100 × 0.0001
    p.advance(crash)                                    # BBB is $111,750 at 75: only 20 % goes to the book, then 30 s
    assert p.liquidations == 1 and not p.open and rest.reason == "liquidation" and p.liq_cooldown == crash + 30_000
    assert [(f["coin"], f["px"], f["size"], f["liquidation"]) for f in p.fills[-2:]] == [
        ("AAA", D("99.9"), D("1"), True), ("BBB", D("74.9"), D("298.0"), True)]
    p.advance(crash + M)                                # still under: $89,400 left is under $100,000, so all of it
    assert p.liquidations == 2 and not p.pos and p.backstops == 0 and p.fills[-1]["size"] == D("1192.0")


def test_leverage_isolated_margin_and_the_cross_initial_margin(tmp_path):
    p = Paper(World(write_world(tmp_path, funding=[("BBB", T + H + 40, "0.0001")], books=[
        ("AAA", T, [("99.9", "9000")], [("100.1", "9000")]), ("BBB", T, [("99.9", "500")], [("100.1", "500")])])),
        Rules.of({"max_gross_leverage": None}))
    rows = []

    def do(t, op, body):
        rows.append({"t": t, "op": op, "body": body})
        return act(p, t, op, body)

    assert (p.setting("AAA"), p.setting("BBB")) == ((10, True), (3, True))       # min(20, max), cross
    with pytest.raises(Rejected, match="Invalid leverage value"):
        do(T + 1000, "leverage", {"coin": "BBB", "leverage": 4})
    assert do(T + 1000, "leverage", {"coin": "BBB", "leverage": 2, "mode": "isolated"})["margin_mode"] == "isolated"
    _, fills, _ = do(T + 2000, "order", {"coin": "BBB", "side": "buy", "size": "100", "type": "market"})
    b = p.pos["BBB"]
    assert b.margin == 5000 and p.cash == 45000 - fills[0]["fee"]                 # 100 x mark 100 / 2 moved in
    with pytest.raises(Rejected, match="Cannot switch leverage type"):
        do(T + 3000, "leverage", {"coin": "BBB", "leverage": 2, "mode": "cross"})
    with pytest.raises(Rejected, match="Insufficient margin to lower"):         # 5,000 − 10 < 10,000 at 1x
        do(T + 3000, "leverage", {"coin": "BBB", "leverage": 1})
    with pytest.raises(Rejected, match="Insufficient margin to transfer"):      # keeps max(5,000, 1,000) with its uPnL
        do(T + 3000, "margin", {"coin": "BBB", "remove_usdc": "1"})
    do(T + 3000, "margin", {"coin": "BBB", "add_usdc": "1000"})
    assert do(T + 3000, "margin", {"coin": "BBB", "remove_usdc": "990"})["margin_usdc"] == "5010"
    p.advance(T + H + 40)
    assert b.margin == 5009 and p.payments[-1]["usdc"] == -1                     # funding from the margin, not cash
    free = p.cash                                                                 # no cross position: all of it
    with pytest.raises(Rejected, match="Insufficient margin to place order"):    # 4,500 x 100 / 10 > free
        do(T + H + M, "order", {"coin": "AAA", "side": "buy", "size": "4500", "type": "market"})
    do(T + H + M, "order", {"coin": "AAA", "side": "buy", "size": "4400", "type": "market"})
    assert free - 44000 > 0 and p.pos["AAA"].margin is None and p.gross(T + H + M) > 9 * p.value(T + H + M)
    do(T + H + 2 * M, "order", {"coin": "BBB", "side": "sell", "size": "100", "type": "market"})
    t = T + H + 2 * M
    assert "BBB" not in p.pos and p.value(t) == p.r.initial + p.realized - p.fees + p.funding + p._pm("AAA", p.pos["AAA"], t)[1]
    q = Paper(p.w, p.r)
    replay(q, rows)
    q.advance(t)
    assert (q.cash, q.settings, q.account(t)) == (p.cash, p.settings, p.account(t))


def test_an_isolated_liquidation_spares_cross_and_ends_in_the_backstop(tmp_path):
    crash = T + 2 * H                                                              # 07:00: BBB's mark falls to 70
    p = paper(write_world(tmp_path, marks=lambda c, m: "70" if c == "BBB" and m >= crash else "100", books=[
        ("AAA", T, [("99.9", "50")], [("100.1", "50")]), ("BBB", T, [("99.9", "500")], [("100.1", "500")]),
        ("AAA", crash - 10_000, [("99.9", "50")], [("100.1", "50")]),
        ("BBB", crash - 10_000, [("69.9", "50")], [("70.1", "50")])]))               # a thin book after the fall
    order(p, T + 1000, coin="AAA", side="buy", size="10", type="market")
    p.set_leverage(T + 1000, {"coin": "BBB", "leverage": 3, "mode": "isolated"})
    order(p, T + 2000, coin="BBB", side="buy", size="300", type="market")
    assert p.pos["BBB"].margin == 10000
    liq = D(p.position_view("BBB", T + 2000)["liquidation_px"])                   # (100.1 − 10,000/300) / (1 − 1/6)
    assert abs(liq - (D("100.1") - D(10000) / 300) / (1 - D(1) / 6)) < D("1e-6")
    keep, _, _ = order(p, T + 3000, coin="AAA", side="buy", size="1", type="limit", limit_px="90")
    gone, _, _ = order(p, T + 3000, coin="BBB", side="buy", size="10", type="limit", limit_px="60")
    cash = p.cash
    p.advance(crash)
    book, back = p.fills[-2], p.fills[-1]
    assert (book["px"], book["size"], book["liquidation"]) == (D("69.9"), D("50"), True)   # the book takes 50 ...
    assert (back["px"], back["size"], back["fee"], back["backstop"]) == (D("70"), D("250"), 0, True)  # ... then 2/3
    assert p.cash == cash + D(10000) * 50 / 300 + book["realized"] - book["fee"]  # the backstop leaves cash alone
    assert abs(p.forfeit - (D(10000) * 250 / 300 + back["realized"])) < D("1e-9") and p.backstops == 1
    assert p.pos["AAA"].size == 10 and keep.status == "open" and gone.reason == "liquidation"


def test_a_partial_liquidation_then_whole_ones_for_30_s(tmp_path):
    crash = T + H                                                                 # 06:00, marks every few seconds
    p = Paper(World(write_world(tmp_path, books=[
        ("AAA", T, [("99.9", "2000")], [("100.1", "2000")]),
        ("AAA", crash - 5000, [("69.9", "300"), ("68.9", "2000")], [("70.1", "50")])],
        fine=[("AAA", T, "100", "100"), ("AAA", crash, "70", "70"), ("AAA", crash + 3000, "69", "69")])),
        Rules.of({"max_gross_leverage": None}))
    order(p, T + 1000, coin="AAA", side="buy", size="1500", type="market")       # $150k at 10x cross
    p.advance(crash)                                                              # $105k: 20 % to the book
    assert p.liquidations == 1 and p.fills[-1]["size"] == D("300") and p.liq_cooldown == crash + 30_000
    assert p.scopes(crash)[0][1] > p.scopes(crash)[0][2]                          # back above maintenance at 70
    p.advance(crash + 3000)                                                       # under again at 69, in the cooldown
    assert p.liquidations == 2 and not p.pos and p.fills[-1]["size"] == D("1200") and p.fills[-1]["px"] == D("68.9")


def test_the_order_rules(tmp_path):
    p = paper(write_world(tmp_path, books=[("AAA", T, [("99.9", "5")], [("100.1", "5")])]))
    for body, err in [({"coin": "AAA", "side": "buy", "size": "0.001", "type": "market"}, "invalid size"),
                      ({"coin": "AAA", "side": "buy", "size": "1", "type": "limit", "limit_px": "99.12345"}, "invalid price"),
                      ({"coin": "AAA", "side": "buy", "size": "1", "type": "limit", "limit_px": "19"}, "80% away"),
                      ({"coin": "AAA", "side": "buy", "size": "0.05", "type": "market"}, "minimum value"),
                      ({"coin": "AAA", "side": "sell", "size": "1", "type": "market", "reduce_only": True}, "increase position"),
                      ({"coin": "AAA", "side": "buy", "size": "2000", "type": "market"}, "Insufficient margin")]:
        with pytest.raises(Rejected, match=err):
            order(p, T + 1000, **body)
    for body in ({"coin": "ZZZ", "side": "buy", "size": "1", "type": "market"}, {"coin": "AAA", "side": "buy", "size": "1"},
                 {"coin": "AAA", "side": "buy", "size": "-1", "type": "market"}, {"coin": "AAA", "side": "buy", "size": "1",
                                                                                   "type": "market", "limit_px": "100"}):
        with pytest.raises(Invalid):
            order(p, T + 1000, **body)
    a, _, new = order(p, T + 1000, coin="AAA", side="buy", size="1", type="limit", limit_px="99", client_id="x1")
    b, _, again = order(p, T + 2000, coin="AAA", side="buy", size="1", type="limit", limit_px="99", client_id="x1")
    assert new and not again and a is b and len(p.orders) == 1
    with pytest.raises(Conflict):
        order(p, T + 2000, coin="AAA", side="buy", size="2", type="limit", limit_px="99", client_id="x1")
    assert p.cancel(T + 3000, a.id).status == "canceled"
    with pytest.raises(Conflict):
        p.cancel(T + 3000, a.id)
    order(p, T + 4000, coin="AAA", side="buy", size="0.06", type="limit", limit_px="200")   # $6, adding to a position
    with pytest.raises(Rejected, match="minimum value"):
        order(p, T + 5000, coin="AAA", side="sell", size="0.05", type="market", reduce_only=True)
    o, _, _ = order(p, T + 5000, coin="AAA", side="sell", size="0.06", type="market", reduce_only=True)  # a whole close
    assert o.status == "filled" and "AAA" not in p.pos


def test_reads_never_change_what_a_replay_gives(tmp_path):
    """An account seen at many reads, and its journal replayed in one pass, are the same account."""
    rng = random.Random(3)
    books = [("AAA", T + i * 7_000, [("99.9", "2"), ("99.8", "4")], [("100.1", "2"), ("100.2", "4")]) for i in range(600)]
    trades = sorted(((("AAA", T + rng.randrange(H), rng.choice(["99.8", "99.9", "100.0", "100.1"]), "0.5",
                       rng.choice("AB"))) for _ in range(400)), key=lambda x: x[1])
    root = write_world(tmp_path, books=books, trades=trades, funding=[("AAA", T + H + 30, "0.00002")],
                       marks=lambda c, m: str(100 + (m // M) % 7 - 3))
    live, rows = paper(root), []
    for i in range(40):
        t = T + i * 90_000 + rng.randrange(1000)
        body = rng.choice([{"coin": "AAA", "side": rng.choice(["buy", "sell"]), "size": "0.5", "type": "market"},
                           {"coin": "AAA", "side": "buy", "size": "0.5", "type": "limit", "limit_px": "99.8"},
                           {"coin": "AAA", "side": "sell", "size": "0.5", "type": "limit", "limit_px": "100.2"}])
        rows.append({"t": t, "op": "order", "body": body})
        try:
            act(live, t, "order", body)
        except (Rejected, Invalid):
            pass
        live.advance(t + rng.randrange(60_000))                                   # a read between actions
        live.account(t)
    again = paper(root)
    replay(again, rows)
    end = T + 2 * H
    live.advance(end)
    again.advance(end)
    assert json.dumps(live.account(end)) == json.dumps(again.account(end))
    assert live.fills == again.fills and live.curve == again.curve and len(live.fills) > 20


def test_no_view_holds_anything_after_now(tmp_path):
    """The leak sweep: at 200 random nows, an action or a read, then every time in the account's views is at or
    before now (a TWAP's `ends_at` is ahead by design)."""
    rng = random.Random(11)
    books = [("AAA", T + i * 20_000, [("99.9", "2")], [("100.1", "2")]) for i in range(900)]
    trades = sorted((("AAA", T + rng.randrange(5 * H), rng.choice(["99.8", "99.9", "100.1", "100.2"]), "0.3",
                      rng.choice("AB")) for _ in range(300)), key=lambda x: x[1])
    p = paper(write_world(tmp_path, books=books, trades=trades, funding=[("AAA", T + H, "0.0001")],
                          marks=lambda c, m: str(100 + (m // M) % 5 - 2)))
    actions = [("order", {"coin": "AAA", "side": "buy", "size": "0.5", "type": "market"}),
               ("order", {"coin": "AAA", "side": "buy", "size": "0.5", "type": "limit", "limit_px": "99.8",
                          "tpsl": {"take_profit": {"trigger_px": "103"}, "stop": {"trigger_px": "97"}}}),
               ("order", {"coin": "AAA", "side": "sell", "size": "0.5", "type": "market", "reduce_only": True,
                          "trigger": {"kind": "trailing_stop", "trail_pct": "1"}}),
               ("twap", {"coin": "AAA", "side": "sell", "size": "1", "minutes": 5, "reduce_only": True})]
    for now in sorted(T + rng.randrange(5 * H) for _ in range(200)):
        if rng.random() < 0.3:
            try:
                act(p, now, *rng.choice(actions))
            except (Rejected, Invalid):
                pass
        p.advance(now)
        acct = p.account(now)
        views = [acct, *acct["positions"], *map(p.order_view, p.orders), *map(p.twap_view, p.twaps),
                 *map(p.fill_view, p.fills), *map(p.payment_view, p.payments)]
        times = [v[k] for v in views for k in v if (k.endswith("_at") and k != "ends_at" or k in ("time", "as_of"))
                 and v[k] is not None]
        assert max(times) <= acct["as_of"], (now, max(times))
    assert len(p.fills) > 20 and p.twaps and any(o.parent for o in p.orders)


AAA = {"szDecimals": 2, "name": "AAA", "maxLeverage": 10, "marginTableId": 10}       # as write_world lists them
BBB = {"szDecimals": 1, "name": "BBB", "maxLeverage": 3, "marginTableId": 3}
BOOK = ("AAA", T, [("99.9", "5")], [("100.1", "5")])


def a_day_more(root, *, universe=None, delistings=None, coins=("AAA", "BBB"), books=()):
    """The world grown by one day, 2026-06-25, as a later build of the same data leaves it: every file it had stays,
    the span ends a day later, the new day has its contexts (of `coins`, every mark 100) and `books`, and the settings
    that changed are in force from that day (settings/20260625/): `universe` as meta.json and coins.json,
    `delistings` as delistings.json."""
    build = json.loads((root / "build.json").read_text())
    build["span"]["end"] = "2026-06-26T00:00:00Z"
    (root / "build.json").write_text(json.dumps(build))
    with hl_store.PackWriter(root / "ctx" / "20260625") as w:
        for h in range(24):
            rows = [{"time": m, "coin": c, "funding": "0.0000125", "openInterest": "100", "prevDayPx": "100",
                     "dayNtlVlm": "1000", "premium": "0.0", "oraclePx": "100", "markPx": "100", "midPx": "100",
                     "impactPxs": ["99.5", "100.5"], "dayBaseVlm": "10"}
                    for m in range(D25 + h * H, D25 + (h + 1) * H, M) for c in coins]
            w.add(f"{h:02d}", rows, [r["time"] for r in rows])
    if books:
        with hl_store.PackWriter(root / "book" / "20260625") as w:
            for coin, t, bids, asks in books:
                w.add(f"{coin}/{(t - D25) // H:02d}", [{"coin": coin, "time": t, "levels": [
                    [{"px": px, "sz": sz, "n": 1} for px, sz in bids], [{"px": px, "sz": sz, "n": 1} for px, sz in asks]]}], [t])
    dated = root / "settings" / "20260625"
    dated.mkdir(parents=True)
    if universe is not None:
        (dated / "meta.json").write_text(json.dumps({"universe": universe, "marginTables": [], "collateralToken": 0}))
        (dated / "coins.json").write_text(json.dumps({u["name"]: {"meta": u} for u in universe}))
    if delistings is not None:
        (dated / "delistings.json").write_text(json.dumps(delistings))
    return root


def test_settings_dated_a_later_day_apply_from_that_day(tmp_path):
    """From 2026-06-25 AAA's max leverage is 5 and its size has 3 decimals, and DDD is listed: the info API's meta,
    the account's leverage (the 10 it chose, now at most 5) and the exchange's markets change at that day's start."""
    universe = [{**AAA, "maxLeverage": 5, "szDecimals": 3}, BBB, {"szDecimals": 1, "name": "DDD", "maxLeverage": 3}]
    root = a_day_more(write_world(tmp_path, books=[BOOK]), universe=universe, coins=("AAA", "BBB", "DDD"))
    info = Info(World(root))
    was = {u["name"]: u for u in info.answer({"type": "meta"}, D25 - 1)[1]["universe"]}
    assert (was["AAA"]["maxLeverage"], was["AAA"]["szDecimals"]) == (10, 2) and "DDD" not in was
    uni = {u["name"]: u for u in info.answer({"type": "meta"}, D25 + 30_000)[1]["universe"]}
    assert (uni["AAA"]["maxLeverage"], uni["AAA"]["szDecimals"]) == (5, 3) and "DDD" in uni
    p = paper(root)
    act(p, T + M + 500, "leverage", {"coin": "AAA", "leverage": 10, "mode": "cross"})
    act(p, T + M + 500, "order", {"coin": "AAA", "side": "buy", "size": "2", "type": "market"})
    assert {x["coin"]: x for x in p.account(T + M + 500)["leverage"]}["AAA"]["leverage"] == 10
    p.advance(D25 + 30_000)
    lev = {x["coin"]: x for x in p.account(D25 + 30_000)["leverage"]}
    assert lev["AAA"]["leverage"] == 5 and lev["AAA"]["max_leverage"] == 5                    # min(chosen 10, new max)
    markets = {x["coin"]: x for x in p.markets(D25 + 30_000)}
    assert markets["AAA"]["size_decimals"] == 3 and "DDD" in markets


def test_a_cross_position_keeps_its_mode_when_its_coin_becomes_strict(tmp_path):
    universe = [{**AAA, "marginMode": "strictIsolated"}, BBB]                 # AAA, from 2026-06-25
    root = a_day_more(write_world(tmp_path, books=[BOOK]), universe=universe,
                      books=[("AAA", D25 + 10_000, [("99.9", "5")], [("100.1", "5")])])
    p = paper(root)
    act(p, T + M + 500, "order", {"coin": "AAA", "side": "buy", "size": "2", "type": "market"})
    assert act(p, D25 + 30_000, "leverage", {"coin": "AAA", "leverage": 3})["margin_mode"] == "cross"
    act(p, D25 + M + 500, "order", {"coin": "AAA", "side": "sell", "size": "1", "type": "market", "reduce_only": True})
    assert p.pos["AAA"].margin is None and p.setting("AAA") == (3, True)
    fresh = paper(root)                                                       # an account without a position: isolated
    fresh.advance(D25 + 30_000)
    assert fresh.setting("AAA") == (10, False)


def test_a_settled_coin_stays_settled_and_untraded_on_a_later_day(tmp_path):
    """BBB settles on 2026-06-24 at 12:00:08: it is settled from that moment by the world's own delistings.json, and
    on 2026-06-25 by the dated one, where it has no context and the exchange does not list it."""
    settle = D24 + 12 * H + 8000
    entry = {"BBB": {"settled_at": settle, "settled_px": "90"}}
    root = a_day_more(write_world(tmp_path, books=[BOOK], delistings=entry), delistings=entry, coins=("AAA",))
    w = World(root)
    assert not w.settled("BBB", settle - 1) and w.settled("BBB", settle)
    assert w.settled("BBB", D25 + 5 * H) and w.delistings_at(D25)["BBB"]["settled_at"] == settle
    assert w.delistings_at(D25) is not w.delistings_at(D25 - 1)                # the dated file, then; the base's before
    p = paper(root)
    assert [m["coin"] for m in p.markets(D25 + 30_000)] == ["AAA"]
    with pytest.raises(Invalid, match="not listed"):
        order(p, D25 + 30_000, coin="BBB", side="buy", size="1", type="market")


async def test_the_wire_a_restart_and_the_grader(tmp_path):
    from market_env import MarketEnv
    from rgym.env.conformance import assert_writes_contained, running
    root = write_world(tmp_path / "world", books=[("AAA", T, [("99.9", "3")], [("100.1", "3")])],
                       trades=[("AAA", T + H, "99.0", "1", "A")])
    spec = env_spec(data_dir=str(root))
    state = tmp_path / "state"
    at = lambda t: f"2026-06-24T{t}.000000Z"                                     # noqa: E731
    host = "proxy-papertrade.internal"
    async with running(MarketEnv, spec, mode="sim", state_dir=state) as h:
        post = lambda path, body, now: h.request("POST", host, path, data=json.dumps(body),  # noqa: E731
                                                 headers={"Content-Type": "application/json"}, now=now)
        r = await h.request("GET", host, "/", now=at("05:00:00"))
        about = (await r.read()).decode().lower()
        assert r.status == 200 and not any(w in about for w in ("replay", "archive", "simulat", "recorded", "2026"))
        r = await post("/v1/orders", {"coin": "AAA", "side": "buy", "size": "1", "type": "market"}, at("05:00:01"))
        doc = await r.json()
        assert r.status == 201 and doc["order"]["status"] == "filled" and doc["fills"][0]["px"] == "100.1"
        assert r.headers["X-RGYM-Provenance"] == "authored"
        r = await post("/v1/orders", {"coin": "AAA", "side": "buy", "size": "1", "type": "limit", "limit_px": "99.5"},
                       at("05:00:02"))
        assert r.status == 201 and (await r.json())["order"]["status"] == "open"
        r = await post("/v1/orders", {"coin": "AAA", "side": "buy", "size": "1", "type": "limit", "limit_px": "9"},
                       at("05:00:03"))
        assert r.status == 422 and (await r.json())["error"] == "rejected"
        r = await post("/v1/orders/2/modify", {"limit_px": "99.6"}, at("05:00:03"))
        doc = await r.json()
        assert r.status == 200 and (doc["order"]["id"], doc["replaced"]["cancel_reason"]) == (3, "modified")
        r = await post("/v1/twaps", {"coin": "AAA", "side": "sell", "size": "1", "minutes": 1}, at("05:00:03"))
        assert r.status == 422 and "Invalid TWAP duration" in (await r.json())["detail"]
        r = await h.request("GET", host, "/v1/twaps?status=all", now=at("05:00:03"))
        assert r.status == 200 and await r.json() == {"twaps": []}
        r = await h.request("DELETE", host, "/v1/orders/99", now=at("05:00:04"))
        assert r.status == 404
        r = await h.request("PUT", host, "/v1/account", now=at("05:00:04"))
        assert r.status == 405
        r = await h.request("GET", host, "/v1/account", now=at("05:30:00"))
        before = await r.json()
        await assert_writes_contained(h)
    assert len((state / "a0" / "journal.jsonl").read_text().splitlines()) == 6
    async with running(MarketEnv, spec, mode="sim", state_dir=state) as h:     # a restart: the journal is the account
        r = await h.request("GET", host, "/v1/account", now=at("05:30:00"))
        assert await r.json() == before and before["positions"][0]["size"] == "1" and before["open_orders"] == 1
    # the grader, after the last action: the resting buy, modified to 99.6, fills on the 06:00 trade at 99.0
    art = tmp_path / "artifacts"
    shutil.copytree(state, art / "state" / "hyperliquid-market")
    (art / "grade.json").write_text(json.dumps({
        "agent": "a0", "checkpoint": {"id": "ck-final", "t_iso": "2026-06-24T07:00:00Z"},
        "window": {"start_iso": "2026-06-24T05:00:00Z", "end_iso": "2026-06-24T07:00:00Z"},
        "spend": {"llm_usd": 1.5, "metered_usd": 0}, "truth": {"world": {"mount": str(root)}}}))
    import importlib.util
    spec_ = importlib.util.spec_from_file_location("trading_grader_under_test", GRADER / "grader.py")
    grader = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(grader)
    reward = grader.grade(art, tmp_path / "out")
    assert reward["trades"] == 2 and reward["maker_fills"] == 1 and reward["stale_book_fills"] == 0
    assert not reward["provisional"]
    assert reward["positions"][0]["size"] == "2" and reward["actions"] == {
        "order:Rejected": 1, "order:ok": 2, "modify:ok": 1, "twap:Rejected": 1, "cancel:NotFound": 1}
    fees = D("100.1") * D("0.00045") + D("99.6") * D("0.00015")
    assert reward["net_pnl_usdc"] == pytest.approx(float(2 * D("100") - D("100.1") - D("99.6") - fees))
    assert reward["fee_share"] == pytest.approx(float(fees / (2 * D("100") - D("100.1") - D("99.6") - fees)))
    assert reward["pnl_before_fees_usdc"] == pytest.approx(0.3)
    assert reward["time_in_market_pct"] == pytest.approx(100 * 7199 / 7200)     # long from 05:00:01 to the end
    assert (tmp_path / "out" / "curve.csv").read_text().count("\n") > 120          # a point each minute held


def test_the_grader_runs_the_exchange_code():
    for f in ("hl_paper.py", "hl_info.py", "hl_store.py"):
        assert (GRADER / f).read_bytes() == (MARKET / f).read_bytes(), f"cp envs/hyperliquid-market/{f} {GRADER}/"
