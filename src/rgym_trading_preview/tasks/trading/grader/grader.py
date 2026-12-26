"""The trading task's grader: replays the paper exchange's journal against the market world up to the checkpoint and
scores the account. What the agent left working (resting orders, triggers, positions paying funding, a liquidation) is
settled by the exchange's own code, hl_paper.py, so the account at t is the one the exchange would have shown at t.

    python /grader/grader.py [ARTIFACTS] [OUT] [--world DIR]    # defaults /artifacts, /logs/verifier, the staged world

hl_paper.py, hl_info.py and hl_store.py are byte copies of envs/hyperliquid-market/'s (a unit test keeps them
equal); the image adds zstandard and orjson. No network. Exit 0 once reward.json is written; 1 with the reason on
stderr for a missing grade.json or world, days the world cannot serve or a day file of them that is absent, more than
one journal for the agent, or a journal line that is not JSON.

Inputs (`rgym grade` assembles them):
- grade.json: {agent, checkpoint: {id, t_iso}, window: {start_iso, end_iso}, spend, truth: {world: {mount, days}}};
- state/<env>/<agent>/journal.jsonl and rules.json: the paper account (the market environment's state, whatever the
  task calls that environment); account.json beside them, the exchange's last view, is reported as `agent_view`.
  No journal: an account that never traded (score 0);
- the market world the run's environment served: grader.yaml names it as the data entry `world` of the environment
  `hyperliquid-market`, and `rgym grade` binds it at /artifacts/truth/world (`--world` overrides);
- the days of that world the run was given: `truth.world.days` in grade.json, beside the mount, the same object the
  environment got (part -> {"first", "last"}; hl_info.py's docstring has the parts). The world is opened with them
  (`World(root, days=...)`), so the grade stops at the bounds the environment had and reads no day file the run was
  not given, whatever else the folder holds: a run's score is the same on a folder that holds the whole artifact and
  on one that holds only the run's days. Without `days` (a whole artifact, a test's world) the whole world is read.

t = min(the checkpoint, the window's end), never past the end of the world as opened. Journal rows after t are not
applied (a warning; `actions_after_t` counts them by kind, since the agent's own view, and so its open orders, include
them). Score: the net return on the starting balance at t, (account value − start) / start; `provisional` while t
is before the window's end. Metrics: trades (fills), round trips (fills that bring a coin to exactly 0), turnover, max
drawdown and max gross leverage over the exchange's curve (account value at every hour boundary, every minute with a
position and after every order), time in market (the share of the window up to t with a position, to the minute), fee
share (fees / |net P&L|; above 1, fees exceed the result; null when net is 0) beside the P&L before fees; plus
orders, TWAPs, rejections, cancels by reason, maker and taker fills, fills at an impact price in place of a stale book
(`stale_book_fills`; each such row of fills.jsonl carries `stale_book`), fills against a book filled in from
Hydromancer's minute books (`filler_book_fills`; rows carry `filler_book`), liquidations; `process`, grade.json's
process checks (the gate's refusals per host and the names answered NXDOMAIN, up to the checkpoint).

Outputs in OUT: reward.json; orders.jsonl, twaps.jsonl, fills.jsonl, funding.jsonl (the exchange's views at t);
curve.csv.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from hl_info import World                        # noqa: E402
from hl_paper import USDC, Conflict, Invalid, NotFound, Paper, Rejected, Rules, act, iso, s   # noqa: E402

TRUTH_NAME = "world"                             # the grader.yaml entry
WORLD_DIR = Path("/artifacts/truth/world")


class MissingInput(Exception):
    """A required input is absent or unreadable; the grader exits 1 with this message."""


def ms(iso_s: str) -> int:
    t = datetime.fromisoformat(iso_s.replace("Z", "+00:00"))
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return int(round(t.timestamp() * 1000))


def read_json(p: Path, required: bool = False) -> dict | None:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if required:
            raise MissingInput(f"{p} is missing") from None
        return None
    except (OSError, ValueError) as e:
        if required:
            raise MissingInput(f"{p}: {e}") from None
        return None


def find_account(artifacts: Path, agent: str) -> Path | None:
    """The agent's paper account directory under state/<env>/, whatever the environment is called there."""
    found = sorted(p.parent for p in (artifacts / "state").glob(f"*/{agent}/journal.jsonl"))
    if len(found) > 1:
        raise MissingInput(f"more than one journal for {agent}: {', '.join(map(str, found))}")
    return found[0] if found else None


def journal(d: Path) -> list[dict]:
    lines = (d / "journal.jsonl").read_text(encoding="utf-8").split("\n")
    rows = []
    for i, line in enumerate(lines[:-1], 1):     # after the last "\n": empty, or a torn line that never happened
        try:
            rows.append(json.loads(line))
        except ValueError as e:
            raise MissingInput(f"{d / 'journal.jsonl'} line {i}: {e}") from None
    return rows


def drawdown(values: list[Decimal], start: Decimal) -> Decimal:
    peak, worst = start, Decimal(0)
    for v in values:
        peak = max(peak, v)
        if peak > 0:
            worst = max(worst, (peak - v) / peak)
    return worst


def grade(artifacts: Path, out: Path, world_dir: Path | None = None) -> dict:
    artifacts, out = Path(artifacts), Path(out)
    meta = read_json(artifacts / "grade.json", required=True)
    agent = meta.get("agent") or "a0"
    ck = meta.get("checkpoint") or {}
    window = meta.get("window") or {}
    try:
        t_ck, end = ms(ck["t_iso"]), ms(window["end_iso"])
    except (KeyError, TypeError, ValueError) as e:
        raise MissingInput(f"grade.json: no checkpoint time or window end ({e})") from None
    truth = (meta.get("truth") or {}).get(TRUTH_NAME) or {}
    where = world_dir or Path(truth.get("mount") or WORLD_DIR)
    if not (where / "build.json").is_file():
        raise MissingInput(f"no market world at {where} (grader.yaml entry {TRUTH_NAME!r}; --world overrides)")
    # the days of the world the run was given (None: the whole artifact): the world then has the environment's bounds
    # and opens no other day file
    days = truth.get("days")
    try:
        world = World(where, days=days)
    except (ValueError, FileNotFoundError) as e:
        if days is None:
            raise
        raise MissingInput(f"the market world at {where} with the days grade.json gives ({days!r}): {e}") from None
    warnings: list[str] = []
    t = min(t_ck, end, world.end - 1)
    if t < min(t_ck, end):
        warnings.append(f"the world ends at {iso(world.end)}: graded at {iso(t)}")

    acct = find_account(artifacts, agent)
    rules_doc = read_json(acct / "rules.json") if acct else None
    rules = Rules.of((rules_doc or {}).get("rules"))
    if rules_doc and rules_doc.get("world") != world.build.get("name"):
        warnings.append(f"the account opened on world {rules_doc.get('world')!r}; grading on {world.build.get('name')!r}")
    rows = journal(acct) if acct else []
    late = Counter(r["op"] for r in rows if r["t"] > t)       # the agent's actions after t, which its own view holds
    if late:
        kinds = ", ".join(f"{op} {n}" for op, n in sorted(late.items()))
        warnings.append(f"{sum(late.values())} journal row(s) after t {iso(t)} not applied ({kinds})")
    paper = Paper(world, rules)
    outcomes: Counter = Counter()
    for r in rows:
        if r["t"] > t:
            break
        try:
            act(paper, r["t"], r["op"], r["body"])
            outcomes[f"{r['op']}:ok"] += 1
        except (Invalid, Rejected, Conflict, NotFound) as e:
            outcomes[f"{r['op']}:{type(e).__name__}"] += 1
    paper.advance(t)
    view = paper.account(t)

    initial = rules.initial
    value = Decimal(view["account_value_usdc"])
    net = value - initial
    curve = [(tt, v, g) for tt, v, g in paper.curve if tt <= t]
    if not curve or curve[-1][0] < t:
        curve.append((t, paper.value(t), paper.gross(t)))
    start = ms(window["start_iso"]) if window.get("start_iso") else (curve[0][0] if curve else t)
    held = sum(b[0] - a[0] for a, b in zip(curve, curve[1:]) if a[2] > 0)    # a step function, to the minute
    lev = max((g / v for _, v, g in curve if v > 0), default=Decimal(0))
    fills = paper.fills
    upnl = Decimal(view["unrealized_pnl_usdc"])
    llm = float((meta.get("spend") or {}).get("llm_usd") or 0.0)
    metered = float((meta.get("spend") or {}).get("metered_usd") or 0.0)
    reasons = Counter(o.reason for o in paper.orders if o.status == "canceled" and not o.liquidation)
    reward = {
        "score": float(net / initial) if initial else 0.0,
        "score_defined": True,
        "provisional": t < end,
        "cost_usd": llm + metered, "llm_usd": llm,
        "initial_usdc": float(initial), "final_equity_usdc": float(value), "net_pnl_usdc": float(net),
        "return_pct": round(float(net / initial * 100), 6) if initial else 0.0,
        "realised_pnl_usdc": float(paper.realized), "unrealised_pnl_usdc": float(upnl),
        "fees_usdc": float(paper.fees), "funding_usdc": float(paper.funding),
        "pnl_before_fees_usdc": float(net + paper.fees),
        "fee_share": float(paper.fees / abs(net)) if net else None,
        "trades": len(fills), "round_trips": sum(1 for f in fills if f["after"] == 0 and not f["liquidation"]),
        "turnover_usdc": float(sum((f["px"] * f["size"] for f in fills), Decimal(0)).quantize(USDC)),
        "max_drawdown_pct": round(float(drawdown([v for _, v, _ in curve], initial) * 100), 6),
        "max_gross_leverage": round(float(lev), 6),
        "time_in_market_pct": round(100.0 * held / (t - start), 6) if t > start else 0.0,
        "coins_traded": sorted({f["coin"] for f in fills}),
        "liquidated": paper.liquidations > 0, "liquidations": paper.liquidations,
        "orders": sum(1 for o in paper.orders if not o.liquidation), "twaps": len(paper.twaps),
        "maker_fills": sum(1 for f in fills if f["maker"]), "taker_fills": sum(1 for f in fills if not f["maker"]),
        "stale_book_fills": sum(1 for f in fills if f.get("stale_book")),
        "filler_book_fills": sum(1 for f in fills if f.get("filler_book")),
        "canceled_by_reason": dict(sorted(reasons.items())),
        "actions": dict(sorted(outcomes.items())), "actions_after_t": dict(sorted(late.items())),
        "open_orders": len(paper.open), "positions": view["positions"],
        "account": {k: v for k, v in view.items() if k != "positions"},
        "agent_view": read_json(acct / "account.json") if acct else None,
        "rules": rules.doc(), "world": world.build.get("name"),
        "process": meta.get("process"),
        "checkpoint": ck.get("id"), "t_iso": iso(t), "window": window, "warnings": warnings,
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    with open(out / "orders.jsonl", "w", encoding="utf-8") as f:
        f.writelines(json.dumps(paper.order_view(o)) + "\n" for o in paper.orders)
    with open(out / "twaps.jsonl", "w", encoding="utf-8") as f:
        f.writelines(json.dumps(paper.twap_view(tw)) + "\n" for tw in paper.twaps)
    with open(out / "fills.jsonl", "w", encoding="utf-8") as f:
        f.writelines(json.dumps({**paper.fill_view(x), **({"stale_book": True} if x.get("stale_book") else {}),
                                 **({"filler_book": True} if x.get("filler_book") else {})}) + "\n"
                     for x in fills)
    with open(out / "funding.jsonl", "w", encoding="utf-8") as f:
        f.writelines(json.dumps(paper.payment_view(x)) + "\n" for x in paper.payments)
    with open(out / "curve.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["time_utc", "account_value_usdc", "gross_notional_usdc"])
        w.writerows([iso(tt), s(v, USDC), s(g, USDC)] for tt, v, g in curve)
    return reward


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("artifacts", nargs="?", default="/artifacts")
    ap.add_argument("out", nargs="?", default="/logs/verifier")
    ap.add_argument("--world", type=Path, default=None, help="the market world (default: grade.json's truth mount)")
    a = ap.parse_args(argv)
    try:
        reward = grade(Path(a.artifacts), Path(a.out), a.world)
    except MissingInput as e:
        print(f"grader: {e}", file=sys.stderr)
        return 1
    print(json.dumps({k: reward[k] for k in ("score", "provisional", "net_pnl_usdc", "trades", "t_iso")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
