"""The repository's files, and the text each one holds, for the tests that read the whole tree
(tests/unit/package/test_public_text.py, test_fixture_dates.py).

    files()        -> [Path]   every file of the repository, relative to its root: in a git checkout the files git
                               tracks or would track (ignored ones left out), else every file under the root; never
                               a virtual environment, a build's output, a cache, or an .env file
    text_of(path)  -> str      what the file holds as text: a compressed pack (*.jsonl.zst) decompressed, a Parquet
                               file's metadata and rows as JSON lines, any other file read as UTF-8 (undecodable
                               bytes replaced)
    HIDDEN, PROGRAM_ENTRY      paths inside the package that an install must keep as they are: the hidden files
                               (two .gitkeep files that hold empty starting folders, the builder's skills under
                               .agents/), and the baseline program's executable entry
"""
from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HIDDEN = (
    "tasks/trading/assets/common/home/agent/cron-logs/.gitkeep",
    "tasks/trading/assets/common/workspace/notes/.gitkeep",
    "tasks/trading/configs/slow-blend-builder/files/workspace/.agents/skills/scheduled-program/SKILL.md",
    "tasks/trading/configs/slow-blend-builder/files/workspace/.agents/skills/slow-blend/SKILL.md",
    "tasks/trading/configs/slow-blend-builder/files/workspace/.agents/skills/slow-blend/references/data.md",
)
PROGRAM_ENTRY = "tasks/trading/configs/slow-blend-program/files/workspace/program/run"
SKIP_DIRS ={".git", ".venv", "venv", "build", "dist", "__pycache__", ".pytest_cache", "node_modules", "runs"}


def _never(rel: Path) -> bool:
    """A path the tests never open: key files, and the folders of SKIP_DIRS."""
    return (rel.name == ".env" or rel.suffix == ".env" or any(part in SKIP_DIRS or part.endswith(".egg-info")
                                                              for part in rel.parts))


def files() -> list[Path]:
    try:
        out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                             capture_output=True, check=True).stdout.decode()
        found = [Path(p) for p in out.split("\0") if p]
    except (OSError, subprocess.CalledProcessError):        # not a git checkout: an unpacked archive
        found = [p.relative_to(ROOT) for p in ROOT.rglob("*") if p.is_file()]
    return sorted(p for p in found if not _never(p) and (ROOT / p).is_file())


def text_of(rel: Path) -> str:
    path = ROOT / rel
    if path.name.endswith(".jsonl.zst"):
        import zstandard
        with zstandard.ZstdDecompressor().stream_reader(io.BytesIO(path.read_bytes()), read_across_frames=True) as r:
            return r.read().decode("utf-8", errors="replace")
    if path.suffix == ".parquet":
        import pyarrow.parquet as pq
        table = pq.ParquetFile(path)

        def meta(m):
            return {k.decode(): v.decode(errors="replace") for k, v in (m or {}).items()}

        lines = [json.dumps(meta(table.schema_arrow.metadata)),
                 json.dumps({field.name: meta(field.metadata) for field in table.schema_arrow})]
        return "\n".join(lines + [json.dumps(row, default=str) for row in table.read().to_pylist()])
    return path.read_text(encoding="utf-8", errors="replace")
