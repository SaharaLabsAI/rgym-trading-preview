"""Run the slow-blend program against the made-up services of fake_services.py, through its own entry
`slowblend.main`, and write what it did as JSON.

    python drive_program.py <program dir> <out.json> [--funding serve|swap|refuse] [--trace]

--funding: the made-up lake answers requests for its funding dataset (`serve`), answers them from another made-up
funding table (`swap`), or raises FundingRead on them (`refuse`).

The program directory is copied to a temporary folder first (its state/ and caches never touch the source), with
`jobs` set to 1 in the copy's config.json: the parser then runs in this process, where the fake lake is. The three
HTTP methods are found by class name in the program's own modules (Lake._get, Info.post, Exchange._call), and the
program's `now` and `sleep_until` are replaced by the fake world's time.

The runs, on a lake that begins 2030-01-01 (a Tuesday), for a period 2030-04-24 00:00 to 2030-05-13 00:00:
    setup  Wed 04-24 00:00   the entry: the decision of Sun 04-21, last day from the lake; one order is refused
    bar    Wed 04-24 01:00   a mend: the refused order again
    bar    Wed 04-24 02:00   nothing to do
    bar    Sun 04-28 01:00   builds Monday's market
    bar    Mon 04-29 00:00   the decision of Sun 04-28, last day from the info API
    bar    Mon 05-06 00:00   the decision of Sun 05-05 with no market built on Sunday (a missed run)
    bar    Mon 05-13 00:00   the period is over: nothing

--trace records every function of the program's files that was entered (file, name, first line).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import threading

import pandas as pd

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fake_services import FundingRead, World  # noqa: E402

RUNS = [("setup", "2030-04-24T00:00Z"), ("bar", "2030-04-24T01:00Z"), ("bar", "2030-04-24T02:00Z"),
        ("bar", "2030-04-28T01:00Z"), ("bar", "2030-04-29T00:00Z"), ("bar", "2030-05-06T00:00Z"),
        ("bar", "2030-05-13T00:00Z")]
RUN_FILE = {"agent": "a0", "window": {"start": "2030-04-24T00:00:00Z", "end": "2030-05-13T00:00:00Z"},
            "account": {"initial_balance_usdc": 50000, "taker_fee": "0.00045"}}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("program")
    ap.add_argument("out")
    ap.add_argument("--funding", default="serve", choices=("serve", "swap", "refuse"))
    ap.add_argument("--trace", action="store_true")
    args = ap.parse_args()

    tmp = tempfile.mkdtemp(prefix="slowblend-check-")
    work = os.path.join(tmp, "program")
    shutil.copytree(args.program, work, ignore=shutil.ignore_patterns("state", "__pycache__"))
    cfg_path = os.path.join(work, "config.json")
    cfg = json.load(open(cfg_path))
    cfg["jobs"] = 1
    json.dump(cfg, open(cfg_path, "w"))
    run_file = os.path.join(tmp, "run.json")
    json.dump(RUN_FILE, open(run_file, "w"))

    seen: set[tuple[str, str, int]] = set()

    def profile(frame, event, arg):
        if event == "call":
            code = frame.f_code
            if code.co_filename.startswith(work):
                seen.add((os.path.basename(code.co_filename), code.co_name, code.co_firstlineno))

    if args.trace:
        threading.setprofile(profile)
        sys.setprofile(profile)

    sys.path.insert(0, work)
    import slowblend  # noqa: E402  (the program under test)

    world = World(coins=36, first_day="2030-01-01", days=135, seed=0,
                  funding="refuse" if args.funding == "refuse" else "serve")
    if args.funding == "swap":                      # another funding table: reversed in time, sign flipped, larger
        world.fund = -5.0 * world.fund[::-1].copy()
    mods = [m for m in list(sys.modules.values()) if getattr(m, "__file__", None) and m.__file__.startswith(work)]
    found = {}
    for m in mods:
        for name in ("Lake", "Info", "Exchange"):
            cls = getattr(m, name, None)
            if isinstance(cls, type) and cls.__module__ == m.__name__:
                found[name] = cls
        for cache in ("CACHE", "CTX_CACHE", "HIST_CACHE"):
            if isinstance(getattr(m, cache, None), str):
                setattr(m, cache, os.path.join(tmp, "cache", m.__name__, cache))
    found["Lake"]._get = lambda self, url, params=None, stream=False: world.lake_get(url, params, stream)
    found["Info"].post = lambda self, body, weight=20: world.info_post(body)
    found["Exchange"]._call = lambda self, method, path, body=None: world.paper_call(method, path, body)
    slowblend.now = lambda: world.now
    slowblend.sleep_until = lambda t: setattr(world, "now", max(world.now, t))
    slowblend.RUN_FILE = run_file
    slowblend.log = lambda msg: None

    out = {"program": os.path.abspath(args.program), "funding": args.funding, "runs": [], "error": None}
    state = os.path.join(work, "state", "state.json")
    try:
        for k, (wake, at) in enumerate(RUNS):
            world.now = pd.Timestamp(at)
            for m in mods:                          # each run is a new process: nothing a process keeps survives
                for name in ("_LAKES", "_LOADED"):
                    if isinstance(getattr(m, name, None), dict):
                        getattr(m, name).clear()
            if k == 0:
                world.refuse_once = {"K03"}
            n_orders, n_lake = len(world.orders), len(world.lake_requests)
            rc = slowblend.main(["--wake", wake, f"Scheduled run at {at}."])
            out["runs"].append({"wake": wake, "at": at, "rc": rc, "orders": world.orders[n_orders:],
                                "lake_requests": world.lake_requests[n_lake:],
                                "state": json.load(open(state)) if os.path.exists(state) else None})
    except FundingRead as e:
        out["error"] = f"FundingRead: {e}"
    finally:
        sys.setprofile(None)
        threading.setprofile(None)
    dec = os.path.join(work, "state", "decisions.jsonl")
    out["decisions"] = [json.loads(line) for line in open(dec)] if os.path.exists(dec) else []
    out["lake_datasets"] = sorted({r["dataset"] for r in world.lake_requests if "dataset" in r})
    out["lake_columns"] = sorted({r["columns"] for r in world.lake_requests if "columns" in r})
    out["lake_data_requests"] = sum(1 for r in world.lake_requests if r["path"] == "v2/data")
    out["trace"] = sorted(seen)
    json.dump(out, open(args.out, "w"), indent=1, sort_keys=True, default=str)
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"{args.program}: {len(out['decisions'])} records, {sum(len(r['orders']) for r in out['runs'])} orders, "
          f"lake datasets {out['lake_datasets']}, error {out['error']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
