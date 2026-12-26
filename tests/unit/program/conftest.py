"""The slow-blend program's tests import its modules (bars, rule, lake, services, slowblend) as the program's own
entry does: its folder on the import path. tests/support is put there too, for the made-up market and services."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PROGRAM = (ROOT / "src" / "rgym_trading_preview" / "tasks" / "trading" / "configs" / "slow-blend-program"
           / "files" / "workspace" / "program")
SUPPORT = ROOT / "tests" / "support"

sys.dont_write_bytecode = True                  # no bytecode caches beside the program's shipped files
for folder in (PROGRAM, SUPPORT):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
