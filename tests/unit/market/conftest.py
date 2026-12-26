"""The Hyperliquid market environment's tests import its modules by bare name (hl_store, hl_info, hl_paper,
market_env, ...), as the environment's container does: its folder on the import path. tests/support is put there too,
for hl_support.py."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
MARKET = ROOT / "src" / "rgym_trading_preview" / "envs" / "hyperliquid-market"
SUPPORT = ROOT / "tests" / "support"

sys.dont_write_bytecode = True                  # no bytecode caches beside the environment's shipped files
for folder in (MARKET, SUPPORT):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
