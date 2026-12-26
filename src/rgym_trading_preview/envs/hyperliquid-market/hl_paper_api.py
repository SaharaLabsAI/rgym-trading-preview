"""The paper exchange's REST API at `proxy-papertrade.internal`: the routes, the journal and the views over
hl_paper.Paper. PaperDesk is a mix-in for the environment that serves the exchange: market_env.MarketEnv mixes it in
and serves it over the market world. It holds nothing of the market's own (the hooks below are its whole contact with
the market), so an environment over another source of the same market data could mix it in and an agent would see the
same exchange.

One account per agent (X-RGYM-Agent), a REST API under /v1 (`GET /` lists it). Every action (an order, a modify, a
cancel, a TWAP or its cancel, a leverage setting, an isolated margin change) is appended to `<state_dir>/<agent>/journal.jsonl` with its time before it is answered,
with fsync; that journal and `rules.json` (the account's rules, fixed when it opens) are the account. After a restart
the first request of an agent replays its journal against the market, which gives the same account (hl_paper is
deterministic); the task's grader replays it to the run's end. `account.json` is the view after the last action that
succeeded, at that action's time (its `as_of`), for people. Provenance `authored` (source `papertrade`, rule
`paper:<op>`).

A start on a restored state (a run forked from a checkpoint starts on a copy of the saved state): the runtime's
hook `check_restored` rebuilds every account with a journal as a restart does, from its journal and rules.json, brought to
the time of its saved `account.json` (the journal up to the last action that succeeded at that `as_of`, then the view at
`as_of`), and compares the two views field by field; the first difference fails the check (`<agent>: <field>: saved …,
rebuilt …`). It runs in the worker thread, on accounts of its own: it journals nothing and leaves `papers` as it was,
so each agent's first request rebuilds its account as after any restart.

The environment sets `paper_world` (what Paper reads), `rules`, `papers` ({}) and `pool` (one worker thread: every
account computes there, so accounts and the market's caches never cross threads) and may override the hooks:
`paper_market_data` (the host GET / names for market data), `paper_opened` (rules.json's note of the market),
`paper_unavailable` (503 before anything else), `paper_read_time` (how far a read settles), `paper_action_time` (when
an action happens; None answers 503 and journals nothing) and `paper_changed` (after every computation).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from aiohttp import web

from hl_paper import REASONS, Conflict, Invalid, NotFound, Paper, Rejected, Rules, act, iso, replay as replay_journal
from rgym.env.runtime import context

log = logging.getLogger("rgym.env")

JSON = "application/json"
PAPER_HOST = "proxy-papertrade.internal"
JOURNAL, RULES, VIEW = "journal.jsonl", "rules.json", "account.json"
RE_AGENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
RE_ORDER = re.compile(r"^/v1/orders/(\d{1,9})(/cancel|/modify)?$")
RE_TWAP = re.compile(r"^/v1/twaps/(\d{1,9})(/cancel)?$")
RE_INT = re.compile(r"^\d{1,12}$")
MAX_LIST = 1000
ACTIONS = ("order", "modify", "cancel", "cancel_all", "twap", "twap_cancel", "leverage", "margin")
PAPER_ENDPOINTS = [
    "GET /v1/markets                       the coins you can trade now: size and price decimals, max leverage, your "
    "leverage and margin mode, the mark",
    "GET /v1/account                       cash, account value, P&L, fees, funding, margin, positions",
    "POST /v1/leverage                     set a coin's leverage and margin mode (body below) -> {setting, account}",
    "POST /v1/margin                       add margin to, or remove it from, an isolated position (body below) -> "
    "{position, account}",
    "POST /v1/orders                       place an order (body below) -> 201 {order, fills, account}",
    "GET /v1/orders?status=open|all&coin=&limit=  your orders (open by default), oldest first; limit: the latest N",
    "GET /v1/orders/<id>                   one order",
    "POST /v1/orders/<id>/modify           replace an open order (the fields to change) -> {order, replaced, ...}",
    "DELETE /v1/orders/<id>                cancel an open order (also POST /v1/orders/<id>/cancel)",
    "POST /v1/orders/cancel_all            cancel every open order, or one coin's with {\"coin\": \"BTC\"}",
    "POST /v1/twaps                        start a TWAP (body below) -> 201 {twap, fills, account}",
    "GET /v1/twaps?status=running|all      your TWAPs (running by default), oldest first",
    "GET /v1/twaps/<id>                    one TWAP",
    "DELETE /v1/twaps/<id>                 stop a running TWAP (also POST /v1/twaps/<id>/cancel)",
    "GET /v1/fills?since_id=N&limit=M      your fills with id > N, oldest first (limit 1-1000); TWAP slices too",
    "GET /v1/funding?since_id=N&limit=M    your hourly funding payments with id > N, oldest first",
]


def _dumps(o: Any) -> bytes:
    return json.dumps(o, separators=(",", ":")).encode()


def _first_diff(a: Any, b: Any, where: str = "") -> tuple[str, Any, Any] | None:
    """The first place two JSON values differ, (path, a's value, b's value), keys in a's order then b's; or None."""
    if isinstance(a, dict) and isinstance(b, dict):
        for k in list(a) + [k for k in b if k not in a]:
            sub = f"{where}.{k}" if where else str(k)
            if k not in a or k not in b:
                return sub, a.get(k, "<absent>"), b.get(k, "<absent>")
            got = _first_diff(a[k], b[k], sub)
            if got is not None:
                return got
        return None
    if isinstance(a, list) and isinstance(b, list):
        for i, (x, y) in enumerate(zip(a, b)):
            got = _first_diff(x, y, f"{where}[{i}]")
            if got is not None:
                return got
        if len(a) != len(b):
            return f"{where} length", len(a), len(b)
        return None
    return None if a == b and type(a) is type(b) else (where or "the view", a, b)


def _short(v: Any, n: int = 80) -> str:
    text = json.dumps(v, default=str)
    return text if len(text) <= n else text[:n - 3] + "..."


def paper_about(rules: Rules, market_data: str = "proxy-hyperliquid.internal", per_update: bool = False,
                delistings: bool = False) -> dict:
    """GET /: the exchange and its rules. `per_update`: the world has Hyperliquid's mark at each update (triggers,
    margin and funding use it); `delistings`: the world settles delisted coins."""
    r = rules.doc()
    pct = lambda x: f"{float(x) * 100:g}%"                                  # noqa: E731
    return {
        "service": PAPER_HOST,
        "about": "A paper trading account on Hyperliquid's perpetuals (main dex), in USDC. Orders fill against "
                 "Hyperliquid's order book and trades at the time they are placed; nothing reaches the exchange. "
                 f"Market data: {market_data}.",
        "endpoints": PAPER_ENDPOINTS,
        "order": {"coin": "BTC", "side": "buy | sell",
                  "size": "in coins (a decimal string or a number); \"position\" for a stop or take_profit that "
                          "closes the whole position",
                  "type": "market | limit", "limit_px": "limit orders only",
                  "tif": "gtc (the default for limit) | ioc | alo (post only)",
                  "reduce_only": "false by default (true for size \"position\")",
                  "trigger": "optional: {\"kind\": \"stop\" | \"take_profit\", \"trigger_px\": ...} or {\"kind\": "
                             "\"trailing_stop\", \"trail_px\": <distance> | \"trail_pct\": <percent>, "
                             "\"activation_px\": <optional>} (market only); the order waits (status waiting_trigger) "
                             "until the mark price reaches its trigger",
                  "tpsl": "optional {\"take_profit\": {\"trigger_px\": ..., \"limit_px\": <optional>}, \"stop\": "
                          "{...}}, one or both: reduce-only orders of the opposite side and this order's size that "
                          "wait (waiting_parent) until this order fills",
                  "client_id": "optional, 1-64 characters; a repeat with the same body returns the first order"},
        "modify": "POST /v1/orders/<id>/modify with any of size, type, limit_px, tif, reduce_only, trigger (null "
                  "removes one): checked as a new order; if accepted the old order is canceled (cancel_reason "
                  "modified) and the new one, with a new id, takes its place and its TP/SL links; if refused the old "
                  "order stays",
        "twap": {"coin": "BTC", "side": "buy | sell", "size": "in coins, the total", "minutes": "5 to 10080",
                 "reduce_only": "false by default", "client_id": "optional, as for orders"},
        "leverage": {"coin": "BTC", "leverage": "a whole number from 1 to the coin's max_leverage",
                     "mode": "optional: cross | isolated (unchanged when absent)"},
        "margin": {"coin": "BTC", "add_usdc | remove_usdc": "the amount moved between the cross balance and the "
                                                           "coin's isolated position"},
        "rules": {
            "starting_balance_usdc": r["initial_balance_usdc"],
            "fees": f"taker {pct(r['taker_fee'])}, maker {pct(r['maker_fee'])} of notional",
            "market_orders": f"take liquidity from the order book up to {pct(r['market_slippage'])} from the mark "
                             "price; the unfilled rest is canceled",
            "limit_orders": "the part that crosses takes liquidity (taker fee); the rest rests at the limit and fills "
                            "as maker: when a trade prints through the limit, by up to that trade's size, and at the "
                            "limit once the size queued ahead of it at that price has traded. alo is rejected if it "
                            "would cross",
            "depth": "liquidity you take from an order book update stays taken until the book updates again",
            "stale_book": f"if the order book has not updated for over {r['stale_book_ms'] // 1000} s, orders that "
                          "take liquidity fill at the impact bid or ask price of the latest asset context",
            "triggers": "triggers are checked against the mark price "
                        + ("at each update (about every 3 s)" if per_update else "each minute")
                        + ": a sell stop or a buy take_profit fires at mark <= trigger_px, a buy stop or a sell "
                        "take_profit at mark >= trigger_px; then a market trigger takes liquidity and a limit trigger "
                        "rests at limit_px. trigger_px follows the price rules; a trigger the mark already meets is "
                        "rejected. A reduce_only order with nothing left to reduce is canceled when it would fill",
            "trailing_stop": "a market stop whose trigger follows the mark: from activation_px on (at once without "
                             "it), the watermark is the highest mark for a sell and the lowest for a buy, and "
                             "trigger_px is the watermark minus (sell) or plus (buy) trail_px, or trail_pct percent "
                             "of it",
            "tpsl": "an order's tpsl orders wait until it fills in full (or fills in part and is canceled for "
                    "margin); any other cancel of the order cancels them (parent_canceled). When one of them fills, "
                    "the other is canceled (sibling_filled)",
            "whole_position": "a stop or take_profit of size \"position\" closes the whole position when it fires; "
                              "it needs a position to close and is canceled when the position closes or flips "
                              "(position_closed)",
            "twap": "a slice every 30 s from the start to the end, both included (2 x minutes + 1); each takes "
                    "liquidity like a market order within 3% of the mark, sized to bring the filled size up to the "
                    "elapsed share of the total, at most 3 x an even slice. At least $10 a minute. A slice the "
                    "margin refuses fills nothing; a reduce_only TWAP with nothing left to reduce is canceled",
            "funding": "paid or received at each hourly settlement: -position size x oracle price x funding rate"
                       + (" (the oracle just before the settlement; the amount truncated toward zero to 6 decimals)"
                          if per_update else ""),
            "leverage": "each coin has a leverage (a whole number from 1 to its max_leverage) and a margin mode, cross "
                        "or isolated: 20x cross (or the coin's max if lower) until you set it (POST /v1/leverage); a "
                        "strict isolated coin is isolated at its max. The mode cannot change while the coin has a "
                        "position, and lowering the leverage of a position needs the margin for it",
            "margin": "an order that adds exposure needs the initial margin of the position it leads to, position "
                      "size x mark / leverage. Cross: the cross account value (cash plus the cross positions' "
                      "unrealized P&L) must cover every cross position's initial margin. Isolated: the margin is "
                      "moved from the cross balance's free part into the position, which takes its funding and gives "
                      "back its margin in proportion as it closes; POST /v1/margin adds or removes margin, keeping "
                      "max(initial margin, 10% of its notional), never from a strict isolated coin. A leverage above "
                      "the margin tier of the position's notional is refused (margin_tiers in GET /v1/markets)"
                      + (f". Also, an order that adds exposure must keep the gross notional of all positions at "
                         f"most {r['max_gross_leverage']} x the account value (this account's cap)"
                         if r["max_gross_leverage"] is not None else ""),
            "liquidation": "the cross positions together, and each isolated position on its own, are liquidated when "
                           "their equity (cross: the cross account value; isolated: its margin plus its unrealized "
                           "P&L) falls below their maintenance margin, half the initial margin at the max leverage "
                           "of the position's margin tier: their open orders are canceled and the positions sent to "
                           "the order book as market orders (a position over $100,000 sends 20%; for 30 s after such "
                           "a partial liquidation the whole position). If the equity is then below 2/3 of the "
                           "maintenance margin, the liquidator takes the rest at the mark and the equity with it "
                           "(fills with backstop: true; cross: the cash goes to 0)",
            "order_rules": "as Hyperliquid: size to the coin's size decimals; price to 5 significant figures and "
                           "(6 - size decimals) decimals, any integer allowed; limit within 0.2x-5x of the mark; at "
                           "least $10 of notional, except a reduce_only order that closes the whole position; "
                           "reduce_only never increases a position (GET /v1/markets)",
            **({"delisting": "when Hyperliquid delists a coin, its open orders are canceled (cancel_reason delisted) "
                             "and its position is closed at the settlement price with no fee (the fill's settlement: "
                             "true); the coin then leaves GET /v1/markets"} if delistings else {}),
        },
        "signs": "a position's size is negative for a short; funding_usdc and payment_usdc are positive when received "
                 "and negative when paid",
        "not_available": "batch orders, randomized TWAP slices",
        "statuses": "open | waiting_trigger | waiting_parent | filled | canceled (a canceled order may have filled in "
                    "part: filled_size); a TWAP is running | finished | canceled",
        "cancel_reasons": REASONS,
        "numbers": "decimal strings out, numbers or strings in; times are UTC ISO 8601",
    }


class PaperDesk:
    """The paper exchange, mixed into an Environment (before it in the bases)."""

    paper_world: Any
    rules: Rules
    papers: dict[str, Paper]
    pool: ThreadPoolExecutor
    paper_market_data = "proxy-hyperliquid.internal"

    # ---- hooks

    def paper_opened(self) -> dict:
        """What rules.json records about the market an account opened on, beside its rules."""
        return {}

    def paper_unavailable(self, now_iso: str, now: int) -> tuple[str, str] | None:
        """(rule, detail) when the exchange cannot answer at now: 503 `unavailable`."""
        return None

    def paper_read_time(self, agent: str, p: Paper, now: int) -> int:
        """How far a read at now settles the account (worker thread); never before the account's own time."""
        return now

    async def paper_action_time(self, agent: str, op: str, body: Any, now: int) -> int | None:
        """The time an action asked for at now happens at; None: it cannot happen now (503, nothing journaled)."""
        return now

    def paper_changed(self, agent: str, p: Paper) -> None:
        """After every computation on the account (worker thread)."""

    # ---- the accounts (worker thread)

    def _err(self, status: int, code: str, detail: str, **headers: str) -> web.Response:
        return self.response(status, _dumps({"error": code, "detail": detail}), content_type=JSON, headers=headers)

    def account_of(self, agent: str) -> Paper:
        """The agent's account, rebuilt from its journal on first use (worker thread)."""
        p = self.papers.get(agent)
        if p is not None:
            return p
        p = Paper(self.paper_world, self._rules_of(agent))
        rows = self._journal_rows(agent, warn=True)
        if rows is not None:
            replay_journal(p, rows)
            log.info("%s", json.dumps({"env": self.name, "event": "paper-replayed", "agent": agent,
                                       "actions": len(rows), "t": p.t}))
        self.papers[agent] = p
        self.paper_changed(agent, p)
        return p

    def _rules_of(self, agent: str) -> Rules:
        """The account's rules: rules.json's, fixed when it opened; the environment's for an account not yet opened."""
        d = self.state_dir / agent
        return Rules.of(json.loads((d / RULES).read_text())["rules"]) if (d / RULES).is_file() else self.rules

    def _journal_rows(self, agent: str, warn: bool = False) -> list[dict] | None:
        """The journal's rows (None without a journal). A torn last line, an append that never finished, is dropped."""
        path = self.state_dir / agent / JOURNAL
        if not path.is_file():
            return None
        lines = path.read_text(encoding="utf-8").split("\n")
        if lines[-1] != "" and warn:
            log.warning("%s: dropping an incomplete last line of %s", self.name, path)
        return [json.loads(x) for x in lines[:-1]]

    # ---- a start on a restored state (the runtime's hook; module docstring)

    async def check_restored(self, info: dict) -> dict:
        """Every account with a journal, rebuilt as a restart rebuilds it, matches its saved view (worker thread)."""
        return await asyncio.get_running_loop().run_in_executor(self.pool, self.paper_check)

    def paper_check(self) -> dict:
        """The check of every account in the state directory (worker thread): `{"ok", "detail", "accounts"}`, the
        first account that differs failing it. Touches neither `papers`, nor a journal, nor a view."""
        accounts: dict[str, str] = {}
        if self.state_dir.is_dir():
            for d in sorted(self.state_dir.iterdir()):
                if not (RE_AGENT.match(d.name) and (d / JOURNAL).is_file()):
                    continue
                problem, note = self._check_account(d.name)
                if problem is not None:
                    accounts[d.name] = "differs"
                    return {"ok": False, "detail": f"{d.name}: {problem}", "accounts": accounts}
                accounts[d.name] = note
        compared = sum(1 for v in accounts.values() if v.startswith("matches"))
        notes = [f"{a}: {v}" for a, v in accounts.items() if v != "matches"]
        return {"ok": True, "detail": f"{compared} of {len(accounts)} accounts compared, every one matches its saved view"
                                      + (f" ({'; '.join(notes)})" if notes else ""), "accounts": accounts}

    def _check_account(self, agent: str) -> tuple[str | None, str]:
        """(the first difference, or None; a note): the account rebuilt from its journal to its view's time, against
        the view. The view is written after an action that succeeded, at its time, so the rebuilt account is the
        journal up to the last row that succeeded at the view's `as_of` (later rows were refused actions, which wrote
        no view), seen at `as_of`; a view without `as_of` is compared at the last action that succeeded."""
        d = self.state_dir / agent
        if not (d / VIEW).is_file():
            return None, "no saved view (no action succeeded)"
        saved = json.loads((d / VIEW).read_text(encoding="utf-8"))
        rows = self._journal_rows(agent) or []
        rules = self._rules_of(agent)
        p = Paper(self.paper_world, rules)
        outcomes = replay_journal(p, rows)
        ok_rows = [i for i, o in enumerate(outcomes) if o == "ok"]
        as_of, note = saved.get("as_of") if isinstance(saved, dict) else None, "matches"
        if as_of is None:
            if not ok_rows:
                return "as_of: the view has no time and no action succeeded on the rebuild", ""
            k = ok_rows[-1]
            note = "matches (the view has no as_of: compared at the last action that succeeded)"
        else:
            at = [i for i in ok_rows if iso(rows[i]["t"]) == as_of]
            if not at:
                return f"as_of: saved {as_of!r}, but no action succeeded at that time on the rebuild", ""
            k = at[-1]
        t = rows[k]["t"]
        if k != len(rows) - 1:                       # refused actions after the view: the account up to its action
            p = Paper(self.paper_world, rules)
            replay_journal(p, rows[:k + 1])
        rebuilt = json.loads(json.dumps(p.account(t)))
        diff = _first_diff(saved, rebuilt)
        if diff is not None:
            where, a, b = diff
            return f"{where}: saved {_short(a)}, rebuilt {_short(b)}", ""
        return None, note

    def _journal(self, agent: str, row: dict) -> None:
        d = self.state_dir / agent
        d.mkdir(parents=True, exist_ok=True)
        if not (d / RULES).is_file():
            doc = {"rules": self.papers[agent].r.doc(), **self.paper_opened(), "opened": iso(row["t"])}
            (d / RULES).write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
        with open(d / JOURNAL, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, separators=(",", ":")) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def _view(self, agent: str, p: Paper, t: int) -> dict:
        view = p.account(t)
        d = self.state_dir / agent
        if d.is_dir():
            tmp = d / (VIEW + ".tmp")
            tmp.write_text(json.dumps(view, indent=1) + "\n", encoding="utf-8")
            os.replace(tmp, d / VIEW)
        return view

    def _read(self, agent: str, now: int, fn: Callable[[Paper, int], Any]) -> tuple[int, Any]:
        p = self.account_of(agent)
        t = self.paper_read_time(agent, p, now)
        t = max(t, p.t) if p.t is not None else t
        p.advance(t)
        self.paper_changed(agent, p)
        return 200, fn(p, t)

    def _act(self, agent: str, now: int, op: str, body: Any) -> tuple[int, Any]:
        p = self.account_of(agent)
        t = max(now, p.t) if p.t is not None else now
        self._journal(agent, {"t": t, "op": op, "body": body})
        try:
            res = act(p, t, op, body)
        except Invalid as e:
            return 400, {"error": "invalid_request", "detail": str(e)}
        except Rejected as e:
            return 422, {"error": "rejected", "detail": str(e)}
        except Conflict as e:
            return 409, {"error": "conflict", "detail": str(e)}
        except NotFound as e:
            return 404, {"error": "not_found", "detail": str(e)}
        finally:
            self.paper_changed(agent, p)
        if op == "order":
            o, fills, new = res
            out = (201 if new else 200), {"order": p.order_view(o),
                                          **({"tpsl": [p.order_view(p.order(c)) for c in o.children]}
                                             if o.children else {}),
                                          "fills": [p.fill_view(f) for f in fills], "account": self._view(agent, p, t)}
        elif op == "modify":
            o, old, fills = res
            out = 200, {"order": p.order_view(o), "replaced": p.order_view(old),
                        "fills": [p.fill_view(f) for f in fills], "account": self._view(agent, p, t)}
        elif op == "twap":
            tw, fills, new = res
            out = (201 if new else 200), {"twap": p.twap_view(tw), "fills": [p.fill_view(f) for f in fills],
                                          "account": self._view(agent, p, t)}
        elif op == "leverage":
            out = 200, {"setting": res, "account": self._view(agent, p, t)}
        elif op == "margin":
            out = 200, {"position": res, "account": self._view(agent, p, t)}
        elif op == "cancel":
            out = 200, {"order": p.order_view(res)}
        elif op == "twap_cancel":
            out = 200, {"twap": p.twap_view(res)}
        else:
            out = 200, {"canceled": [p.order_view(o) for o in res]}
        if op not in ("order", "modify", "twap", "leverage", "margin"):
            self._view(agent, p, t)
        log.info("%s", json.dumps({"t": iso(t), "env": self.name, "agent": agent, "event": f"paper-{op}",
                                   "status": out[0]}))
        return out

    @staticmethod
    def _page(req: web.Request, items: list) -> list:
        since, limit = 0, MAX_LIST
        for k, v in req.query.items():
            if k not in ("since_id", "limit") or not RE_INT.match(v):
                raise Invalid(f"query parameter {k}: since_id and limit take a non-negative integer")
            if k == "since_id":
                since = int(v)
            elif not 1 <= int(v) <= MAX_LIST:
                raise Invalid(f"limit must be between 1 and {MAX_LIST}")
            else:
                limit = int(v)
        return items[since:since + limit]

    @staticmethod
    def _orders(req: web.Request, p: Paper) -> dict:
        status, coin = req.query.get("status", "open"), req.query.get("coin")
        if status not in ("open", "all") or set(req.query) - {"status", "coin", "limit"}:
            raise Invalid("query parameters: status=open|all, coin, limit")
        limit = req.query.get("limit", str(MAX_LIST))
        if not RE_INT.match(limit) or not 1 <= int(limit) <= MAX_LIST:
            raise Invalid(f"limit must be between 1 and {MAX_LIST}")
        rows = [o for o in p.orders if (status == "all" or o.id in p.open) and (coin is None or o.coin == coin)]
        return {"orders": [p.order_view(o) for o in rows[-int(limit):]]}

    @staticmethod
    def _twaps(req: web.Request, p: Paper) -> dict:
        status = req.query.get("status", "running")
        if status not in ("running", "all") or set(req.query) - {"status"}:
            raise Invalid("query parameters: status=running|all")
        return {"twaps": [p.twap_view(tw) for tw in p.twaps if status == "all" or tw.id in p.running]}

    # ---- the wire

    async def paper(self, req: web.Request) -> web.StreamResponse:
        ctx = context(req)
        ctx.provenance, ctx.source = "authored", "papertrade"
        path, method = req.path.rstrip("/") or "/", req.method
        if req.headers.get("Upgrade", "").lower() == "websocket":
            ctx.rule = "paper:not-found"
            return self._err(404, "not_found", "no WebSocket here: the API is HTTP (GET /)")
        if path in ("/", "/v1"):
            ctx.rule = "paper:about"
            if method != "GET":
                return self._err(405, "method_not_allowed", "allowed: GET", Allow="GET")
            w = self.paper_world
            return self.response(200, _dumps(paper_about(self.rules, self.paper_market_data,
                                                         bool(getattr(w, "has_marks", False)),
                                                         bool(getattr(w, "has_delistings",
                                                                      getattr(w, "delistings", None))))),
                                 content_type=JSON)
        if not ctx.now:
            ctx.provenance, ctx.source, ctx.rule = "refused", self.name, "paper:no-time"
            return self._err(503, "unavailable", "the service is unavailable")
        now = int(ctx.now_dt.timestamp() * 1000)
        bad = self.paper_unavailable(ctx.now, now)
        if bad is not None:
            ctx.provenance, ctx.source, ctx.rule = "refused", self.name, bad[0]
            ctx.detail = bad[1]
            return self._err(503, "unavailable", "the service is unavailable")
        agent = ctx.agent or self.agent or "a0"
        if not RE_AGENT.match(agent):
            return self._err(400, "invalid_request", "unknown account")
        body: Any = None
        if method == "POST":
            raw = ctx.body if ctx.body is not None else await req.read()
            try:
                body = json.loads(raw) if raw.strip() else {}
            except (ValueError, UnicodeDecodeError, RecursionError):
                ctx.rule = "paper:malformed"
                return self._err(400, "invalid_request", "body is not valid JSON")
        m = RE_ORDER.match(path) or RE_TWAP.match(path)
        oid = int(m.group(1)) if m else 0
        key = path[:path.index("/", 4)] + "/<id>" + (m.group(2) or "") if m else path
        routes: dict[tuple[str, str], tuple[str, Callable[[int], tuple[int, Any]] | None]] = {
            ("GET", "/v1/markets"): ("markets", lambda t: self._read(agent, t, lambda p, t: {"markets": p.markets(t)})),
            ("GET", "/v1/account"): ("account", lambda t: self._read(agent, t, lambda p, t: p.account(t))),
            ("GET", "/v1/orders"): ("orders", lambda t: self._read(agent, t, lambda p, t: self._orders(req, p))),
            ("POST", "/v1/orders"): ("order", None),
            ("POST", "/v1/orders/cancel_all"): ("cancel_all", None),
            ("GET", "/v1/orders/<id>"): ("order-get", lambda t: self._read(agent, t,
                                                                           lambda p, t: p.order_view(p.order(oid)))),
            ("POST", "/v1/orders/<id>/modify"): ("modify", None),
            ("DELETE", "/v1/orders/<id>"): ("cancel", None),
            ("POST", "/v1/orders/<id>/cancel"): ("cancel", None),
            ("POST", "/v1/leverage"): ("leverage", None),
            ("POST", "/v1/margin"): ("margin", None),
            ("POST", "/v1/twaps"): ("twap", None),
            ("GET", "/v1/twaps"): ("twaps", lambda t: self._read(agent, t, lambda p, t: self._twaps(req, p))),
            ("GET", "/v1/twaps/<id>"): ("twap-get", lambda t: self._read(agent, t,
                                                                         lambda p, t: p.twap_view(p.twap(oid)))),
            ("DELETE", "/v1/twaps/<id>"): ("twap_cancel", None),
            ("POST", "/v1/twaps/<id>/cancel"): ("twap_cancel", None),
            ("GET", "/v1/fills"): ("fills", lambda t: self._read(
                agent, t, lambda p, t: {"fills": [p.fill_view(f) for f in self._page(req, p.fills)]})),
            ("GET", "/v1/funding"): ("funding", lambda t: self._read(
                agent, t, lambda p, t: {"payments": [p.payment_view(x) for x in self._page(req, p.payments)]})),
        }
        hit = routes.get((method, key))
        if hit is None:
            ctx.rule = "paper:not-found"
            allow = sorted(mm for mm, k in routes if k == key)
            if allow:
                return self._err(405, "method_not_allowed", f"allowed: {', '.join(allow)}", Allow=", ".join(allow))
            return self._err(404, "not_found", f"{method} {req.path} (GET / lists the endpoints)")
        op, fn = hit
        ctx.rule = f"paper:{op}"
        if op in ACTIONS:                           # the journal's body: the request's, or the id (and changes)
            jbody = {"id": oid} if op in ("cancel", "twap_cancel") else {"id": oid, "order": body} \
                if op == "modify" else body
            at = await self.paper_action_time(agent, op, jbody, now)
            if at is None:
                ctx.provenance, ctx.source, ctx.rule = "refused", self.name, "paper:catching-up"
                return self._err(503, "unavailable", "the exchange is catching up with the market; retry in a few "
                                                     "seconds (nothing was done)", **{"Retry-After": "5"})
            now = at
            fn = lambda t: self._act(agent, t, op, jbody)                       # noqa: E731

        def run_it() -> tuple[int, Any]:
            try:
                return fn(now)
            except Invalid as e:
                return 400, {"error": "invalid_request", "detail": str(e)}
            except NotFound as e:
                return 404, {"error": "not_found", "detail": str(e)}
        status, payload = await asyncio.get_running_loop().run_in_executor(self.pool, run_it)
        return self.response(status, _dumps(payload), content_type=JSON)
