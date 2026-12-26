"""No committed fixture row and no registry entry is dated before the public data of its kind begins.

Two first days:

- **News,** 2026-01-01: the news fixtures, the made-up Internet Archive lists among them, and the registry's news
  entries.
- **Market data,** 2023-05-12, the first day of the data lake: every other fixture and registry entry.

The fixtures are read as they hold their rows: the compressed packs decompressed and the Parquet files row by row
(tests/support/repo_files.py). In them every time in milliseconds (13 digits), every ISO day (2026-01-01) and every
capture time of the made-up Internet Archive lists (14 digits) is on or after the first day; so is every date in a
fixture's own path. The GDELT rows are read by their `date` field only: the publishers' image addresses in them
carry earlier years, which are no row's date. In the data registry, the first day in each artifact's name and the
days of each source are checked.
"""
import json
import re
from datetime import datetime, timezone

import yaml

from repo_files import ROOT, files, text_of

NEWS_FIRST_DAY = "2026-01-01"
MARKET_FIRST_DAY = "2023-05-12"
RE_MS = re.compile(r"(?<![0-9.])1[0-9]{12}(?![0-9])")
RE_DAY = re.compile(r"(?<![0-9])20[0-9]{2}-[01][0-9]-[0-3][0-9](?![0-9])")
RE_COMPACT = re.compile(r"(?<![0-9])(20[0-9]{2}[01][0-9][0-3][0-9])(?:[0-9]{6})?(?![0-9])")    # 20260601, 20260601000100
REGISTRY = ROOT / "src" / "rgym_trading_preview" / "datasets" / "registry.yaml"


def _ms(day: str) -> int:
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp() * 1000)


def _early(text: str, first: str) -> list[str]:
    """The times of the text that lie before the first day: milliseconds, ISO days, 14-digit capture times."""
    return ([m.group(0) for m in RE_MS.finditer(text) if int(m.group(0)) < _ms(first)]
            + [d for d in RE_DAY.findall(text) if d < first]
            + [m.group(0) for m in RE_COMPACT.finditer(text) if len(m.group(0)) == 14
               and m.group(1) < first.replace("-", "")])


def _early_in_path(path: str, first: str) -> list[str]:
    return ([d for d in RE_COMPACT.findall(path) if d < first.replace("-", "")]
            + [d for d in RE_DAY.findall(path) if d < first])


def test_no_fixture_row_or_fixture_path_is_dated_before_the_first_day_of_its_kind():
    fixtures = [p for p in files() if p.parts[:2] == ("tests", "fixtures")]
    news = [p for p in fixtures if p.parts[2] == "news"]
    assert len(fixtures) > 100 and news
    hits = {}
    for rel in fixtures:
        first = NEWS_FIRST_DAY if rel in news else MARKET_FIRST_DAY
        text = text_of(rel)
        if rel.name.endswith(".gal.jsonl"):
            early = [row["date"] for row in map(json.loads, filter(str.strip, text.splitlines()))
                     if row["date"] < first]
        else:
            early = _early(text, first)
        early += _early_in_path(rel.as_posix(), first)
        if early:
            hits[str(rel)] = early[:5]
    assert not hits, hits


def test_no_registry_entry_is_dated_before_the_first_day_of_its_kind():
    entries = yaml.safe_load(REGISTRY.read_text(encoding="utf-8"))
    assert {e["name"].split("-")[0] for e in entries} == {"hyperliquid", "news"}
    for entry in entries:
        first = NEWS_FIRST_DAY if entry["name"].startswith("news-") else MARKET_FIRST_DAY
        assert not _early_in_path(entry["name"], first), entry["name"]
        for source in entry.get("sources") or []:
            assert not _early(source.get("days", ""), first), source
