"""The news environment's unit tests import its modules (sources, query, channels, gdelt, article, news_env) as its
container does: the environment's folder on the import path. tests/support is put there too, for the made-up
Internet Archive (fake_archive) and the shared word pattern (clock_words). Each test file brings its own fixtures."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
NEWS = ROOT / "src" / "rgym_trading_preview" / "envs" / "news"
SUPPORT = ROOT / "tests" / "support"

sys.dont_write_bytecode = True                  # no bytecode caches beside the environment's shipped files
for folder in (NEWS, SUPPORT):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
