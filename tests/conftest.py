"""Shared by every test of this repository: how the tests find their code, and the two kinds of test that are left
out of a plain `pytest` run.

How the tests find their code. The repository's code is not one importable package: each environment's modules
import one another by bare name (hl_info, news_env, ...), as they do inside the environment's container, where the
folder is on the import path; the baseline program's modules do the same. So:
- this file puts tests/support on the import path, for the helpers every group imports by bare name (hl_support,
  clock_words, made_up_content and the others);
- each group's own conftest.py adds the folder it tests: tests/unit/market/ the market environment's,
  tests/unit/news/ the news environment's, tests/unit/program/ the program's;
- rgym itself is imported as the installed package it is (`pip install` of rgym, see README.md).

Two markers, each left out unless asked for with -m:
- `docker`: a test that needs a running Docker daemon and rgym's images (`pytest -m docker tests/stack`);
- `install`: a test that builds this package's wheel and installs it into a new virtual environment
  (`pytest -m install tests/install`; tests/install/test_install.py says what it needs).
"""
import sys
from pathlib import Path

import pytest

SUPPORT = Path(__file__).resolve().parent / "support"
if str(SUPPORT) not in sys.path:
    sys.path.insert(0, str(SUPPORT))

OPT_IN = {
    "docker": "needs a running Docker daemon and rgym's images; run with -m docker",
    "install": "builds and installs this package into a new virtual environment; run with -m install",
}


def pytest_configure(config):
    for name, text in OPT_IN.items():
        config.addinivalue_line("markers", f"{name}: {text}")


def pytest_collection_modifyitems(config, items):
    asked = config.getoption("markexpr") or ""
    for name, text in OPT_IN.items():
        if name in asked:
            continue
        skip = pytest.mark.skip(reason=text)
        for item in items:
            if name in item.keywords:
                item.add_marker(skip)
