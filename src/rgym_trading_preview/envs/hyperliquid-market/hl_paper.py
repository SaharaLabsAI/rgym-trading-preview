"""The paper exchange on the Hyperliquid market world (`proxy-papertrade.internal`). Pure: no network, no clock.
An account is a function of (the artifact, the rules, its journal of actions and their times): market_env.py journals
each action and replays the journal after a restart; the task's grader replays it to the run's end.

    paper = Paper(World(root), Rules.of(config))
    paper.advance(now)                          # the market's events in (t, now]: resting fills, triggers, TWAP
                                                # slices, funding, liquidation; then act at now:
    order, fills, new = paper.place(now, body)  # Invalid (400), Rejected (422, Hyperliquid's text), Conflict (409)
    order, old, fills = paper.modify(now, oid, changes)
    paper.cancel(now, oid); paper.cancel_all(now, coin)
    twap, fills, new = paper.place_twap(now, body); paper.cancel_twap(now, tid)
    paper.account(now); paper.order_view(o); paper.twap_view(tw); paper.fill_view(f); paper.payment_view(p)
    paper.markets(now)
    act(paper, t, op, body); replay(paper, journal_rows)   # one journaled action; a whole journal

The rules (the order types as Hyperliquid's documentation gives them and as mainnet answers):
- **Taking** (a market order, an IOC, the crossing part of a GTC, a fired trigger, a TWAP slice): walk the latest book
  <= the time, level by level up to the limit (a market order's limit is the mark ± `market_slippage`, a slice's the
  mark ± 3 %). Depth taken from a snapshot stays taken until a newer snapshot. When that book is older than
  `stale_book_ms` and the minute's context is newer (the archive's recorder gaps), the order fills at the context's
  impact price for its side, within the limit; a coin with no impact price gives no fill. Taker fee. Such a fill
  carries `stale_book` (the grader counts them). A fill against a book the world took from
  Hydromancer's minute books (a row with "_filler", where the official recorder has none) carries `filler_book`.
- **Resting** (the rest of a GTC, an ALO): filled at the limit, as maker, by a trade printed through the limit up to
  that trade's size (what traded beyond the price would have met the order first), and from a trade at the limit
  by what exceeds the queue ahead (the book's displayed size at that price when the order rested; only trades at the
  price shorten it). Paper orders never queue behind one another. An ALO that would cross the quote is rejected.
- **The mark:** in a world with a marks stream (a `marks/` folder), Hyperliquid's own mark at each update (about
  every 3 s); otherwise the mark of each minute's context. Account value, leverage and margin use the latest mark.
- **Triggers** (`stop`, `take_profit`, `trailing_stop`) compare the mark at each update where it changed (each minute
  without a marks stream): a sell stop and a buy take-profit fire at mark <= trigger_px, a buy stop and a sell
  take-profit at mark >= trigger_px. A market trigger then takes at that time; a limit trigger enters as a GTC at its
  limit_px. A reduce-only trigger may wait without a position. A trailing stop is a market stop whose trigger follows
  the mark: from its activation price on (from placement without one), its watermark is the highest mark for a sell
  and the lowest for a buy, and its trigger the watermark ∓ the trail (a distance, or a percentage of the watermark).
- **TP/SL groupings** (Hyperliquid's `normalTpsl` and `positionTpsl`): an order with `tpsl` gets reduce-only children
  of the opposite side and its size, `waiting_parent` until it fills in full, or fills in part and is canceled for
  margin; any other cancel of the parent cancels them (`parent_canceled`). The first fill of one child cancels the
  other (`sibling_filled`). A stop or take-profit of size `position` closes the whole position when it fires (sized
  then); it needs a position to close and is canceled when that position closes or flips (`position_closed`).
- **TWAP:** a slice every 30 s from placement to the end, both included (2 × minutes + 1). Each takes like a market
  order within 3 % of the mark, sized to bring the filled size up to the elapsed share of the total, at most 3 × the
  even slice. 5 minutes to 7 days, at least $10 a minute. A slice the leverage cap refuses fills nothing and the TWAP
  goes on; a reduce-only TWAP with nothing left to reduce is canceled. No randomized slices.
- **Modify:** an open order's size, type, prices, tif, reduce_only or trigger, checked as a new order. If accepted, the
  old order is canceled (`modified`) and the new one takes its place under a new id, as on mainnet: its TP/SL links
  carry over, its queue place does not. If refused, the old order stays.
- **Funding** at each settlement of the frozen fundingHistory: −size × oracle × rate. With a marks stream, the oracle
  of the last update before the settlement and the payment truncated toward zero to 6 decimals, as Hyperliquid
  pays; otherwise the oracle of that minute's context.
- **Margin** (Hyperliquid's margining and margin-tiers pages): each coin has a leverage, an integer from 1 to its
  max, and a mode, cross or isolated (`set_leverage`); a fresh account has cross min(20, max), as mainnet gives a new
  address, and a strict isolated coin isolated at its max. The mode cannot change while the coin has a position; a lower leverage needs the
  margin for it. An order, TWAP or fill that adds exposure needs the initial margin of the position it leads to,
  |size| × mark / leverage: cross, the cross account value (cash + cross uPnL) covers every cross position's; isolated,
  the margin added is moved from the cross free collateral into the position. An isolated position's margin takes its
  funding and is released in proportion as it closes, with its realized P&L; `update_margin` adds or removes margin
  (keeping max(initial margin, 10 % of its notional), never from a strict isolated coin). A leverage above the margin
  tier of the position's notional is refused (`meta.marginTables`). When max_gross_leverage is set (a cap of the
  account's, not Hyperliquid's), the gross notional (positions at the mark, this coin at the order's price) must also
  stay <= it × account value. A resting or fired order that fails at a fill is canceled (`margin`).
- **Liquidation** of a scope (the cross positions together, each isolated position alone) when its equity is below
  its maintenance margin, Σ notional × rate − deduction by the coin's tier (half the initial margin at the tier's max
  leverage), checked at each minute and, with a marks stream, at each mark update of a held coin. The scope's open
  orders and TWAPs are canceled (cross: every coin's but an isolated position's) and its positions sent to the book as
  market orders; a position over $100k sends 20 %, and for 30 s after such a partial liquidation they are whole
  (Hyperliquid's partial liquidation). Below 2/3 of the maintenance margin after that, the backstop: what is left of
  the scope's positions closes at the mark with no fee and its equity goes to the liquidator (cross: cash to 0), as
  `forfeit`. A loss beyond an isolated position's margin is the liquidator's, as is a negative cash left by a cross
  liquidation.
- **Delisting** (delistings.json): at the settlement, the coin's open orders and TWAPs are canceled and its position
  closed at the settlement price with no fee, as Hyperliquid's "Settlement" fills; from then the coin cannot be traded.
- **Hyperliquid's order rules:** size to szDecimals; price to 5 significant figures and 6 − szDecimals decimals (any
  integer passes); a limit within 0.2×–5× of the mark; at least $10 (but a reduce-only order closing the whole
  position, so a small position is never stranded); reduce-only never adds.
- **Coin settings by time** (an extended world's dated settings, hl_info.py): every rule above that reads a coin's
  settings (max leverage, margin table, szDecimals, strict isolated, listed or not, its delisting) reads them as of the
  moment it applies them: an action at its own time, a market event at its hour (dated settings change only at 00:00
  UTC, never inside an hour). An account that lives across a change keeps its positions, orders and chosen leverage;
  from the change on, its leverage counts as min(chosen, the new max) for margin and tiers, the maintenance rate
  follows the new max and tiers (so a lower max can bring a liquidation), a new order or TWAP slice follows the new
  szDecimals while a resting order keeps the size it was placed with, and a coin that became strict isolated is
  isolated once it has no position (a cross position on it stays cross, and its leverage may still change, until it
  closes). Before the first dated day, and on a world without dated settings, nothing
  differs from the single snapshot.

Deterministic: events are taken in time order (at one time: funding, a settlement, mark updates, the minute, TWAP
slices, then trades; trades in block order, coins alphabetically), so advance(a) then advance(b) leaves the state
advance(b) leaves; reads change nothing a replay of the actions does not. Numbers are exact decimals inside, strings
out (USDC to 6 decimals, computed prices to 8).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from typing import Any

from hl_info import HOUR, MINUTE, World, delisted, floor_to

ZERO = Decimal(0)
SIDES = ("buy", "sell")
TYPES = ("market", "limit")
TIFS = ("gtc", "ioc", "alo")
KINDS = ("stop", "take_profit", "trailing_stop")
BODY_KEYS = ("coin", "side", "size", "type", "limit_px", "tif", "reduce_only", "trigger", "tpsl", "client_id")
MODIFY_KEYS = ("size", "type", "limit_px", "tif", "reduce_only", "trigger")
TWAP_KEYS = ("coin", "side", "size", "minutes", "reduce_only", "client_id")
LEVERAGE_KEYS = ("coin", "leverage", "mode")
MARGIN_KEYS = ("coin", "add_usdc", "remove_usdc")
MODES = ("cross", "isolated")
RE_COIN = re.compile(r"^[A-Za-z0-9]{1,20}$")
RE_NUM = re.compile(r"^\d+(\.\d+)?$")
MARK_LOOKBACK = 60                  # minutes a missing context row looks back for the coin's last one
CUSHION_USDC = 1.0                  # Paper._margin_safe: the float estimate's margin over the exact check
USDC, PX = Decimal("1e-6"), Decimal("1e-8")
DEFAULTS = {"initial_balance_usdc": 50000, "taker_fee": "0.00045", "maker_fee": "0.00015", "max_gross_leverage": 3,
            "stale_book_ms": 30000, "market_slippage": "0.1", "min_order_usdc": 10}
# Hyperliquid's TWAP (the order-types page of its docs)
TWAP_SLICE_MS, TWAP_SLIPPAGE, TWAP_CATCH_UP = 30_000, Decimal("0.03"), 3
TWAP_MINUTES, TWAP_USDC_PER_MINUTE = (5, 7 * 24 * 60), 10
# Hyperliquid's margining and liquidations pages (read 2026-10-29)
DEFAULT_LEVERAGE = 20               # a new address's leverage (measured on mainnet)
TRANSFER_SHARE = Decimal("0.1")     # margin kept when margin is removed: max(initial margin, 10 % of the notional)
LIQ_PARTIAL_USDC, LIQ_PARTIAL_SHARE, LIQ_COOLDOWN_MS = 100_000, Decimal("0.2"), 30_000
BACKSTOP = Decimal(2) / 3           # the share of the maintenance margin below which the liquidator takes over
NEAR_TIER = Decimal("0.5")          # _margin_safe makes no estimate for a position this close to its next tier

# Hyperliquid's own texts where it has one (as mainnet answers)
E_SIZE = "Order has invalid size."
E_PRICE = "Order has invalid price."
E_TICK = "Price must be divisible by tick size."
E_BAND = "Order price cannot be more than 80% away from the reference price"
E_MIN = "Order must have minimum value of $10."
E_REDUCE = "Reduce only order would increase position."
E_MARGIN = "Insufficient margin to place order."
E_TPSL = "Invalid TP/SL price."
E_ALO = "Post only order would have immediately matched, bbo was {bid}@{ask}."
E_TWAP_MIN = "TWAP order value too small. Min is ${usdc}, which is $10 per minute."
E_TWAP_TIME = "Invalid TWAP duration: {m} min(s)"
E_LEVERAGE = "Invalid leverage value"
E_SWITCH = "Cannot switch leverage type with open position."
E_TIER = "Order would cause position to exceed margin tier limit at current leverage"
# ours, where Hyperliquid's text is unknown
E_LOWER = "Insufficient margin to lower the leverage of the open position."
E_TRANSFER = "Insufficient margin to transfer."
REASONS = {"user": "canceled by the account", "ioc": "the unfilled rest of a market or IOC order",
           "reduce_only": "a reduce-only order that would no longer reduce",
           "margin": "a fill would need more margin than is free (or pass the account's leverage cap)",
           "liquidation": "the account was liquidated", "delisted": "the coin was delisted and its positions settled",
           "modified": "replaced by a modify: the new order has a new id",
           "parent_canceled": "a TP/SL whose parent order was canceled before it filled in full",
           "sibling_filled": "a TP/SL whose other TP/SL of the same parent order filled",
           "position_closed": "a whole-position TP/SL whose position closed"}
TRIGGER_FORM = ('trigger must be {"kind": "stop" | "take_profit", "trigger_px": <price>} or {"kind": "trailing_stop", '
                '"trail_px": <distance> | "trail_pct": <percent>, "activation_px": <price, optional>}')
TPSL_FORM = ('tpsl must be {"take_profit": {"trigger_px": <price>, "limit_px": <price, optional>}, "stop": {...}}, '
             'one or both')


class Invalid(ValueError):
    """A body the exchange does not accept: 400 `invalid_request`."""


class Rejected(ValueError):
    """An order refused by the exchange's rules: 422 `rejected`, Hyperliquid's text where it has one."""


class Conflict(ValueError):
    """A client_id reused with another body, or a cancel of an order that is not open: 409."""


class NotFound(ValueError):
    """No such order: 404."""


def s(x: Decimal | None, q: Decimal | None = None) -> str | None:
    """A decimal as the API writes it: plain notation, no trailing zeros, never `-0`; rounded to q when given."""
    if x is None:
        return None
    if q is not None:
        x = x.quantize(q)
    return "0" if x == 0 else format(x.normalize(), "f")


def iso(t: int | None) -> str | None:
    if t is None:
        return None
    return datetime.fromtimestamp(t / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{t % 1000:03d}Z"


def decimals(x: Decimal) -> int:
    return max(0, -x.normalize().as_tuple().exponent)


def dec(v: Any, name: str) -> Decimal:
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise Invalid(f"{name} must be a number or a decimal string")
    if isinstance(v, str) and not RE_NUM.match(v.strip()):
        raise Invalid(f"{name} must be a positive decimal such as \"0.01\"")
    try:
        d = Decimal(v.strip() if isinstance(v, str) else str(v))
    except InvalidOperation:
        raise Invalid(f"{name} is not a decimal number") from None
    if not d.is_finite() or d <= 0:
        raise Invalid(f"{name} must be a positive finite number")
    return d


@dataclass(frozen=True)
class Rules:
    initial: Decimal
    taker: Decimal
    maker: Decimal
    max_leverage: Decimal | None        # the account's gross cap over Hyperliquid's margin; None: none
    stale_ms: int
    slippage: Decimal
    min_usdc: Decimal

    @classmethod
    def of(cls, config: dict | None) -> "Rules":
        unknown = set(config or {}) - set(DEFAULTS)
        if unknown:
            raise ValueError(f"paper rules: unknown keys {sorted(unknown)} (known: {sorted(DEFAULTS)})")
        c = {**DEFAULTS, **(config or {})}
        cap = c["max_gross_leverage"]
        return cls(initial=Decimal(str(c["initial_balance_usdc"])), taker=Decimal(str(c["taker_fee"])),
                   maker=Decimal(str(c["maker_fee"])), max_leverage=None if cap is None else Decimal(str(cap)),
                   stale_ms=int(c["stale_book_ms"]), slippage=Decimal(str(c["market_slippage"])),
                   min_usdc=Decimal(str(c["min_order_usdc"])))

    def doc(self) -> dict[str, Any]:
        """The rules as config keys (what rules.json records and Rules.of reads back)."""
        return {"initial_balance_usdc": s(self.initial), "taker_fee": s(self.taker), "maker_fee": s(self.maker),
                "max_gross_leverage": s(self.max_leverage), "stale_book_ms": self.stale_ms,
                "market_slippage": s(self.slippage), "min_order_usdc": s(self.min_usdc)}


@dataclass
class Order:
    id: int                             # 0: a TWAP slice (not listed among the orders)
    coin: str
    side: str
    type: str
    tif: str
    size: Decimal                       # 0 for a whole-position order until it fires
    limit_px: Decimal | None
    reduce_only: bool
    trigger: tuple[str, Decimal | None] | None      # (kind, trigger px); a trailing stop's px moves (None: inactive)
    client_id: str | None
    created: int
    key: tuple = ()                     # the normalised body, for a repeated client_id
    status: str = "open"                # open | waiting_trigger | waiting_parent | filled | canceled
    filled: Decimal = ZERO
    notional: Decimal = ZERO
    updated: int = 0
    triggered: int | None = None
    reason: str | None = None
    queue: Decimal = ZERO               # displayed size ahead at the limit (a resting order)
    liquidation: bool = False
    trigger_doc: dict | None = None     # the trigger as placed (strings), for a modify
    trail: tuple[str, Decimal] | None = None        # a trailing stop's ("px", distance) or ("pct", fraction)
    activation: Decimal | None = None
    watermark: Decimal | None = None
    whole: bool = False                 # a position TP/SL: sized to the whole position when it fires
    parent: int | None = None           # an order-linked TP/SL's parent order
    children: tuple = ()                # a parent's TP/SL orders
    twap: int | None = None             # a slice's TWAP

    @property
    def buy(self) -> bool:
        return self.side == "buy"

    @property
    def left(self) -> Decimal:
        return self.size - self.filled


@dataclass
class Twap:
    id: int
    coin: str
    side: str
    size: Decimal
    minutes: int
    reduce_only: bool
    client_id: str | None
    created: int
    key: tuple = ()
    status: str = "running"             # running | finished | canceled
    filled: Decimal = ZERO
    notional: Decimal = ZERO
    sent: int = 0                       # slices taken so far
    updated: int = 0
    reason: str | None = None

    @property
    def buy(self) -> bool:
        return self.side == "buy"

    @property
    def slices(self) -> int:
        return 2 * self.minutes + 1

    def at(self, k: int) -> int:
        return self.created + k * TWAP_SLICE_MS


@dataclass
class Pos:
    size: Decimal = ZERO                # signed: long +, short −
    entry: Decimal = ZERO
    realized: Decimal = ZERO
    funding: Decimal = ZERO             # received (+) or paid (−) since the position opened
    opened: int = 0
    margin: Decimal | None = None       # an isolated position's margin (None: cross)


def _coin_side(body: dict) -> tuple[str, str]:
    coin, side = body["coin"], body["side"]
    if not isinstance(coin, str) or not RE_COIN.match(coin):
        raise Invalid("coin must be a coin name such as BTC")
    if side not in SIDES:
        raise Invalid("side must be buy or sell")
    return coin, side


def _client_id(body: dict) -> str | None:
    cid = body.get("client_id")
    if cid is not None and (not isinstance(cid, str) or not 1 <= len(cid) <= 64):
        raise Invalid("client_id must be a string of 1 to 64 characters")
    return cid


def _trigger(trig: Any, typ: str, tif: str) -> dict[str, Any]:
    if not isinstance(trig, dict) or trig.get("kind") not in KINDS:
        raise Invalid(TRIGGER_FORM)
    kind = trig["kind"]
    if kind != "trailing_stop":
        if set(trig) != {"kind", "trigger_px"}:
            raise Invalid(TRIGGER_FORM)
        if typ == "limit" and tif != "gtc":
            raise Invalid("a limit trigger order enters as gtc once it fires")
        px = dec(trig["trigger_px"], "trigger.trigger_px")
        return {"trigger": (kind, px), "trail": None, "activation": None, "doc": {"kind": kind, "trigger_px": s(px)}}
    keys = set(trig) - {"kind"}
    if len(keys & {"trail_px", "trail_pct"}) != 1 or keys - {"trail_px", "trail_pct", "activation_px"}:
        raise Invalid(TRIGGER_FORM)
    if typ != "market":
        raise Invalid("a trailing stop is a market order")
    name = "trail_px" if "trail_px" in keys else "trail_pct"
    d = dec(trig[name], f"trigger.{name}")
    if name == "trail_pct" and d >= 100:
        raise Invalid("trigger.trail_pct is a percentage below 100")
    act = trig.get("activation_px")
    act = None if act is None else dec(act, "trigger.activation_px")
    doc = {"kind": kind, name: s(d), **({"activation_px": s(act)} if act is not None else {})}
    return {"trigger": (kind, None), "trail": ("px", d) if name == "trail_px" else ("pct", d / 100), "activation": act,
            "doc": doc}


def _tpsl(v: Any) -> list[tuple[str, Decimal, Decimal | None]]:
    if not isinstance(v, dict) or not v or set(v) - {"take_profit", "stop"}:
        raise Invalid(TPSL_FORM)
    out = []
    for kind in ("take_profit", "stop"):
        c = v.get(kind)
        if c is None:
            continue
        if not isinstance(c, dict) or "trigger_px" not in c or set(c) - {"trigger_px", "limit_px"}:
            raise Invalid(TPSL_FORM)
        lim = c.get("limit_px")
        out.append((kind, dec(c["trigger_px"], f"tpsl.{kind}.trigger_px"),
                    None if lim is None else dec(lim, f"tpsl.{kind}.limit_px")))
    if not out:
        raise Invalid(TPSL_FORM)
    return out


def parse(body: Any) -> dict[str, Any]:
    """The order body, checked for shape (400 Invalid); the exchange's rules come after (Paper.place)."""
    if not isinstance(body, dict):
        raise Invalid("body must be a JSON object")
    for k in body:
        if k not in BODY_KEYS:
            raise Invalid(f"unknown key: {k} (known: {', '.join(BODY_KEYS)})")
    for k in ("coin", "side", "size", "type"):
        if k not in body:
            raise Invalid(f"{k} is required")
    coin, side = _coin_side(body)
    typ = body["type"]
    if typ not in TYPES:
        raise Invalid("type must be market or limit")
    whole = body["size"] == "position"
    size = ZERO if whole else dec(body["size"], "size")
    limit = body.get("limit_px")
    if typ == "limit":
        if limit is None:
            raise Invalid("limit_px is required for a limit order")
        limit = dec(limit, "limit_px")
    elif limit is not None:
        raise Invalid("limit_px is only for limit orders (a market order's limit is the mark ± market_slippage)")
    tif = body.get("tif", "gtc" if typ == "limit" else "ioc")
    if tif not in TIFS:
        raise Invalid("tif must be gtc, ioc or alo")
    if typ == "market" and tif != "ioc":
        raise Invalid("a market order is ioc")
    ro = body.get("reduce_only", whole)
    if not isinstance(ro, bool):
        raise Invalid("reduce_only must be true or false")
    trig = None if body.get("trigger") is None else _trigger(body["trigger"], typ, tif)
    if whole and (trig is None or trig["trail"] is not None or not ro):
        raise Invalid('size "position" is for a reduce-only stop or take_profit: it closes the whole position '
                      'when it fires')
    tpsl = [] if body.get("tpsl") is None else _tpsl(body["tpsl"])
    if tpsl and (trig is not None or ro):
        raise Invalid("tpsl attaches to an order without trigger or reduce_only (for a position's TP/SL, place a "
                      'stop or take_profit of size "position")')
    cid = _client_id(body)
    key = (coin, side, typ, tif, "position" if whole else s(size), s(limit), ro,
           None if trig is None else tuple(sorted(trig["doc"].items())),
           tuple((k, s(px), s(lim)) for k, px, lim in tpsl) or None)
    return {"coin": coin, "side": side, "type": typ, "tif": tif, "size": size, "whole": whole, "limit_px": limit,
            "reduce_only": ro, "trigger": None if trig is None else trig["trigger"],
            "trail": trig and trig["trail"], "activation": trig and trig["activation"],
            "trigger_doc": trig and trig["doc"], "tpsl": tpsl, "client_id": cid, "key": key}


def parse_twap(body: Any) -> dict[str, Any]:
    """A TWAP body, checked for shape (400 Invalid)."""
    if not isinstance(body, dict):
        raise Invalid("body must be a JSON object")
    for k in body:
        if k not in TWAP_KEYS:
            raise Invalid(f"unknown key: {k} (known: {', '.join(TWAP_KEYS)})")
    for k in ("coin", "side", "size", "minutes"):
        if k not in body:
            raise Invalid(f"{k} is required")
    coin, side = _coin_side(body)
    size = dec(body["size"], "size")
    minutes = body["minutes"]
    if isinstance(minutes, bool) or not isinstance(minutes, int):
        raise Invalid("minutes must be a whole number of minutes")
    ro = body.get("reduce_only", False)
    if not isinstance(ro, bool):
        raise Invalid("reduce_only must be true or false")
    cid = _client_id(body)
    return {"coin": coin, "side": side, "size": size, "minutes": minutes, "reduce_only": ro, "client_id": cid,
            "key": (coin, side, s(size), minutes, ro)}


def _coin(body: Any, keys: tuple[str, ...]) -> str:
    if not isinstance(body, dict):
        raise Invalid("body must be a JSON object")
    for k in body:
        if k not in keys:
            raise Invalid(f"unknown key: {k} (known: {', '.join(keys)})")
    coin = body.get("coin")
    if not isinstance(coin, str) or not RE_COIN.match(coin):
        raise Invalid("coin must be a coin name such as BTC")
    return coin


def parse_leverage(body: Any) -> dict[str, Any]:
    """A leverage body {coin, leverage, mode?}, checked for shape (400 Invalid)."""
    coin = _coin(body, LEVERAGE_KEYS)
    lev = body.get("leverage")
    if isinstance(lev, bool) or not isinstance(lev, int):
        raise Invalid("leverage must be a whole number such as 5")
    mode = body.get("mode")
    if mode is not None and mode not in MODES:
        raise Invalid("mode must be cross or isolated")
    return {"coin": coin, "leverage": lev, "mode": mode}


def parse_margin(body: Any) -> dict[str, Any]:
    """An isolated margin body {coin, add_usdc | remove_usdc}, checked for shape (400 Invalid): the signed amount."""
    coin = _coin(body, MARGIN_KEYS)
    keys = [k for k in ("add_usdc", "remove_usdc") if k in body]
    if len(keys) != 1:
        raise Invalid("give one of add_usdc and remove_usdc")
    amount = dec(body[keys[0]], keys[0])
    if decimals(amount) > 6:
        raise Invalid(f"{keys[0]} has at most 6 decimals")
    return {"coin": coin, "amount": amount if keys[0] == "add_usdc" else -amount}


def price_problem(px: Decimal, sz_decimals: int) -> str | None:
    if decimals(px) > max(0, 6 - sz_decimals):
        return E_PRICE
    if px != px.to_integral_value() and len(px.normalize().as_tuple().digits) > 5:
        return E_TICK
    return None


def act(paper: "Paper", t: int, op: str, body: Any) -> Any:
    """One journaled action at t (a journal row's `t`, `op`, `body`): what the exchange answered it with, or the
    exception it raised, the same on every replay."""
    paper.advance(t)
    if op == "order":
        return paper.place(t, body)
    if op == "modify":
        return paper.modify(t, body["id"], body.get("order"))
    if op == "cancel":
        return paper.cancel(t, body["id"])
    if op == "cancel_all":
        return paper.cancel_all(t, body.get("coin") if isinstance(body, dict) else None)
    if op == "twap":
        return paper.place_twap(t, body)
    if op == "twap_cancel":
        return paper.cancel_twap(t, body["id"])
    if op == "leverage":
        return paper.set_leverage(t, body)
    if op == "margin":
        return paper.update_margin(t, body)
    raise ValueError(f"unknown journal op {op!r}")


def replay(paper: "Paper", rows: list[dict]) -> list[str]:
    """Every journal row in order; returns each row's outcome (`ok`, or the refusal's class name)."""
    out = []
    for row in rows:
        try:
            act(paper, row["t"], row["op"], row["body"])
            out.append("ok")
        except (Invalid, Rejected, Conflict, NotFound) as e:
            out.append(type(e).__name__)
    return out


def fires(o: Order, mark: Decimal) -> bool:
    kind, px = o.trigger
    if px is None:                                  # a trailing stop before its activation price
        return False
    up = (kind != "take_profit") == o.buy           # a buy stop (trailing or not) and a sell take-profit fire upward
    return mark >= px if up else mark <= px


def track(o: Order, mark: Decimal) -> None:
    """A trailing stop at a mark: its watermark (once the mark reaches the activation price) and the trigger the trail
    behind it."""
    if o.watermark is None:
        if o.activation is not None and (mark > o.activation if o.buy else mark < o.activation):
            return
        o.watermark = mark
    else:
        o.watermark = min(o.watermark, mark) if o.buy else max(o.watermark, mark)
    kind, d = o.trail
    step = d if kind == "px" else o.watermark * d
    o.trigger = ("trailing_stop", o.watermark + step if o.buy else o.watermark - step)


class Paper:
    """One account on the world."""

    def __init__(self, world: World, rules: Rules):
        self.w, self.r = world, rules
        # coin settings as of _st, the moment being acted on (each action's now, each hour of advance); a world
        # object without dated settings (one that has no `meta_at`) has one snapshot, read once here as always
        self._st: int | None = None
        self._meta_at = getattr(world, "meta_at", None)
        self._specs: dict[int, tuple[dict, dict, dict]] = {}
        self._spec0 = self._spec_of(world.meta) if self._meta_at is None else None
        self.t: int | None = None
        self.cash = rules.initial                       # the cross balance: an isolated position's margin is apart
        self.realized = self.fees = self.funding = ZERO
        self.forfeit = ZERO                             # equity the liquidator took (negative: a loss it absorbed)
        self.settings: dict[str, tuple[int, bool]] = {}     # coin -> (leverage, cross) set by the account
        self.liq_cooldown = 0                           # whole liquidations until then (after a partial one)
        self.backstops = 0
        self.pos: dict[str, Pos] = {}
        self.orders: list[Order] = []
        self.open: dict[int, Order] = {}
        self.twaps: list[Twap] = []
        self.running: dict[int, Twap] = {}
        self.fills: list[dict] = []
        self.payments: list[dict] = []
        self.by_client: dict[str, int] = {}
        self.twap_by_client: dict[str, int] = {}
        self.depth: dict[str, tuple[int, dict]] = {}    # coin -> (book time, {(side, px): size taken})
        self.curve: list[tuple[int, Decimal, Decimal]] = []  # (time, account value, gross notional) at each hour
                                                             # boundary, each minute with a position, each action
        self.liquidations = 0
        # Inside _hour only (speed; the results are the same without them): each held coin's mark at _mk_t, the
        # time of the event being settled (None: no mark update, so the context's), and a float estimate of
        # account value - maintenance margin kept up to date with those marks (_margin_safe).
        self._mk: dict[str, Decimal | None] | None = None
        self._mk_t: int | None = None
        self._cushion: dict[str, Any] | None = None
        # (t, every coin's mark row at t): what markets() reads once (World.marks_at). Every other mark lookup stays a
        # single-coin read (the account's views follow a catch-up that has just loaded the held coins' hours)
        self._marks_now: tuple[int, dict[str, dict]] | None = None

    # ---- coin settings

    @staticmethod
    def _spec_of(meta: dict) -> tuple[dict, dict, dict]:
        """(the meta reply, coin -> its universe entry, margin table id -> [(lower bound, max leverage)])."""
        return (meta, {u["name"]: u for u in meta.get("universe", [])},
                {t[0]: [(Decimal(x["lowerBound"]), int(x["maxLeverage"])) for x in t[1]["marginTiers"]]
                 for t in meta.get("marginTables", [])})

    def _spec(self) -> tuple[dict, dict, dict]:
        if self._meta_at is None:
            return self._spec0
        m = self._meta_at(self._st)
        sp = self._specs.get(id(m))
        if sp is None or sp[0] is not m:
            sp = self._specs[id(m)] = self._spec_of(m)
        return sp

    @property
    def meta(self) -> dict[str, dict]:
        """coin -> its universe entry in the settings in force at the moment being acted on."""
        return self._spec()[1]

    @property
    def tables(self) -> dict[Any, list[tuple[Decimal, int]]]:
        return self._spec()[2]

    def delisting(self, coin: str, t: int) -> dict | None:
        """The coin's delisting as known at t (delistings.json, or the dated one in force)."""
        at = getattr(self.w, "delistings_at", None)
        return (at(t) if at is not None else self.w.delistings).get(coin)

    # ---- prices

    def ctx(self, coin: str, t: int) -> dict | None:
        """The coin's context of the latest minute <= t (looking back MARK_LOOKBACK minutes for a missing row)."""
        m = floor_to(t, MINUTE)
        for _ in range(MARK_LOOKBACK + 1):
            r = self.w.ctx_hour(floor_to(m, HOUR)).get(m, {}).get(coin)
            if r is not None:
                return r
            m -= MINUTE
        return None

    def mark(self, coin: str, t: int) -> Decimal | None:
        if self._mk is not None and t == self._mk_t and coin in self._mk:
            m = self._mk[coin]
            return m if m is not None else self._ctx_mark(coin, t)
        return self._mark_at(coin, t)

    def _mark_at(self, coin: str, t: int) -> Decimal | None:
        """The mark of the latest update <= t, else the minute context's: what _hour's cache of marks stands in for."""
        if self.w.has_marks:
            mn = self._marks_now
            mr = mn[1].get(coin) if mn is not None and mn[0] == t else self.w.mark_row(coin, t)
            if mr is not None and mr["mark"] is not None:
                return Decimal(mr["mark"])
        return self._ctx_mark(coin, t)

    def _marks_for_view(self, t: int) -> None:
        """Every coin's mark row at t, read once for markets(), which values every coin at t (a world with marks only)."""
        if self.w.has_marks and (self._marks_now is None or self._marks_now[0] != t):
            self._marks_now = (t, self.w.marks_at(t))

    def _ctx_mark(self, coin: str, t: int) -> Decimal | None:
        r = self.ctx(coin, t)
        return Decimal(r["markPx"]) if r and r.get("markPx") else None

    def oracle_before(self, coin: str, t: int) -> Decimal | None:
        """The oracle a settlement at t pays on: the last update before t, else the minute's context."""
        if self.w.has_marks:
            mr = self.w.mark_row(coin, t, strict=True)
            if mr is not None and mr["oracle"] is not None:
                return Decimal(mr["oracle"])
        r = self.ctx(coin, t)
        return Decimal(r["oraclePx"]) if r and r.get("oraclePx") else None

    # ---- margin

    def max_lev(self, coin: str) -> Decimal:
        """The max leverage the maintenance margin of the coin's first tier is half the initial margin at."""
        return Decimal(self.meta.get(coin, {}).get("maxLeverage", 1))

    def strict(self, coin: str) -> bool:
        return self.meta.get(coin, {}).get("marginMode") == "strictIsolated"

    def setting(self, coin: str) -> tuple[int, bool]:
        """(leverage, cross): the account's, else a new address's. A coin's max leverage may have dropped since the
        account chose (dated settings): the leverage counts as at most the max in force; a coin that has become
        strict isolated is isolated once it has no position. Under a position the mode is the position's (cross when
        it has no margin of its own), whatever the settings in force say: the mode never changes under a position.
        Without dated settings the two always agree (set_leverage refuses a switch under a position)."""
        top = int(self.meta.get(coin, {}).get("maxLeverage", 1))
        p = self.pos.get(coin)
        if coin in self.settings:
            lev, cross = self.settings[coin]
            lev = min(lev, top)
        else:
            lev, cross = (top, False) if self.strict(coin) else (min(DEFAULT_LEVERAGE, top), True)
        if p is not None:
            cross = p.margin is None
        elif cross and self.strict(coin):
            cross = False
        return lev, cross

    def tiers(self, coin: str) -> list[tuple[Decimal, int]]:
        """[(notional lower bound, max leverage)]: the coin's margin table; an id below 50 is one tier at that max."""
        u = self.meta.get(coin, {})
        return self.tables.get(u.get("marginTableId"), [(ZERO, int(u.get("maxLeverage", 1)))])

    def tier_cap(self, coin: str, notional: Decimal) -> int:
        """The highest leverage a position of this notional may have."""
        return [lev for lb, lev in self.tiers(coin) if notional >= lb][-1]

    def mm_rate(self, coin: str, notional: Decimal) -> tuple[Decimal, Decimal]:
        """(maintenance rate, deduction) of the tier holding the notional: half the initial margin at the tier's max
        leverage, the deduction keeping the margin continuous across tiers."""
        rate = ded = ZERO
        for i, (lb, lev) in enumerate(self.tiers(coin)):
            if i and notional < lb:
                break
            r = 1 / (2 * (self.max_lev(coin) if i == 0 else Decimal(lev)))
            ded, rate = ded + lb * (r - rate) if i else ZERO, r
        return rate, ded

    def mm(self, coin: str, size: Decimal, mark: Decimal) -> Decimal:
        n = abs(size) * mark
        rate, ded = self.mm_rate(coin, n)
        return n * rate - ded

    def _pm(self, coin: str, p: Pos, t: int) -> tuple[Decimal, Decimal]:
        """(mark, unrealized P&L) of a position; its entry price stands in for a missing mark."""
        m = self.mark(coin, t)
        m = m if m is not None else p.entry
        return m, p.size * (m - p.entry)

    def value(self, t: int) -> Decimal:
        """Account value: cash, isolated margin and every position's unrealized P&L at the mark."""
        v = self.cash
        for c, p in self.pos.items():
            v += self._pm(c, p, t)[1] + (p.margin or ZERO)
        return v

    def cross(self, t: int) -> tuple[Decimal, Decimal, Decimal]:
        """(cross account value, the cross positions' initial margin, their maintenance margin)."""
        v, im, mm = self.cash, ZERO, ZERO
        for c, p in self.pos.items():
            if p.margin is None:
                m, u = self._pm(c, p, t)
                v, im, mm = v + u, im + abs(p.size) * m / self.setting(c)[0], mm + self.mm(c, p.size, m)
        return v, im, mm

    def scopes(self, t: int) -> list[tuple[str | None, Decimal, Decimal]]:
        """[(scope, equity, maintenance margin)]: the cross positions (None) if any, then each isolated position."""
        out: list[tuple[str | None, Decimal, Decimal]] = []
        if any(p.margin is None for p in self.pos.values()):
            v, _, mm = self.cross(t)
            out.append((None, v, mm))
        for c in sorted(self.pos):
            p = self.pos[c]
            if p.margin is not None:
                m, u = self._pm(c, p, t)
                out.append((c, p.margin + u, self.mm(c, p.size, m)))
        return out

    def margin_problem(self, t: int, coin: str, new: Decimal, px: Decimal, fee: Decimal = ZERO) -> str | None:
        """Why exposure added to the coin's position, to `new` at px (fee: what this fill pays), is refused at t, or
        None: the tier at the leverage, the initial margin (cross: of every cross position; isolated: what moves into
        the position), then the account's gross cap."""
        lev, cross = self.setting(coin)
        p = self.pos.get(coin) or Pos()
        m = self.mark(coin, t) or px
        if lev > self.tier_cap(coin, abs(new) * m):
            return E_TIER
        v, im, _ = self.cross(t)
        v -= fee
        if cross:
            if v < im - (abs(p.size) * m / lev if p.size else ZERO) + abs(new) * m / lev:
                return E_MARGIN
        else:
            flip = p.size != 0 and (new > 0) != (p.size > 0)
            free = v - im + ((p.margin or ZERO) + p.size * (m - p.entry) if flip else ZERO)
            if free < (abs(new) if flip or p.size == 0 else abs(new) - abs(p.size)) * m / lev:
                return E_MARGIN
        if self.r.max_leverage is not None:
            tv = self.value(t) - fee
            if tv <= 0 or self.gross(t, coin, new, px) > self.r.max_leverage * tv:
                return E_MARGIN
        return None

    def gross(self, t: int, coin: str | None = None, size: Decimal = ZERO, px: Decimal = ZERO) -> Decimal:
        """Gross notional at the marks; with `coin`, that coin's position replaced by `size` at `px`."""
        g = abs(size) * px if coin is not None else ZERO
        for c, p in self.pos.items():
            if c != coin:
                m = self.mark(c, t)
                g += abs(p.size) * (m if m is not None else p.entry)
        return g

    def maintenance(self, t: int) -> Decimal:
        """Every position's maintenance margin, cross and isolated."""
        return sum((self.mm(c, p.size, self._pm(c, p, t)[0]) for c, p in self.pos.items()), ZERO)

    def quote(self, coin: str, t: int) -> tuple[dict | None, dict | None]:
        """(the book to take from, else the context whose impact prices stand in for it) at t."""
        book, r = self.w.book(coin, t), self.ctx(coin, t)
        if book is not None and (t - book["time"] <= self.r.stale_ms or r is None or book["time"] >= r["time"]):
            return book, None
        if r is not None and r.get("impactPxs"):
            return None, r
        return book, None                           # an old book and no impact price: the old book

    def bbo(self, coin: str, t: int) -> tuple[Decimal | None, Decimal | None]:
        book, r = self.quote(coin, t)
        if book is not None:
            lv = book["levels"]
            return (Decimal(lv[0][0]["px"]) if lv[0] else None), (Decimal(lv[1][0]["px"]) if lv[1] else None)
        if r is not None:
            return Decimal(r["impactPxs"][0]), Decimal(r["impactPxs"][1])
        return None, None

    # ---- time

    def advance(self, now: int) -> None:
        """Settle every market event with time in (t, now], hour by hour. The account's clock starts at its first
        order (place), so reads before it change nothing."""
        if self.t is not None:
            h = floor_to(self.t + 1, HOUR)
            while self.t < now:
                a, b = max(self.t + 1, h), min(now, h + HOUR - 1)
                self._st = a                            # the hour's settings (dated ones change only at 00:00 UTC)
                self._hour(h, a, b)
                self.t = b
                h += HOUR
        self._st = now

    def _hour(self, h: int, a: int, b: int) -> None:
        """The events with a <= time <= b, all inside the hour h. Only coins with a position, an open order or a
        running TWAP can change the account, and a fill comes only from an open order or a TWAP, so the set taken at
        the start covers the hour. Trades fill only a resting order, and only a limit order rests (market and IOC
        orders are canceled, a limit trigger enters as gtc), so trades are read only for coins with a limit order:
        one resting, or a trigger's that may rest once it fires."""
        held = set(self.pos) | {o.coin for o in self.open.values()} | {tw.coin for tw in self.running.values()}
        if not held:
            if a == h:
                self.curve.append((h, self.cash, ZERO))
            return
        ev: list[tuple[int, int, str | None, Any]] = []
        marks: list[tuple[int, str, Decimal | None]] = []    # every update of a held coin, for the cache of marks
        for c in sorted(held):
            ev += [(r["time"], 0, c, r) for r in self.w.funding(c, a, b)]
            d = self.delisting(c, a)
            if d is not None and a <= d["settled_at"] <= b:
                ev.append((d["settled_at"], 1, c, d))
            if self.w.has_marks:
                rows = self.w.mark_changes(c, a, b)
                ev += [(r["time"], 2, c, r) for r in rows if r["mark"] is not None]
                marks += [(r["time"], c, None if r["mark"] is None else Decimal(r["mark"])) for r in rows]
        ctx = self.w.ctx_hour(h)
        m = -(-a // MINUTE) * MINUTE
        while m <= b:
            ev.append((m, 3, None, ctx.get(m, {})))
            m += MINUTE
        for tw in self.running.values():
            k0 = max(tw.sent, -(-(a - tw.created) // TWAP_SLICE_MS))
            k1 = min(tw.slices - 1, (b - tw.created) // TWAP_SLICE_MS)
            ev += [(tw.at(k), 4, tw.coin, tw) for k in range(k0, k1 + 1)]
        for c in sorted({o.coin for o in self.open.values() if o.type == "limit"}):
            ev += [(x["time"], 5, c, x) for x in self.w.trades_between(c, a, b)]
        ev.sort(key=lambda e: (e[0], e[1]))           # stable: block order and coin order kept at one time
        if self.w.has_marks:
            # mark(c, t) of a held coin is its latest update <= t: the update before a, then each one applied
            # before the first event at or after its time (so at one time, funding and settlement see it too)
            marks.sort(key=lambda m: m[0])            # stable: a coin's updates keep their order
            self._mk = {}
            for c in held:
                mr = self.w.mark_row(c, a, strict=True)
                self._mk[c] = Decimal(mr["mark"]) if mr is not None and mr["mark"] is not None else None
        j = 0
        try:
            for t, kind, c, x in ev:
                if self._mk is not None:
                    while j < len(marks) and marks[j][0] <= t:
                        self._mark_moved(*marks[j][1:])
                        j += 1
                    self._mk_t = t
                if kind == 0:
                    self._funding(t, c, x)
                elif kind == 1:
                    self._settle(t, c, x)
                elif kind == 2:
                    self._mark(t, c, Decimal(x["mark"]))
                elif kind == 3:
                    self._minute(t, x)
                elif kind == 4:
                    if x.status == "running":
                        self._slice(x, t)
                elif self.open:
                    self._trade(t, c, x)
        finally:
            self._mk = self._mk_t = self._cushion = None

    def _mark_moved(self, coin: str, mark: Decimal | None) -> None:
        """A held coin's mark update, into the cache of marks and the margin estimate."""
        cu = self._cushion
        if cu is not None and coin in cu["size"]:
            if mark is None:
                self._cushion = None
            else:
                m = float(mark)
                d = m - cu["mark"][coin]
                cu["mark"][coin] = m
                sc = cu["scope"][cu["of"][coin]]
                sc[0] += cu["size"][coin] * d
                sc[1] += abs(cu["size"][coin]) * d * cu["k"][coin]
        self._mk[coin] = mark

    def _margin_safe(self, t: int) -> bool:
        """Whether every scope (the cross positions, each isolated one) is surely above its maintenance margin at t,
        from a float estimate of equity and margin that each mark update moves; recomputed exactly whenever cash or a
        position changed (a fill or a funding payment). True only with a cushion over CUSHION_USDC in each, far above
        the float error of an hour of updates, so it never skips a liquidation the exact check would make. A position
        near its next margin tier gets no estimate (the rate changes there)."""
        if self._mk is None or t != self._mk_t:
            return False
        ver = (len(self.fills), len(self.payments))
        cu = self._cushion
        if cu is None or cu["ver"] != ver:
            if any(self._mk.get(c) is None for c in self.pos):
                return False                          # a position marked by the context: no estimate
            k = {}
            for c, p in self.pos.items():
                n = abs(p.size) * self._mk[c]
                if any(n >= NEAR_TIER * lb for lb, _ in self.tiers(c)[1:]):
                    return False
                k[c] = float(self.mm_rate(c, n)[0])
            cu = self._cushion = {
                "ver": ver, "scope": {sc: [float(v), float(mm)] for sc, v, mm in self.scopes(t)},
                "of": {c: None if p.margin is None else c for c, p in self.pos.items()},
                "size": {c: float(p.size) for c, p in self.pos.items()},
                "mark": {c: float(self._mk[c]) for c in self.pos}, "k": k}
        return all(v - mm > CUSHION_USDC for v, mm in cu["scope"].values())

    def _funding(self, t: int, coin: str, row: dict) -> None:
        p = self.pos.get(coin)
        if p is None:
            return
        oracle = self.oracle_before(coin, t) or self.mark(coin, t) or p.entry
        rate = Decimal(row["fundingRate"])
        pay = -p.size * oracle * rate
        if self.w.has_marks:
            pay = pay.quantize(USDC, rounding=ROUND_DOWN)
        if p.margin is None:
            self.cash += pay
        else:
            p.margin += pay                             # an isolated position pays from, and is paid into, its margin
        self.funding += pay
        p.funding += pay
        self.payments.append({"id": len(self.payments) + 1, "time": t, "coin": coin, "size": p.size, "rate": rate,
                              "oracle": oracle, "usdc": pay})

    def _settle(self, t: int, coin: str, d: dict) -> None:
        """A delisting's settlement: the coin's orders and TWAPs canceled, its position closed at the settlement
        price, no fee."""
        for o in [o for o in self.open.values() if o.coin == coin]:
            if o.id in self.open:
                self._cancel(o, t, "delisted")
        for tw in [tw for tw in self.running.values() if tw.coin == coin]:
            self._end(tw, t, "canceled", "delisted")
        p = self.pos.get(coin)
        if p is None:
            return
        o = Order(len(self.orders) + 1, coin, "sell" if p.size > 0 else "buy", "market", "ioc", abs(p.size), None, True,
                  None, None, t, ("settlement",), updated=t)
        self.orders.append(o)
        self._fill(o, t, Decimal(d["settled_px"]), o.left, maker=False, settlement=True)
        o.reason = "delisted"

    def _triggers(self, t: int, coin: str | None, mark_of) -> None:
        """The waiting triggers (of `coin`, or every coin) at a mark: a trailing stop moves, then each fires or
        waits. A fire can cancel another (a sibling, a closed position's TP/SL), so each is looked at again."""
        for o in [o for o in self.open.values() if o.status == "waiting_trigger" and coin in (None, o.coin)]:
            mark = mark_of(o.coin)
            if o.status != "waiting_trigger" or mark is None:
                continue
            if o.trail is not None:
                track(o, mark)
            if fires(o, mark):
                self._fire(o, t)

    def _fire(self, o: Order, t: int) -> None:
        o.status, o.triggered, o.updated = "open", t, t
        if o.whole:
            p = self.pos.get(o.coin)
            if p is None or (p.size > 0) == o.buy:
                self._cancel(o, t, "reduce_only")
                return
            o.size = abs(p.size)
        self._enter(o, t)

    def _mark(self, t: int, coin: str, mark: Decimal) -> None:
        """A mark update of a held coin: its waiting triggers, then the account's margin."""
        self._triggers(t, coin, lambda c: mark)
        if coin in self.pos and not self._margin_safe(t):
            self._margin_check(t)

    def _minute(self, m: int, rows: dict[str, dict]) -> None:
        if not self.w.has_marks:                      # with a marks stream, triggers fire at the mark's updates
            self._triggers(m, None, lambda c: Decimal(rows[c]["markPx"]) if rows.get(c, {}).get("markPx") else None)
        if self.pos:
            self._margin_check(m)
        if m % HOUR == 0 or self.pos or (self.curve and self.curve[-1][2] > 0):     # and the minute it went flat
            self.curve.append((m, self.value(m), self.gross(m)))

    def _trade(self, t: int, coin: str, x: dict) -> None:
        px, sz = Decimal(x["px"]), Decimal(x["sz"])
        for o in [o for o in self.open.values() if o.coin == coin and o.status == "open"]:
            if o.status != "open":                      # canceled by an earlier fill of this trade
                continue
            lim = o.limit_px
            if (px < lim) if o.buy else (px > lim):
                q = min(o.left, sz)                     # what traded beyond the limit would have met this order first
            elif px == lim:
                if o.queue >= sz:
                    o.queue -= sz
                    continue
                q, o.queue = min(sz - o.queue, o.left), ZERO
            else:
                continue
            self._fill(o, t, lim, q, maker=True)

    def _slice(self, tw: Twap, t: int) -> None:
        """A TWAP's next slice at t: up to the elapsed share of the total, at most TWAP_CATCH_UP even slices."""
        k = tw.sent
        tw.sent += 1
        tw.updated = t
        lot = Decimal(1).scaleb(-int(self.meta.get(tw.coin, {}).get("szDecimals", 0)))
        want = min(tw.size * (k + 1) / tw.slices - tw.filled, TWAP_CATCH_UP * tw.size / tw.slices)
        want = want.quantize(lot, rounding=ROUND_DOWN) if want > 0 else ZERO
        m = self.mark(tw.coin, t)
        if want > 0 and m is not None:
            o = Order(0, tw.coin, tw.side, "market", "ioc", want, None, tw.reduce_only, None, None, t, ("twap",),
                      updated=t, twap=tw.id)
            self._take(o, t, m * (1 + TWAP_SLIPPAGE if tw.buy else 1 - TWAP_SLIPPAGE))
            tw.filled += o.filled
            tw.notional += o.notional
            if o.reason == "reduce_only":
                self._end(tw, t, "canceled", "reduce_only")
                return
        if tw.sent >= tw.slices or tw.filled >= tw.size:
            self._end(tw, t, "finished")

    def _end(self, tw: Twap, t: int, status: str, reason: str | None = None) -> None:
        tw.status, tw.reason, tw.updated = status, reason, t
        self.running.pop(tw.id, None)

    # ---- execution

    def _start(self, o: Order, t: int) -> None:
        """A new order at t: a trigger waits, anything else enters."""
        if o.trigger is not None:
            o.status = "waiting_trigger"
            self.open[o.id] = o
        else:
            self._enter(o, t)

    def _enter(self, o: Order, t: int) -> None:
        """A live order at t: take what crosses, then rest (GTC, ALO) or cancel the rest (market, IOC)."""
        if o.type == "market":
            m = self.mark(o.coin, t)
            lim = None if m is None else m * (1 + self.r.slippage if o.buy else 1 - self.r.slippage)
            self._take(o, t, lim)
        elif o.tif != "alo":
            self._take(o, t, o.limit_px)
        if o.status != "open":
            return
        if o.type == "market" or o.tif == "ioc":
            self._cancel(o, t, "ioc")
        else:
            book = self.w.book(o.coin, t)
            side = book["levels"][0 if o.buy else 1] if book else []
            o.queue = next((Decimal(lv["sz"]) for lv in side if Decimal(lv["px"]) == o.limit_px), ZERO)
            self.open[o.id] = o

    def _take(self, o: Order, t: int, lim: Decimal | None) -> None:
        book, r = self.quote(o.coin, t)
        if r is not None:
            px = Decimal(r["impactPxs"][1 if o.buy else 0])
            if lim is None or (px <= lim if o.buy else px >= lim):
                self._fill(o, t, px, o.left, maker=False, stale=True)
            return
        if book is None:
            return
        side = 1 if o.buy else 0
        dep = self.depth.get(o.coin)
        if dep is None or dep[0] != book["time"]:
            dep = self.depth[o.coin] = (book["time"], {})
        for lv in book["levels"][side]:
            if o.status != "open" or o.left <= 0:
                break
            px = Decimal(lv["px"])
            if lim is not None and (px > lim if o.buy else px < lim):
                break
            k = (side, lv["px"])
            avail = Decimal(lv["sz"]) - dep[1].get(k, ZERO)
            if avail > 0:
                got = self._fill(o, t, px, min(avail, o.left), maker=False, filler=bool(book.get("_filler")))
                if got:
                    dep[1][k] = dep[1].get(k, ZERO) + got

    def _fill(self, o: Order, t: int, px: Decimal, q: Decimal, *, maker: bool, settlement: bool = False,
              stale: bool = False, filler: bool = False, backstop: bool = False) -> Decimal:
        """Fill q of o at px (reduce-only clipped; a fill the margin refuses cancels o; a delisting's settlement and a
        backstop pay no fee; `stale`: at an impact price in place of a stale book; `filler`: against a filler book).
        An isolated position's margin moves in from cash as it grows, and back with its realized P&L as it shrinks
        (a backstop's goes to the liquidator, as does a liquidation's loss beyond the margin). Returns the size."""
        p = self.pos.get(o.coin) or Pos()
        s0 = p.size
        if o.reduce_only:
            if s0 == 0 or (s0 > 0) == o.buy:
                self._cancel(o, t, "reduce_only")
                return ZERO
            q = min(q, abs(s0))
        d = q if o.buy else -q
        new = s0 + d
        fee = ZERO if settlement or backstop else q * px * (self.r.maker if maker else self.r.taker)
        if not o.liquidation and abs(new) > abs(s0) and self.margin_problem(t, o.coin, new, px, fee):
            self._cancel(o, t, "margin")
            return ZERO
        realized = closed = ZERO
        if s0 != 0 and (s0 > 0) != (d > 0):             # against the position
            closed = min(q, abs(s0))
            realized = closed * (px - p.entry) * (1 if s0 > 0 else -1)
            entry = ZERO if new == 0 else (p.entry if (new > 0) == (s0 > 0) else px)
        else:
            entry = (abs(s0) * p.entry + q * px) / (abs(s0) + q)
        lev, cross = self.setting(o.coin)
        margin = None
        if cross and p.margin is None:
            self.cash += realized - fee
        else:
            margin = p.margin or ZERO
            back = realized
            if closed:                                  # its share of the margin comes back with its P&L
                rel = margin * closed / abs(s0)
                margin -= rel
                back += rel
                if back < 0 and new != 0 and (new > 0) == (s0 > 0) and not backstop:
                    margin, back = margin + back, ZERO  # a loss beyond that share: from the margin left
            if backstop or (o.liquidation and back < 0):
                self.forfeit += back
            else:
                self.cash += back
            grown = abs(new) if new != 0 and (s0 == 0 or (new > 0) != (s0 > 0)) else max(abs(new) - abs(s0), ZERO)
            if grown:
                im = grown * (self.mark(o.coin, t) or px) / lev
                self.cash -= im
                margin += im
            self.cash -= fee
        self.realized += realized
        self.fees += fee
        if new == 0:
            self.pos.pop(o.coin, None)
        elif s0 == 0 or (new > 0) != (s0 > 0):           # opened, or flipped: a new position
            self.pos[o.coin] = Pos(new, entry, ZERO, ZERO, t, margin)
        else:
            self.pos[o.coin] = Pos(new, entry, p.realized + realized, p.funding, p.opened, margin)
        first = o.filled == 0
        o.filled += q
        o.notional += q * px
        o.updated = t
        self.fills.append({"id": len(self.fills) + 1, "order_id": o.id, "time": t, "coin": o.coin, "side": o.side,
                           "px": px, "size": q, "fee": fee, "maker": maker, "realized": realized, "after": new,
                           "liquidation": o.liquidation, "settlement": settlement,
                           **({"backstop": True} if backstop else {}),
                           **({"stale_book": True} if stale else {}), **({"filler_book": True} if filler else {}),
                           **({"twap_id": o.twap} if o.twap else {})})
        if o.left <= 0:
            o.status = "filled"
            self.open.pop(o.id, None)
            self._activate(o, t)
        if first and o.parent is not None:              # an order-linked TP/SL: the other one goes
            for c in self.orders[o.parent - 1].children:
                if c != o.id and c in self.open:
                    self._cancel(self.orders[c - 1], t, "sibling_filled")
        if s0 != 0 and (new == 0 or (new > 0) != (s0 > 0)):     # closed or flipped: its whole-position TP/SLs go
            for w in [w for w in self.open.values() if w.whole and w.coin == o.coin and w.status == "waiting_trigger"]:
                self._cancel(w, t, "position_closed")
        return q

    def _activate(self, o: Order, t: int) -> None:
        """A parent filled (or filled in part and canceled for margin): its TP/SL orders wait for their triggers."""
        for c in o.children:
            ch = self.orders[c - 1]
            if ch.status == "waiting_parent":
                ch.status, ch.updated = "waiting_trigger", t

    def _cancel(self, o: Order, t: int, reason: str) -> None:
        o.status, o.reason, o.updated = "canceled", reason, t
        self.open.pop(o.id, None)
        if reason == "margin" and o.filled > 0:
            self._activate(o, t)
        for c in o.children:
            if self.orders[c - 1].status == "waiting_parent":
                self._cancel(self.orders[c - 1], t, "parent_canceled")

    def _margin_check(self, t: int) -> None:
        """Liquidate each scope whose equity is below its maintenance margin at t."""
        for scope, v, mm in self.scopes(t):
            if v < mm:
                self._liquidate(t, scope)

    def _in_scope(self, coin: str, scope: str | None) -> bool:
        """Whether the coin's orders go with a liquidation of the scope: cross, every coin's but an isolated
        position's; isolated, its own."""
        if scope is not None:
            return coin == scope
        p = self.pos.get(coin)
        return p is None or p.margin is None

    def _scope_coins(self, scope: str | None) -> list[str]:
        """The coins of the scope's positions: every cross one (None), or the isolated one."""
        return [c for c in sorted(self.pos) if (self.pos[c].margin is None) == (scope is None) and scope in (None, c)]

    def _liquidate(self, t: int, scope: str | None) -> None:
        """A liquidation of the scope (None: the cross positions) at t: its orders and TWAPs canceled, its positions
        sent to the book as market orders (over LIQ_PARTIAL_USDC only LIQ_PARTIAL_SHARE of one, outside the cooldown
        after a partial one), what the book cannot take left; then the backstop if the equity is below BACKSTOP x the
        maintenance margin."""
        self.liquidations += 1
        for o in list(self.open.values()):
            if o.id in self.open and self._in_scope(o.coin, scope):
                self._cancel(o, t, "liquidation")
        for tw in list(self.running.values()):
            if self._in_scope(tw.coin, scope):
                self._end(tw, t, "canceled", "liquidation")
        partial = False
        for c in self._scope_coins(scope):
            p = self.pos[c]
            q = abs(p.size)
            if t >= self.liq_cooldown and q * self._pm(c, p, t)[0] > LIQ_PARTIAL_USDC:
                lot = Decimal(1).scaleb(-int(self.meta.get(c, {}).get("szDecimals", 0)))
                part = (q * LIQ_PARTIAL_SHARE).quantize(lot, rounding=ROUND_DOWN)
                if part > 0:
                    q, partial = part, True
            o = Order(len(self.orders) + 1, c, "sell" if p.size > 0 else "buy", "market", "ioc", q, None, True,
                      None, None, t, ("liquidation",), updated=t, liquidation=True)
            self.orders.append(o)
            self._take(o, t, None)
            if o.status == "open":
                self._cancel(o, t, "liquidation")
        if partial:
            self.liq_cooldown = t + LIQ_COOLDOWN_MS
        for sc, v, mm in self.scopes(t):
            if sc == scope and v < BACKSTOP * mm:
                self._backstop(t, scope)
        if scope is None and self.cash < 0 and all(p.margin is not None for p in self.pos.values()):
            self.forfeit += self.cash                   # nothing cross is left to pay for it: the liquidator's loss
            self.cash = ZERO

    def _backstop(self, t: int, scope: str | None) -> None:
        """The liquidator takes the scope's positions at the mark, no fee, and its equity: an isolated position's
        margin, or the cross balance."""
        self.backstops += 1
        for c in self._scope_coins(scope):
            p = self.pos[c]
            o = Order(len(self.orders) + 1, c, "sell" if p.size > 0 else "buy", "market", "ioc", abs(p.size), None, True,
                      None, None, t, ("liquidation",), updated=t, liquidation=True)
            self.orders.append(o)
            self._fill(o, t, self._pm(c, p, t)[0], o.left, maker=False, backstop=True)
        if scope is None:
            self.forfeit += self.cash
            self.cash = ZERO

    # ---- the account's actions

    def _listed(self, coin: str, now: int) -> tuple[dict, Decimal]:
        """(the coin's universe entry, its mark) if an order may name it at now."""
        u, r = self.meta.get(coin), self.w.ctx_at(now).get(coin)
        if u is None or r is None or delisted(r) or not r.get("markPx") or self.w.settled(coin, now):
            raise Invalid(f"coin {coin} is not listed (GET /v1/markets lists the coins)")
        return u, self.mark(coin, now) or Decimal(r["markPx"])

    def _new(self, now: int, spec: dict) -> Order:
        """The exchange's rules for a parsed order at now (Rejected), then the order and its TP/SL orders, listed."""
        coin = spec["coin"]
        u, mark = self._listed(coin, now)
        szd = int(u.get("szDecimals", 0))
        size, lim, trig, tpsl = spec["size"], spec["limit_px"], spec["trigger"], spec["tpsl"]
        rule = f"{coin} prices have at most 5 significant figures and {max(0, 6 - szd)} decimals"
        if decimals(size) > szd:
            raise Rejected(f"{E_SIZE} {coin} sizes have at most {szd} decimals")
        for px in [lim] + [x for _, _, x in tpsl]:
            if px is not None:
                problem = price_problem(px, szd)
                if problem:
                    raise Rejected(f"{problem} {rule}")
                if not mark / 5 < px <= mark * 5:
                    raise Rejected(E_BAND)
        named = [("trigger_px", trig[1] if trig else None), ("activation_px", spec["activation"]),
                 ("trail_px", spec["trail"][1] if spec["trail"] and spec["trail"][0] == "px" else None)]
        for name, px in named + [(f"{k} trigger_px", px) for k, px, _ in tpsl]:
            if px is not None and price_problem(px, szd):
                raise Rejected(f"{E_TPSL} {name}: {rule}")
        p = self.pos.get(coin)
        s0 = p.size if p else ZERO
        buy = spec["side"] == "buy"
        if spec["whole"] and (s0 == 0 or (s0 > 0) == buy):
            raise Rejected(E_REDUCE)
        closes = spec["reduce_only"] and s0 != 0 and (s0 > 0) != buy and size >= abs(s0)
        if not spec["whole"] and size * (lim or mark) < self.r.min_usdc and not closes:  # a whole close may pass
            raise Rejected(E_MIN)
        if spec["reduce_only"] and trig is None and (s0 == 0 or (s0 > 0) == buy):
            raise Rejected(E_REDUCE)
        probes = [(spec["side"], trig)] if trig else []
        probes += [("sell" if buy else "buy", (k, px)) for k, px, _ in tpsl]
        for side, tg in probes:
            if fires(Order(0, coin, side, "market", "ioc", size, None, False, tg, None, now), mark):
                raise Rejected(f"{E_TPSL} The mark price {s(mark)} already meets the trigger")
        new = s0 + (size if buy else -size)
        if trig is None and not spec["reduce_only"] and abs(new) > abs(s0):
            problem = self.margin_problem(now, coin, new, lim or mark)
            if problem:
                raise Rejected(problem)
        if spec["tif"] == "alo":
            bid, ask = self.bbo(coin, now)
            if (ask is not None and lim >= ask) if buy else (bid is not None and lim <= bid):
                raise Rejected(E_ALO.format(bid=s(bid), ask=s(ask)))
        o = Order(len(self.orders) + 1, coin, spec["side"], spec["type"], spec["tif"], size, lim, spec["reduce_only"],
                  trig, spec["client_id"], now, spec["key"], updated=now, trigger_doc=spec["trigger_doc"],
                  trail=spec["trail"], activation=spec["activation"], whole=spec["whole"])
        self.orders.append(o)
        if o.trail is not None:
            track(o, mark)
        for kind, px, clim in tpsl:
            c = Order(len(self.orders) + 1, coin, "sell" if buy else "buy", "limit" if clim else "market",
                      "gtc" if clim else "ioc", size, clim, True, (kind, px), None, now, (), status="waiting_parent",
                      updated=now, trigger_doc={"kind": kind, "trigger_px": s(px)}, parent=o.id)
            self.orders.append(c)
            self.open[c.id] = c
            o.children += (c.id,)
        return o

    def place(self, now: int, body: Any) -> tuple[Order, list[dict], bool]:
        """A new order at now: (the order, its fills at now, whether it is new). A repeated client_id with the same
        body returns the first order; with another body it is a Conflict."""
        spec = parse(body)
        self._st = now
        if self.t is None:
            self.t = now
        cid = spec["client_id"]
        if cid is not None and cid in self.by_client:
            o = self.orders[self.by_client[cid] - 1]
            if o.key != spec["key"]:
                raise Conflict(f"client_id {cid!r} was used by order {o.id} with another body")
            return o, [f for f in self.fills if f["order_id"] == o.id], False
        o = self._new(now, spec)
        if cid is not None:
            self.by_client[cid] = o.id
        n = len(self.fills)
        self._start(o, now)
        self.curve.append((now, self.value(now), self.gross(now)))
        return o, self.fills[n:], True

    def body_of(self, o: Order) -> dict[str, Any]:
        """An open order as a body: what a modify changes. Its size is what is left; a fired trigger is a plain
        order."""
        b: dict[str, Any] = {"coin": o.coin, "side": o.side, "type": o.type, "reduce_only": o.reduce_only,
                             "size": "position" if o.whole and o.triggered is None else s(o.left)}
        if o.type == "limit":
            b.update(limit_px=s(o.limit_px), tif=o.tif)
        if o.trigger_doc is not None and o.triggered is None:
            b["trigger"] = dict(o.trigger_doc)
        return b

    def modify(self, now: int, oid: int, changes: Any) -> tuple[Order, Order, list[dict]]:
        """An open order replaced at now: (the new order, the old one, the new one's fills at now). The new order is
        checked as any order is (the old one stays if it is refused); it keeps the old one's client_id and TP/SL
        links."""
        self._st = now
        o = self.order(oid)
        if o.id not in self.open:
            raise Conflict(f"order {oid} is {o.status}, not open")
        if not isinstance(changes, dict) or not changes:
            raise Invalid(f"body must be a JSON object of the fields to change ({', '.join(MODIFY_KEYS)})")
        bad = sorted(set(changes) - set(MODIFY_KEYS))
        if bad:
            raise Invalid(f"a modify changes {', '.join(MODIFY_KEYS)}, not {', '.join(bad)} (cancel and place another)")
        old = self.body_of(o)
        if "type" in changes:                       # another type: the old one's limit and tif do not carry over
            old.pop("limit_px", None)
            old.pop("tif", None)
        spec = parse({k: v for k, v in {**old, **changes}.items() if v is not None})
        if o.children and (spec["trigger"] is not None or spec["reduce_only"]):
            raise Invalid("an order with TP/SL orders stays an order without trigger or reduce_only")
        if o.parent is not None and spec["trigger"] is None:
            raise Invalid("a TP/SL order keeps a trigger")
        new = self._new(now, spec)
        new.client_id = o.client_id
        if o.client_id is not None:
            self.by_client[o.client_id] = new.id
        new.parent, new.children, o.children = o.parent, o.children, ()
        for c in new.children:
            self.orders[c - 1].parent = new.id
        if new.parent is not None:
            par = self.orders[new.parent - 1]
            par.children = tuple(new.id if c == o.id else c for c in par.children)
        waiting_parent = o.status == "waiting_parent"
        self._cancel(o, now, "modified")
        n = len(self.fills)
        if waiting_parent:
            new.status = "waiting_parent"
            self.open[new.id] = new
        else:
            self._start(new, now)
        self.curve.append((now, self.value(now), self.gross(now)))
        return new, o, self.fills[n:]

    def order(self, oid: int) -> Order:
        if not 1 <= oid <= len(self.orders):
            raise NotFound(f"no order {oid}")
        return self.orders[oid - 1]

    def cancel(self, now: int, oid: int) -> Order:
        o = self.order(oid)
        if o.id not in self.open:
            raise Conflict(f"order {oid} is {o.status}, not open")
        self._cancel(o, now, "user")
        return o

    def cancel_all(self, now: int, coin: str | None = None) -> list[Order]:
        out = [o for o in self.open.values() if coin is None or o.coin == coin]
        for o in out:
            if o.id in self.open:
                self._cancel(o, now, "user")
        return out

    def place_twap(self, now: int, body: Any) -> tuple[Twap, list[dict], bool]:
        """A TWAP at now: (the TWAP, its first slice's fills, whether it is new); a repeated client_id as place's."""
        spec = parse_twap(body)
        self._st = now
        if self.t is None:
            self.t = now
        cid = spec["client_id"]
        if cid is not None and cid in self.twap_by_client:
            tw = self.twaps[self.twap_by_client[cid] - 1]
            if tw.key != spec["key"]:
                raise Conflict(f"client_id {cid!r} was used by TWAP {tw.id} with another body")
            return tw, [f for f in self.fills if f.get("twap_id") == tw.id], False
        coin, size, minutes = spec["coin"], spec["size"], spec["minutes"]
        u, mark = self._listed(coin, now)
        szd = int(u.get("szDecimals", 0))
        if decimals(size) > szd:
            raise Rejected(f"{E_SIZE} {coin} sizes have at most {szd} decimals")
        if not TWAP_MINUTES[0] <= minutes <= TWAP_MINUTES[1]:
            raise Rejected(E_TWAP_TIME.format(m=minutes))
        if size * mark < TWAP_USDC_PER_MINUTE * minutes:
            raise Rejected(E_TWAP_MIN.format(usdc=TWAP_USDC_PER_MINUTE * minutes))
        p = self.pos.get(coin)
        s0 = p.size if p else ZERO
        buy = spec["side"] == "buy"
        if spec["reduce_only"] and (s0 == 0 or (s0 > 0) == buy):
            raise Rejected(E_REDUCE)
        new = s0 + (size if buy else -size)
        if not spec["reduce_only"] and abs(new) > abs(s0):
            problem = self.margin_problem(now, coin, new, mark)
            if problem:
                raise Rejected(problem)
        tw = Twap(len(self.twaps) + 1, coin, spec["side"], size, minutes, spec["reduce_only"], cid, now, spec["key"],
                  updated=now)
        self.twaps.append(tw)
        self.running[tw.id] = tw
        if cid is not None:
            self.twap_by_client[cid] = tw.id
        n = len(self.fills)
        self._slice(tw, now)
        self.curve.append((now, self.value(now), self.gross(now)))
        return tw, self.fills[n:], True

    def twap(self, tid: int) -> Twap:
        if not 1 <= tid <= len(self.twaps):
            raise NotFound(f"no TWAP {tid}")
        return self.twaps[tid - 1]

    def cancel_twap(self, now: int, tid: int) -> Twap:
        tw = self.twap(tid)
        if tw.id not in self.running:
            raise Conflict(f"TWAP {tid} is {tw.status}, not running")
        self._end(tw, now, "canceled", "user")
        return tw

    def set_leverage(self, now: int, body: Any) -> dict:
        """A coin's leverage and margin mode from now (Hyperliquid's updateLeverage): the setting's view."""
        spec = parse_leverage(body)
        self._st = now
        if self.t is None:
            self.t = now
        coin, lev = spec["coin"], spec["leverage"]
        u, mark = self._listed(coin, now)
        top = int(u.get("maxLeverage", 1))
        if not 1 <= lev <= top:
            raise Rejected(f"{E_LEVERAGE}: {coin} takes 1 to {top}")
        old, cross = self.setting(coin)
        to_cross = cross if spec["mode"] is None else spec["mode"] == "cross"
        p = self.pos.get(coin)
        if to_cross and self.strict(coin) and not (p is not None and p.margin is None):
            # a cross position on a coin that became strict isolated (dated settings) keeps its mode while it lasts
            raise Rejected(f"{coin} is strict isolated: its margin mode is isolated")
        if p is not None:
            if to_cross != (p.margin is None):
                raise Rejected(E_SWITCH)
            m, upnl = self._pm(coin, p, now)
            n = abs(p.size) * m
            if lev > self.tier_cap(coin, n):
                raise Rejected(E_TIER)
            if lev < old:
                if to_cross:
                    v, im, _ = self.cross(now)
                    short = v < im - n / old + n / lev
                else:
                    short = p.margin + upnl < n / lev
                if short:
                    raise Rejected(E_LOWER)
        self.settings[coin] = (lev, to_cross)
        return self.setting_view(coin)

    def update_margin(self, now: int, body: Any) -> dict:
        """Margin moved into (add_usdc) or out of (remove_usdc) an isolated position, from or to the cross balance
        (Hyperliquid's updateIsolatedMargin): the position's view."""
        spec = parse_margin(body)
        self._st = now
        if self.t is None:
            self.t = now
        coin, amount = spec["coin"], spec["amount"]
        self._listed(coin, now)
        p = self.pos.get(coin)
        if p is None or p.margin is None:
            raise Rejected(f"no isolated {coin} position: margin moves in and out of an open isolated position")
        m, upnl = self._pm(coin, p, now)
        if amount > 0:
            v, im, _ = self.cross(now)
            if v - im < amount:
                raise Rejected(E_TRANSFER)
        else:
            if self.strict(coin):
                raise Rejected(f"{coin} is strict isolated: its margin cannot be removed")
            n = abs(p.size) * m
            if p.margin + amount + upnl < max(n / self.setting(coin)[0], TRANSFER_SHARE * n):
                raise Rejected(E_TRANSFER)
        p.margin += amount
        self.cash -= amount
        return self.position_view(coin, now)

    # ---- views (strings out)

    def liq_px(self, coin: str, t: int) -> Decimal | None:
        """The mark of `coin` at which its scope's equity meets its maintenance margin (the other marks fixed; the rate
        of the tier the position is in now): Hyperliquid's liquidation price formula."""
        p = self.pos[coin]
        m, u = self._pm(coin, p, t)
        rate, ded = self.mm_rate(coin, abs(p.size) * m)
        if p.margin is None:
            v, _, mm = self.cross(t)
            base, others = v - u, mm - self.mm(coin, p.size, m)
        else:
            base, others = p.margin, ZERO
        px = (others - ded - base + p.size * p.entry) / (p.size - abs(p.size) * rate)
        return px if px > 0 else None

    def setting_view(self, coin: str) -> dict:
        lev, cross = self.setting(coin)
        return {"coin": coin, "leverage": lev, "margin_mode": "cross" if cross else "isolated",
                "max_leverage": int(self.meta.get(coin, {}).get("maxLeverage", 1))}

    def position_view(self, coin: str, now: int) -> dict:
        self._st = now
        p = self.pos[coin]
        m, u = self._pm(coin, p, now)
        n = abs(p.size) * m
        lev = self.setting(coin)[0]
        return {"coin": coin, "size": s(p.size), "entry_px": s(p.entry, PX), "mark_px": s(m),
                "notional_usdc": s(n, USDC), "unrealized_pnl_usdc": s(u, USDC),
                "realized_pnl_usdc": s(p.realized, USDC), "funding_usdc": s(p.funding, USDC),
                "margin_mode": "cross" if p.margin is None else "isolated", "leverage": lev,
                "margin_usdc": s(n / lev if p.margin is None else p.margin, USDC),
                "maintenance_margin_usdc": s(self.mm(coin, p.size, m), USDC),
                "liquidation_px": s(self.liq_px(coin, now), PX), "opened_at": iso(p.opened)}

    def account(self, now: int) -> dict:
        self._st = now
        positions = [self.position_view(c, now) for c in sorted(self.pos)]
        upnl = sum((self._pm(c, p, now)[1] for c, p in self.pos.items()), ZERO)
        gross = self.gross(now)
        iso_margin = sum((p.margin for p in self.pos.values() if p.margin is not None), ZERO)
        cv, cim, cmm = self.cross(now)
        v = self.cash + iso_margin + upnl
        return {"as_of": iso(now), "initial_balance_usdc": s(self.r.initial), "account_value_usdc": s(v, USDC),
                "cash_usdc": s(self.cash, USDC), "isolated_margin_usdc": s(iso_margin, USDC),
                "unrealized_pnl_usdc": s(upnl, USDC),
                "realized_pnl_usdc": s(self.realized, USDC), "fees_paid_usdc": s(self.fees, USDC),
                "funding_usdc": s(self.funding, USDC), "gross_notional_usdc": s(gross, USDC),
                "gross_leverage": s(gross / v, Decimal("1e-4")) if v > 0 else None,
                "max_gross_leverage": s(self.r.max_leverage),
                "cross_account_value_usdc": s(cv, USDC), "cross_margin_used_usdc": s(cim, USDC),
                "available_usdc": s(cv - cim, USDC), "maintenance_margin_usdc": s(self.maintenance(now), USDC),
                "forfeited_to_liquidator_usdc": s(self.forfeit, USDC),
                "leverage": [self.setting_view(c) for c in sorted(self.settings)],
                "positions": positions, "open_orders": len(self.open), "running_twaps": len(self.running),
                "fills": len(self.fills)}

    def trigger_view(self, o: Order) -> dict | None:
        if o.trigger is None:
            return None
        if o.trail is None:
            return {"kind": o.trigger[0], "trigger_px": s(o.trigger[1])}
        return {**o.trigger_doc, "watermark_px": s(o.watermark), "trigger_px": s(o.trigger[1], PX)}

    def order_view(self, o: Order) -> dict:
        size = o.size
        if o.whole and o.triggered is None:             # follows the position until it fires
            size = abs(self.pos[o.coin].size) if o.status == "waiting_trigger" and o.coin in self.pos else ZERO
        return {"id": o.id, "client_id": o.client_id, "coin": o.coin, "side": o.side, "type": o.type, "tif": o.tif,
                "size": s(size), "limit_px": s(o.limit_px), "reduce_only": o.reduce_only,
                "trigger": self.trigger_view(o), "whole_position": o.whole, "parent_id": o.parent,
                "tpsl_ids": list(o.children), "status": o.status, "filled_size": s(o.filled),
                "avg_fill_px": s(o.notional / o.filled, PX) if o.filled else None,
                "cancel_reason": o.reason, "created_at": iso(o.created), "updated_at": iso(o.updated),
                "triggered_at": iso(o.triggered), "liquidation": o.liquidation}

    def twap_view(self, tw: Twap) -> dict:
        return {"id": tw.id, "client_id": tw.client_id, "coin": tw.coin, "side": tw.side, "size": s(tw.size),
                "minutes": tw.minutes, "reduce_only": tw.reduce_only, "status": tw.status,
                "filled_size": s(tw.filled), "avg_fill_px": s(tw.notional / tw.filled, PX) if tw.filled else None,
                "slices_done": tw.sent, "slices_total": tw.slices, "cancel_reason": tw.reason,
                "created_at": iso(tw.created), "ends_at": iso(tw.at(tw.slices - 1)), "updated_at": iso(tw.updated)}

    def fill_view(self, f: dict) -> dict:
        return {"id": f["id"], "order_id": f["order_id"] or None, "twap_id": f.get("twap_id"), "time": iso(f["time"]),
                "coin": f["coin"], "side": f["side"], "px": s(f["px"]), "size": s(f["size"]),
                "notional_usdc": s(f["px"] * f["size"], USDC), "fee_usdc": s(f["fee"], USDC),
                "liquidity": "maker" if f["maker"] else "taker", "realized_pnl_usdc": s(f["realized"], USDC),
                "position_after": s(f["after"]), "liquidation": f["liquidation"],
                "backstop": f.get("backstop", False), "settlement": f.get("settlement", False)}

    @staticmethod
    def payment_view(p: dict) -> dict:
        return {"id": p["id"], "time": iso(p["time"]), "coin": p["coin"], "position_size": s(p["size"]),
                "funding_rate": s(p["rate"]),
                "oracle_px": s(p["oracle"]), "payment_usdc": s(p["usdc"], USDC)}

    def markets(self, now: int) -> list[dict]:
        """The coins an order may name at now, with the rules that apply to them."""
        self._st = now
        self._marks_for_view(now)
        ctx = self.w.ctx_at(now)
        out = []
        for name, u in self.meta.items():
            r = ctx.get(name)
            if r is None or delisted(r) or not r.get("markPx") or self.w.settled(name, now):
                continue
            szd = int(u.get("szDecimals", 0))
            lev, cross = self.setting(name)
            tiers = self.tiers(name)
            out.append({"coin": name, "size_decimals": szd, "price_decimals": max(0, 6 - szd), "price_sig_figs": 5,
                        "max_leverage": u.get("maxLeverage"), "leverage": lev,
                        "margin_mode": "cross" if cross else "isolated",
                        "margin_modes": ["isolated"] if self.strict(name) else list(MODES),
                        **({"margin_tiers": [{"from_notional_usdc": s(lb), "max_leverage": x} for lb, x in tiers]}
                           if len(tiers) > 1 else {}),
                        "mark_px": s(self.mark(name, now) or Decimal(r["markPx"]))})
        return sorted(out, key=lambda x: x["coin"])
