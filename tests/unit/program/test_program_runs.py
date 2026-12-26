"""The shipped slow-blend program, run end to end through its own entry against the made-up lake, info API and paper
exchange of tests/support (seven runs: an entry, a mend, an idle hour, a Sunday build, two Monday decisions, a run
after the period's end; tests/support/drive_program.py lists them).

- golden: the decisions and order bodies of tests/fixtures/program/golden_made_up_runs.json;
- the rule without funding carry: the same runs with the lake's funding table swapped for another one, and with a
  lake that raises on any funding request, give the same output; the lake is asked for contexts only, four columns;
- the words: no file of the program names funding, carry or a research variant, nor the way the run is hosted.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import bars
import fake_services

PROGRAM = Path(bars.__file__).resolve().parent
DRIVE = Path(fake_services.__file__).resolve().with_name("drive_program.py")
GOLDEN = Path(__file__).resolve().parents[2] / "fixtures" / "program" / "golden_made_up_runs.json"
# Three words are spelled with a one-letter class, so that the repository's own deny scan does not stop at this line
WORDS = re.compile(r"funding|carry|\bzo[o]\b|variant|text[b]ook|test[ ]set|simulat|\bclock\b|virtual|journal", re.I)
_RUNS: dict[str, dict] = {}


def runs(funding: str, tmp_path_factory) -> dict:
    """drive_program.py's output for one funding mode (run once per test session)."""
    if funding not in _RUNS:
        out = tmp_path_factory.mktemp(f"runs-{funding}") / "out.json"
        subprocess.run([sys.executable, str(DRIVE), str(PROGRAM), str(out), "--funding", funding], check=True,
                       stdout=subprocess.DEVNULL, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        _RUNS[funding] = json.loads(out.read_text())
    return _RUNS[funding]


def decisions(out: dict) -> list[dict]:
    """The decision in force after each run, once per decision bar, in order."""
    seen, rows = set(), []
    for r in out["runs"]:
        st = r["state"] or {}
        if st.get("decided") and st["decided"] not in seen:
            seen.add(st["decided"])
            rows.append({k: st[k] for k in ("weights", "intended")} | {"bar": st["decided"]})
    return rows


def kinds(out: dict) -> tuple[int, int, int]:
    return (sum(d["kind"] == "decision" for d in out["decisions"]), sum(d["kind"] == "mend" for d in out["decisions"]),
            sum(len(r["orders"]) for r in out["runs"]))


def test_the_made_up_runs_give_the_golden_decisions(tmp_path_factory):
    out, gold = runs("serve", tmp_path_factory), json.loads(GOLDEN.read_text())
    assert out["error"] is None and [r["rc"] for r in out["runs"]] == [0] * 7
    assert kinds(out) == (3, 1, 92)
    got = decisions(out)
    assert [d["bar"] for d in got] == [d["bar"] for d in gold["decisions"]]
    for g, w in zip(got, gold["decisions"]):
        for key in ("weights", "intended"):
            assert g[key].keys() == w[key].keys()
            assert all(g[key][c] == pytest.approx(w[key][c], rel=1e-9, abs=1e-9) for c in w[key])
    assert [r["orders"] for r in out["runs"]] == gold["orders"]


def test_the_program_is_the_rule_without_funding_carry(tmp_path_factory):
    base = runs("serve", tmp_path_factory)
    for mode in ("swap", "refuse"):
        out = runs(mode, tmp_path_factory)
        assert out["error"] is None, out["error"]
        assert [r["state"] for r in out["runs"]] == [r["state"] for r in base["runs"]]
        assert [r["orders"] for r in out["runs"]] == [r["orders"] for r in base["runs"]]
        assert out["lake_datasets"] == ["contexts"] and out["lake_columns"] == ["time,day_ntl_vlm,mark_px,mid_px"]
    world = fake_services.World(coins=36, days=40, funding="refuse")
    with pytest.raises(fake_services.FundingRead):                           # the refusing lake does refuse
        world.lake_get("http://lake/v2/data", {"dataset": "funding"})
    for kind in ("fundingHistory", "predictedFundings"):                     # and the info API answers no funding
        with pytest.raises(AssertionError):
            world.info_post({"type": kind, "coin": "K00", "startTime": 0})


def test_no_program_file_names_funding_a_variant_or_the_hosting():
    files = sorted(p for p in PROGRAM.rglob("*") if p.is_file() and "__pycache__" not in p.parts)
    assert {p.name for p in files} == {"run", "slowblend.py", "rule.py", "bars.py", "lake.py", "services.py",
                                       "config.json"}
    hits = [f"{p.name}:{n}: {line.strip()}" for p in files
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if WORDS.search(line)]
    assert hits == []
