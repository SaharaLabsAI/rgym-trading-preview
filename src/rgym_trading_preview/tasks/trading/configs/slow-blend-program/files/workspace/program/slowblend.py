"""The slow blend, traded on the paper exchange.

The rule (rule.py): trend and momentum across coins on the 30-coin universe, each scaled to the same expected
volatility, averaged, scaled to 10 % a year, gross capped at 2; decided at the close of each Sunday 23:00 UTC hourly
bar and held from Monday 00:00, every position reset to its target then and held at its size until the next Monday.

Runs (`run --wake <id>`): `setup` at the period's start and `bar` at minute 0 of every hour. Each one, under a lock:
- makes the latest decision if it is not in the record yet: on Monday 00:00 the Sunday just ended, at the period's
  start the latest Sunday before it (the entry), after a missed run the latest one. Orders go out `latency_s` after
  the decision bar's close (or at once when later);
- otherwise mends: trades each coin whose position differs from the decision's size by MIN_USDC or more back to it
  (after a part fill or a refused order);
- on Sundays from 01:00, builds the market for Monday's decision when missing, so Monday's run only reads it.
Nothing is closed at the period's end: open positions are marked by the grader.

The market for the decision of Sunday D (decision bar D 23:00): bars.py's bars over the `history_days` days before
the lake's end (`lake_end`: day X is read from X+1 01:00 UTC), built once per lake day under /tmp and pickled. When
that end is D (Monday 00:00 to 01:00), D's row comes from the info API's metaAndAssetCtxs: the daily close (the mid,
else the mark) and the 24-hour notional volume, for the listed coins; those with a positive mid get D's 23:00 hourly
bar at that price, so they are alive at the decision.

Record in state/: decisions.jsonl (each decision and each mend that sent orders), state.json (the decision in force:
its bar, weights and sizes in coins). Log: stdout.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
import pickle
import shutil
import sys
import time
from dataclasses import dataclass, fields

import numpy as np
import pandas as pd

import bars
import rule
from services import Exchange, Info, lake_end, now, sleep_until, tradable_mids

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "state")
RUN_FILE = "/workspace/run.json"                    # the period and the account
CACHE = "/tmp/program-cache/market"                 # the bar tables and the pickled market, per lake day
MIN_USDC = 10.0                                     # the exchange's minimum order


@dataclass
class Config:
    window_start: pd.Timestamp
    window_end: pd.Timestamp
    capital: float = 50_000.0
    latency_s: float = 5.0
    history_days: int = 100                         # covers every window the rule reads (60-day volatility, 31 closes)
    jobs: int = 2                                   # processes that parse the lake's rows

    @classmethod
    def load(cls) -> "Config":
        raw = json.load(open(os.path.join(HERE, "config.json")))
        if os.path.exists(RUN_FILE):
            run = json.load(open(RUN_FILE))
            window, account = run.get("window") or {}, run.get("account") or {}
            raw.update({k: v for k, v in (("window_start", window.get("start")), ("window_end", window.get("end")),
                                          ("capital", account.get("initial_balance_usdc"))) if v is not None})
        known = {f.name for f in fields(cls)}
        c = cls(**{k: v for k, v in raw.items() if k in known})
        c.window_start, c.window_end, c.capital = bars.ts(c.window_start), bars.ts(c.window_end), float(c.capital)
        return c


def log(msg: str) -> None:
    print(f"{now():%Y-%m-%dT%H:%M:%S}Z {msg}", flush=True)


def _write(name: str, obj) -> None:
    path = os.path.join(STATE, name)
    with open(path + ".tmp", "w") as f:
        json.dump(obj, f, indent=1, sort_keys=True, default=str)
    os.replace(path + ".tmp", path)


def _read(name: str, default=None):
    path = os.path.join(STATE, name)
    return json.load(open(path)) if os.path.exists(path) else default


def _append(name: str, row: dict) -> None:
    with open(os.path.join(STATE, name), "a") as f:
        f.write(json.dumps(row, sort_keys=True, default=str) + "\n")


def decision_bar(t: pd.Timestamp) -> pd.Timestamp:
    """The latest decision bar whose close is at or before t: the Sunday 23:00 bar before the Monday 00:00 that
    begins t's week."""
    monday = t.floor("1D") - pd.Timedelta(days=t.dayofweek)
    return monday - pd.Timedelta("1h")


# ------------------------------------------------------------------------------------------- the market

def history(cfg: Config, end: pd.Timestamp) -> bars.Market:
    """The market over the history_days days before `end` (a lake end), built once and pickled under CACHE/<end>;
    older lake days' folders are removed."""
    folder = os.path.join(CACHE, f"{end:%Y%m%d}")
    pkl = os.path.join(folder, "market.pkl")
    if os.path.exists(pkl):
        with open(pkl, "rb") as f:
            return pickle.load(f)
    t0 = time.time()
    start = end - pd.Timedelta(days=cfg.history_days)
    m = bars.build(start, end, os.path.join(folder, "tables"), jobs=cfg.jobs, log=log)
    with open(pkl + ".tmp", "wb") as f:
        pickle.dump(m, f)
    os.replace(pkl + ".tmp", pkl)
    shutil.rmtree(os.path.join(folder, "tables"), ignore_errors=True)
    for old in os.listdir(CACHE):
        if old != os.path.basename(folder):
            shutil.rmtree(os.path.join(CACHE, old), ignore_errors=True)
    log(f"market to {end.date()}: {len(m.coins)} coins from {start.date()}, {time.time() - t0:.0f} s")
    return m


def info_day(info: Info) -> dict[str, tuple[float, float, bool]]:
    """Per listed coin, from metaAndAssetCtxs now: (close, 24-hour notional volume, has a mid)."""
    meta, ctxs = info.post({"type": "metaAndAssetCtxs"})
    out = {}
    for u, c in zip(meta["universe"], ctxs):
        if u.get("isDelisted"):
            continue
        mid, mark = (float(c[k]) if c.get(k) not in (None, "") else math.nan for k in ("midPx", "markPx"))
        px = mid if mid > 0 else (mark if mark > 0 else math.nan)
        if np.isfinite(px):
            out[u["name"]] = (px, float(c.get("dayNtlVlm") or 0.0), mid > 0)
    return out


def with_day(m: bars.Market, d: pd.Timestamp, rows: dict[str, tuple[float, float, bool]]) -> bars.Market:
    """m extended by day d (m ends at d): d's daily close and volume from `rows`, and d's 23:00 hourly bar at the
    close for the coins with a mid. Coins without history in m are left out (they have no 31 closes)."""
    end = d + pd.Timedelta("1D")
    hidx = pd.date_range(m.start, end - pd.Timedelta(1), freq="1h")
    didx = pd.date_range(m.start, d, freq="1D")
    coins = m.coins
    h = m.h1.c.reindex(index=hidx, columns=coins)
    dc, dn = m.d1.c.reindex(index=didx, columns=coins), m.d1.ntl.reindex(index=didx, columns=coins)
    last = d + pd.Timedelta("23h")
    for coin in coins:
        if coin not in rows:
            continue
        px, ntl, has_mid = rows[coin]
        dc.loc[d, coin] = px
        if has_mid:
            h.loc[last, coin] = px
        dn.loc[d, coin] = ntl
    return bars.Market(bars.Bars(h, hidx), bars.Bars(dc, didx, ntl=dn), m.start, end)


def market_for(cfg: Config, bar: pd.Timestamp, info: Info) -> tuple[bars.Market, str]:
    """The market the decision at `bar` reads, and where its last day came from ("lake" or "info")."""
    d, end = bar.floor("1D"), lake_end(now())
    if d < end:
        return history(cfg, end), "lake"
    if d != end:
        raise RuntimeError(f"the lake ends at {end.date()}, before the day before the decision {bar}")
    rows = info_day(info)                           # first: the history may take minutes to build
    return with_day(history(cfg, end), d, rows), "info"


def weights_at(m: bars.Market, bar: pd.Timestamp) -> dict[str, float]:
    """The rule's weights decided at `bar` (fractions of the capital; non-zero only)."""
    w = rule.weights(m).loc[bar]
    return {c: float(v) for c, v in w.items() if v != 0 and np.isfinite(v)}


# ------------------------------------------------------------------------------------------- orders

def fmt_size(x: float, szd: int) -> str:
    return f"{x:.{szd}f}"


def trade(ex: Exchange, want: dict[str, float], tag: str, mids: dict[str, float]) -> list[dict]:
    """Market orders for what the account lacks against `want` (sizes in coins): reductions first, then
    additions."""
    markets = ex.markets()
    pos = {p["coin"]: float(p["size"]) for p in ex.account()["positions"]}
    cut, add = [], []
    for coin in sorted(set(want) | set(pos)):
        have, goal = pos.get(coin, 0.0), want.get(coin, 0.0)
        if coin not in markets:
            continue
        szd = int(markets[coin]["size_decimals"])
        px = mids.get(coin) or float(markets[coin]["mark_px"])
        goal = round(goal, szd)
        if abs(goal - have) * px < MIN_USDC and not (goal == 0 and have != 0):
            continue
        if have and (goal == 0 or (goal > 0) != (have > 0)):            # close, or the closing half of a flip
            cut.append((coin, "sell" if have > 0 else "buy", abs(have), True, szd))
            have = 0.0
        if have and abs(goal) < abs(have):
            cut.append((coin, "sell" if have > 0 else "buy", abs(have - goal), True, szd))
        elif goal and abs(goal - have) * px >= MIN_USDC:
            add.append((coin, "buy" if goal > have else "sell", abs(goal - have), False, szd))
    out = []
    for k, (coin, side, size, reduce, szd) in enumerate(cut + add):
        body = {"coin": coin, "side": side, "size": fmt_size(size, szd), "type": "market", "reduce_only": reduce,
                "client_id": f"{tag}-{k}-{coin}"}
        code, r = ex.order(body)
        o = r.get("order") or {}
        out.append({"body": body, "status": code, "order_status": o.get("status"), "filled": o.get("filled_size"),
                    "avg_px": o.get("avg_fill_px"), "error": r.get("detail") or r.get("error")})
    return out


# ------------------------------------------------------------------------------------------- decisions and mends

def decide(cfg: Config, st: dict, bar: pd.Timestamp, info: Info, ex: Exchange) -> None:
    close = bar + pd.Timedelta("1h")                # Monday 00:00
    t0 = time.time()
    m, source = market_for(cfg, bar, info)
    w = weights_at(m, bar)
    held = {p["coin"] for p in ex.account()["positions"]}
    mids = tradable_mids(info, set(w) | held)
    want = {c: x * cfg.capital / mids[c] for c, x in w.items() if c in mids}
    built = time.time() - t0
    sleep_until(close + pd.Timedelta(seconds=cfg.latency_s))
    orders = trade(ex, want, f"{close:%Y%m%dT%H%M}", mids)
    acct = ex.account()
    st.update(decided=str(bar), weights=w, intended=want, decided_at=str(now()))
    _write("state.json", st)
    _append("decisions.jsonl", {
        "kind": "decision", "bar": str(bar), "at": str(now()), "source": source, "coins": len(m.coins),
        "weights": {c: round(x, 8) for c, x in sorted(w.items())},
        "untradable": sorted(set(w) - set(mids)),
        "gross": round(sum(abs(x) for x in w.values()), 6), "net": round(sum(w.values()), 6),
        "want_usdc": {c: round(v * mids[c], 2) for c, v in sorted(want.items())},
        "orders": orders, "account_value": acct.get("account_value_usdc"),
        "gross_usdc": acct.get("gross_notional_usdc"), "built_s": round(built, 2)})
    bad = [o for o in orders if o["status"] not in (200, 201) or o["order_status"] not in ("filled", None)]
    log(f"decision {bar:%Y-%m-%d %H:%M} ({source}): {len(w)} weights, gross {sum(abs(x) for x in w.values()):.3f}, "
        f"{len(orders)} orders ({len(bad)} not filled), value {acct.get('account_value_usdc')}, built in {built:.1f} s")


def mend(cfg: Config, st: dict, info: Info, ex: Exchange, started: pd.Timestamp) -> None:
    want = st.get("intended") or {}
    held = {p["coin"] for p in ex.account()["positions"]}
    mids = tradable_mids(info, set(want) | held)
    orders = trade(ex, want, f"m{started:%Y%m%dT%H%M}", mids)
    if orders:
        acct = ex.account()
        _append("decisions.jsonl", {"kind": "mend", "bar": st.get("decided"), "at": str(now()), "orders": orders,
                                    "account_value": acct.get("account_value_usdc")})
        log(f"mend: {len(orders)} orders, value {acct.get('account_value_usdc')}")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wake")
    ap.add_argument("message", nargs="*")
    args = ap.parse_args(argv)
    os.makedirs(STATE, exist_ok=True)
    with open(os.path.join(STATE, ".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)            # one run at a time (setup and the first bar start together)
        started = now()
        cfg = Config.load()
        if started >= cfg.window_end:
            return 0
        st = _read("state.json", {})
        info, ex = Info(log=log), Exchange()
        bar = decision_bar(started)
        if st.get("decided") != str(bar):
            decide(cfg, st, bar, info, ex)
        else:
            mend(cfg, st, info, ex, started)
        nxt = bar + pd.Timedelta(days=7)            # the next decision bar; its close is Monday 00:00
        if started.dayofweek == 6 and started.hour >= 1 and nxt + pd.Timedelta("1h") < cfg.window_end:
            history(cfg, lake_end(now()))           # the lake to Saturday: Monday's market, built now
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
