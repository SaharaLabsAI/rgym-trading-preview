"""A copy of the package's content that rgym can load before any real data is on the machine.

The task as shipped names the real artifacts, which a test machine does not hold and a unit test must not fetch.
So the tests that load the task through rgym's own loaders load a copy:
`content_copy(dest)` copies tasks/, envs/ and datasets/ of the package into `dest`, keeping their relative places, so
the task still finds its two environments by the relative paths in its task.yaml. Then it binds every data entry to
a made-up artifact:

- each artifact is a folder of a few small files whose text says it is made up, laid out as the real artifact's
  layout asks (a base file and one day file of one stream for the market data and the lake);
- its manifest is written by rgym's own pack (rgym.driver.artifacts, what `rgym data pack` runs) into the copied
  environment's artifacts/ folder;
- the copied env.yaml files name these artifacts (made-up-market-v1 and the like) instead of the real ones, and the
  copied datasets/registry.yaml registers them with their digests and no remote, keeping the real entries' layouts.

The artifacts' names differ from the real ones on purpose: rgym merges this copy's registry with the installed
package's, and one name with two digests is an error. The made-up folders are returned, keyed by
`<environment>.<data entry>`, for a test that binds them to a run.

    from made_up_content import PACKAGE, content_copy, made_up_name
"""
from __future__ import annotations

import shutil
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "src" / "rgym_trading_preview"
CONTENT = ("tasks", "envs", "datasets")
MADE_UP = "Made up for a test of rgym-trading-preview: not market data, not news.\n"
# the files of each made-up artifact, by data entry: paths the real entry's layout classifies as a base file or a day
# file (datasets/registry.yaml), so that rgym's check of a manifest against its entry passes
FILES = {
    "world": ["meta.json", "book/20260427.jsonl.zst", "book/20260427.idx.json"],
    "lake": ["store.json", "contexts/2026-04-27.parquet"],
    "channels": ["bwenews.jsonl"],
    "gdelt": ["index/meta.json"],
}


def made_up_name(real: str) -> str:
    """The made-up artifact that stands for the real artifact `real` in a copy: made-up-<its content>-v1."""
    content = real.split("-")[1]                    # hyperliquid-market-... -> market; news-gdelt-... -> gdelt
    return f"made-up-{content}-v1"


def _registry(path: Path) -> list[dict]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or []


def content_copy(dest: Path) -> dict[str, Path]:
    """Copy the package's content into `dest` and bind it to made-up artifacts (the module docstring). Returns the
    made-up artifact folders, keyed by `<environment>.<data entry>`; they lie in `dest/data/`."""
    from rgym.driver import artifacts

    dest.mkdir(parents=True, exist_ok=True)
    for part in CONTENT:
        shutil.copytree(PACKAGE / part, dest / part, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    real = {e["name"]: e for e in _registry(PACKAGE / "datasets" / "registry.yaml")}
    entries, folders = [], {}
    for env_yaml in sorted((dest / "envs").glob("*/env.yaml")):
        env_dir = env_yaml.parent
        spec = yaml.safe_load(env_yaml.read_text(encoding="utf-8"))
        text = env_yaml.read_text(encoding="utf-8")
        for entry in spec.get("data") or []:
            name = made_up_name(entry["artifact"])
            folder = dest / "data" / name
            for rel in FILES[entry["name"]]:
                (folder / rel).parent.mkdir(parents=True, exist_ok=True)
                (folder / rel).write_text(MADE_UP, encoding="utf-8")
            (env_dir / "artifacts").mkdir(exist_ok=True)
            manifest = artifacts.pack_to(folder, env_dir / "artifacts" / f"{name}{artifacts.MANIFEST_SUFFIX}",
                                         note="made up for a test")
            text = text.replace(entry["artifact"], name)
            row = {"name": name, "digest": manifest["digest"], "bytes": manifest["bytes"],
                   "files": manifest["count"], "audience": "agent", "licence": "made up for a test",
                   "note": "made up for a test"}
            if real[entry["artifact"]].get("layout"):
                row["layout"] = real[entry["artifact"]]["layout"]
            entries.append(row)
            folders[f"{spec['name']}.{entry['name']}"] = folder
        env_yaml.write_text(text, encoding="utf-8")
    (dest / "datasets" / "registry.yaml").write_text(yaml.safe_dump(entries, sort_keys=False), encoding="utf-8")
    return folders
