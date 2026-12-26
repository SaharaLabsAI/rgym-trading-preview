"""Other accounts and HYPE spot in a world that holds other accounts' rows (the committed world
tests/fixtures/market/world_two_coins_users): every account's fills, TWAP slices, funding and ledger updates; the
buyer and seller of each trade, newest first; spotMeta cut to HYPE/USDC and its candles. HIP-3 rows stay out.

The world's accounts, all made up: at 07:00 A1 buys AAA from A2, buys HYPE spot, has one TWAP slice and one HIP-3
fill; at 08:00 funding settles (A1 is short AAA) and A1 sends USDC to A3. The market's other fills are an account
written "0xuser"."""
from hl_support import A1, A2, A3, D24, H, WORLD_ACCOUNTS

import hl_store as store
from hl_info import Info, World

T = D24 + 7 * H + 1000


def test_accounts_trade_users_and_hype_spot():
    out = WORLD_ACCOUNTS
    assert store.Pack(out / "user_fills" / "20260624").keys() == ["a1a", "b2b", "use"]   # "use": the world's 0xuser
    info = Info(World(out))
    ask = lambda body, now=D24 + 9 * H: info.answer(body, now)[1]  # noqa: E731
    fills = ask({"type": "userFills", "user": A1.upper().replace("0X", "0x")})
    assert [(f["coin"], f["time"]) for f in fills] == [("@107", T + 10), ("AAA", T)]   # newest first; no TWAP, no HIP-3
    assert "_u" not in fills[0]
    assert [f["coin"] for f in ask({"type": "userFillsByTime", "user": A1, "startTime": D24})] == ["AAA", "@107"]
    assert ask({"type": "userFills", "user": A1}, now=T + 5) == [ask({"type": "userFills", "user": A1})[1]]   # cut at now
    twap = ask({"type": "userTwapSliceFills", "user": A1})
    assert [(x["twapId"], x["fill"]["px"], x["fill"]["twapId"]) for x in twap] == [(7, "10.1", None)]
    fund = ask({"type": "userFunding", "user": A1, "startTime": D24})
    assert [(x["delta"]["coin"], x["delta"]["usdc"], x["time"]) for x in fund] == [("AAA", "0.000125", D24 + 8 * H + 50)]
    sent = ask({"type": "userNonFundingLedgerUpdates", "user": A3, "startTime": D24})
    assert [x["delta"]["type"] for x in sent] == ["send"]
    trades = ask({"type": "recentTrades", "coin": "AAA"})
    assert trades[0]["tid"] == 32 and trades[1]["users"] == [A1, A2]                  # newest first, [buyer, seller]
    spot = ask({"type": "spotMeta"})
    assert [u["name"] for u in spot["universe"]] == ["@107"] and [t["name"] for t in spot["tokens"]] == ["USDC", "HYPE"]
    bars = ask({"type": "candleSnapshot", "req": {"coin": "@107", "interval": "1h", "startTime": D24 + 7 * H}})
    assert bars[0]["o"] == "40.0" and bars[0]["v"] == "2.0"
    _, (meta, ctxs) = info.answer({"type": "spotMetaAndAssetCtxs"}, D24 + 9 * H)[:2]
    assert ctxs[0]["markPx"] == "40.0" and ctxs[0]["dayBaseVlm"] == "2.0" and ctxs[0]["midPx"] is None
