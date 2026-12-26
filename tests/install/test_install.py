"""The package as a user installs it: a real wheel, installed (not editable) beside rgym in a new virtual environment,
and used from a folder outside any checkout.

It checks what an editable install cannot show:
- that the wheel holds exactly the package's files, hidden ones included (the .gitkeep files that keep two empty
  starting folders, the builder's skills under .agents/), and none of the leftovers a working tree may hold beside
  them: a few (a cache, an .env file, an editor's swap file, notebook checkpoints) are planted in the copy the wheels
  are built from;
- that the baseline program's entry stays executable;
- that the package installed with pip as README.md says (`--no-compile`) leaves no bytecode in the folders rgym
  copies into containers;
- that rgym finds the task and both environments under the prefix `trading` with this distribution's name, and
  that rgym's data registry merges the package's entries;
- that rgym shows the task and plans its default run by name, from the committed data manifests.
Both ways a wheel is made are checked: built straight from the source tree (what `pip install git+…` does) and built
from the source archive.

It is left out of a plain `pytest` run. To run it:

    RGYM_SOURCE=<rgym to install> pytest -m install tests/install

RGYM_SOURCE is whatever `pip install` takes for rgym: a folder of its source, named by its path or a file:// URL,
with extras ("~/rgym[hf]") or without, or "git+https://github.com/SaharaLabsAI/ReLiveGym". A folder is copied to a
temporary one and rgym is installed from the copy, with the same extras, because building rgym writes into the folder
it builds (setuptools leaves build/ and rewrites src/rgym.egg-info); a test checks that the folder is left as it
was. The test needs `uv` (https://docs.astral.sh/uv/) on the PATH; set UV_OFFLINE=1 to build and install from uv's
cache only. It takes about half a minute.
"""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from repo_files import HIDDEN, ROOT, files
from repo_files import PROGRAM_ENTRY as RUN

pytestmark = pytest.mark.install

DIST = "rgym-trading-preview"
PACKAGE = "src/rgym_trading_preview/"
GROUPS = ("rgym.envs", "rgym.tasks", "rgym.datasets")
# Planted in the copy the wheels are built from, inside folders the package data takes whole: leftovers of a working
# tree that no wheel may carry. Each file's text says it is made up.
JUNK = (
    "envs/news/.env",
    "envs/hyperliquid-market/__pycache__/hl_info.cpython-312.pyc",
    "tasks/trading/grader/.grader.py.swp",
    "tasks/trading/configs/slow-blend-program/files/workspace/program/.ipynb_checkpoints/rule-checkpoint.py",
    "tasks/trading/.pytest_cache/v/cache/lastfailed",
)
MANIFESTS = sorted((ROOT / PACKAGE / "envs").glob("*/artifacts/*.rgym-artifact.json"))
# An rgym source folder named by RGYM_SOURCE is copied without the folders at its top that building rgym needs none
# of: build output, run records, a virtual environment and every hidden folder (.git, .venv, caches). The check that
# the folder is left as it was reads all of it but the last three. __pycache__ is neither copied nor compared.
NOT_COPIED = {"build", "dist", "runs", "results", "venv"}
NOT_COMPARED = {"runs", "results", "venv"}

# what the new environment's Python reports about the installed package, as JSON
PROBE = r"""
import json, os
from pathlib import Path
import rgym_trading_preview as pkg
from rgym import discovery, manifest, roots
from rgym.driver import registry
here = Path(pkg.__file__).resolve().parent
merged = registry.merged()
own = registry.load(here / "datasets" / "registry.yaml")
news = manifest.find_environment("trading/news")
market = manifest.find_environment("trading/hyperliquid-market")
print(json.dumps({
    "package": str(here),
    "version": roots.package("trading").version,
    "hidden": [p for p in HIDDEN if (here / p).is_file()],
    "run_mode": os.stat(here / RUN).st_mode,
    "registry_files": dict(registry.files()),
    "merged": sorted(n for n in own if n in merged and merged[n].root.resolve() == here),
    "own": sorted(own),
    "task": str(manifest.find_task("trading/trading")),
    "news": str(news), "news_image": manifest.env_image(news, "trading.trading"),
    "market_image": manifest.env_image(market, "trading.trading"),
    "news_by_path": str(manifest.find_environment("../../envs/news", base=here / "tasks" / "trading")),
    "bytecode": sorted(str(p.relative_to(here)) for d in ("envs", "tasks", "datasets") for p in (here / d).rglob("*")
                       if p.name == "__pycache__" or p.suffix == ".pyc"),
}, default=str))
"""


def _left_out(folder: Path, d: str, names: list[str], at_top: set[str]) -> set[str]:
    """Of the entries `names` of the folder `d` inside the rgym source `folder`: __pycache__, and at the top the names
    in `at_top` and the hidden folders."""
    top = Path(d) == folder
    return {n for n in names
            if n == "__pycache__" or (top and (n in at_top or (n.startswith(".") and (Path(d) / n).is_dir())))}


def _tree_state(folder: Path) -> dict:
    """Every file and folder under `folder` but those left out of the comparison: path -> (size, modification time)
    for a file, None for a folder (whose time changes with a __pycache__ made in it)."""
    out = {}
    for d, dirs, names in os.walk(folder):
        dirs[:] = sorted(set(dirs) - _left_out(folder, d, dirs, NOT_COMPARED))
        rel = Path(d).relative_to(folder)
        out.update({str(rel / name): None for name in dirs})
        for name in names:
            st = (Path(d) / name).lstat()
            out[str(rel / name)] = (st.st_size, st.st_mtime_ns)
    return out


def _rgym_source(source: str, tmp: Path) -> tuple[str, Path | None]:
    """What to install rgym from, and the RGYM_SOURCE folder (None when it names none). A folder, named by its path or
    a file:// URL and followed by extras or not, is copied into `tmp` without what NOT_COPIED names and without its
    *.egg-info folders, and the copy is installed from, with the same extras."""
    path, extras = re.fullmatch(r"(?:file://)?(.*?)(\[[^\]]*\])?", source.strip()).groups()
    folder = Path(path).expanduser().resolve()
    if not path or not folder.is_dir():
        return source, None

    def skip(d, names):
        return _left_out(folder, d, names, NOT_COPIED) | {n for n in names if n.endswith(".egg-info")}

    shutil.copytree(folder, tmp / "rgym-source", symlinks=True, ignore=skip)
    return str(tmp / "rgym-source") + (extras or ""), folder


def _run(cmd, cwd, extra_env=None, **kw):
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "VIRTUAL_ENV", "PYTHONHOME")}
    env.update(extra_env or {})
    done = subprocess.run([str(c) for c in cmd], cwd=cwd, env=env, capture_output=True, text=True, **kw)
    assert done.returncode == 0, f"{' '.join(map(str, cmd))}\n{done.stdout}\n{done.stderr}"
    return done.stdout


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """The two wheels, built from a copy of the checkout with JUNK planted in it, and a new virtual environment with
    rgym and the first wheel installed (by pip, without compiling, as README.md says); an empty folder outside any
    checkout to work from; and the package's files, as paths inside the package."""
    source = os.environ.get("RGYM_SOURCE")
    uv = shutil.which("uv")
    if not source:
        pytest.skip("set RGYM_SOURCE to the rgym to install (a source folder or a git+https://… requirement)")
    if uv is None:
        pytest.skip("needs uv on the PATH")
    tmp = tmp_path_factory.mktemp("install")
    src = tmp / "src"
    for rel in files():                             # the files a checkout holds, not its .venv or build output
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, src / rel)
    content = {rel.as_posix()[len(PACKAGE):] for rel in files() if rel.as_posix().startswith(PACKAGE)}
    for rel in JUNK:
        (src / PACKAGE / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / PACKAGE / rel).write_text("made up for a test: a leftover no wheel may carry\n")
    _run([uv, "build", "--wheel", "--out-dir", tmp / "direct", src], cwd=tmp)
    _run([uv, "build", "--out-dir", tmp / "archive", src], cwd=tmp)    # the source archive, then a wheel from it
    wheels = {"direct": next((tmp / "direct").glob("*.whl")), "archive": next((tmp / "archive").glob("*.whl"))}
    _run([uv, "venv", "--seed", "--python", sys.executable, tmp / "venv"], cwd=tmp)       # --seed: with pip
    python = tmp / "venv" / "bin" / "python"
    rgym, folder = _rgym_source(source, tmp)
    before = None if folder is None else _tree_state(folder)
    _run([uv, "pip", "install", "--python", python, rgym], cwd=tmp)
    _run([python, "-m", "pip", "install", "--no-compile", "--no-index", "--no-deps", "--disable-pip-version-check",
          wheels["direct"]], cwd=tmp)
    outside = tmp / "outside"
    outside.mkdir()
    source_state = None if folder is None else (before, _tree_state(folder))
    return {"wheels": wheels, "venv": tmp / "venv", "python": python, "outside": outside, "src": src,
            "content": content, "data_root": tmp / "data-root", "source_state": source_state}


@pytest.mark.parametrize("how", ["direct", "archive"])
def test_the_wheel_holds_exactly_the_package_files_hidden_ones_and_the_execute_bit(built, how):
    with zipfile.ZipFile(built["wheels"][how]) as wheel:
        names = set(wheel.namelist())
        inside = "rgym_trading_preview/"
        held = {n[len(inside):] for n in names if n.startswith(inside) and not n.endswith("/")}
        assert held == built["content"], {"missing": sorted(built["content"] - held),
                                          "not the package's": sorted(held - built["content"])}
        assert set(HIDDEN) <= held and not set(JUNK) & held
        # The entry is executable by everyone and writable by no other user. The remaining bits follow the umask of
        # whoever checked out or unpacked the tree the wheel is built from (0o775 under umask 002): setuptools keeps
        # each file's mode as it finds it, and fixing them would take a build step of our own for bits a run never
        # uses.
        mode = stat.S_IMODE(wheel.getinfo(inside + RUN).external_attr >> 16)
        assert mode & 0o111 == 0o111 and not mode & stat.S_IWOTH, oct(mode)
        assert not [n for n in names if "__pycache__" in n or n.endswith(".pyc")]
        meta = next(n for n in names if n.endswith(".dist-info/METADATA"))
        requires = [line for line in wheel.read(meta).decode().splitlines() if line.startswith("Requires-Dist:")]
        assert not [r for r in requires if r.split()[1].lower() == "rgym"]       # rgym is no dependency
        points = wheel.read(next(n for n in names if n.endswith(".dist-info/entry_points.txt"))).decode()
        assert all(f"[{g}]\ntrading = rgym_trading_preview:" in points for g in GROUPS)


@pytest.mark.parametrize("form", ["{}", "{}[hf]", "file://{}", "file://{}[hf]"])
def test_an_rgym_source_folder_is_installed_from_a_copy_whichever_way_it_is_named(tmp_path, form):
    """Without RGYM_SOURCE: a made-up rgym folder, with build output, an .egg-info folder and a hidden folder in it."""
    folder = tmp_path / "rgym"
    for rel in ("pyproject.toml", "src/rgym/__init__.py", "src/rgym.egg-info/PKG-INFO", "build/lib/x", ".git/HEAD"):
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text("made up for a test\n")
    rgym, found = _rgym_source(form.format(folder), tmp_path / "tmp")
    copy = tmp_path / "tmp" / "rgym-source"
    assert found == folder.resolve() and rgym == str(copy) + ("[hf]" if form.endswith("[hf]") else "")
    assert sorted(str(p.relative_to(copy)) for p in copy.rglob("*") if p.is_file()) == [
        "pyproject.toml", "src/rgym/__init__.py"]
    git = "git+https://github.com/SaharaLabsAI/ReLiveGym"
    assert _rgym_source(git, tmp_path / "other") == (git, None)


def test_installing_rgym_leaves_its_source_folder_as_it_was(built):
    if built["source_state"] is None:
        pytest.skip("RGYM_SOURCE names no folder")
    before, after = built["source_state"]
    changed = sorted(p for p in before.keys() | after.keys() if before.get(p) != after.get(p))
    assert not changed, f"in RGYM_SOURCE: {changed[:20]}"


def test_rgym_lists_the_task_and_both_environments_with_the_distribution(built):
    rgym = built["venv"] / "bin" / "rgym"
    tasks = _run([rgym, "tasks", "list"], cwd=built["outside"])
    envs = _run([rgym, "envs", "list"], cwd=built["outside"])
    line = lambda text, name: next((x.split() for x in text.splitlines() if x.split()[:1] == [name]), [])  # noqa: E731
    assert line(tasks, "trading/trading")[1:3] == [DIST, "0.1.0"]
    for env in ("trading/hyperliquid-market", "trading/news"):
        assert line(envs, env)[1:3] == [DIST, "0.1.0"]


def test_the_installed_package_keeps_its_files_and_rgym_merges_its_registry(built):
    probe = f"HIDDEN = {list(HIDDEN)!r}\nRUN = {RUN!r}\n" + PROBE
    got = json.loads(_run([built["python"], "-c", probe], cwd=built["outside"]))
    here = Path(got["package"])
    assert built["venv"] in here.parents                 # the installed copy, not a source tree
    assert got["version"] == "0.1.0"
    assert got["hidden"] == list(HIDDEN)
    assert stat.S_IMODE(got["run_mode"]) & 0o111 == 0o111
    assert Path(got["registry_files"][DIST]) == here / "datasets" / "registry.yaml"
    assert got["merged"] == got["own"] and len(got["own"]) == 4
    assert Path(got["task"]) == here / "tasks" / "trading" / "task.yaml"
    assert got["news"] == got["news_by_path"] == str(here / "envs" / "news")
    assert got["news_image"] == "rgym-world-trading-news:dev"
    assert got["market_image"] == "rgym-world-trading-hyperliquid-market:dev"
    assert got["bytecode"] == []                    # rgym copies these folders into containers as they are


@pytest.mark.skipif(len(MANIFESTS) < 4, reason="this tree lacks the data manifests (envs/*/artifacts/)")
def test_rgym_shows_the_task_and_plans_its_default_run_by_name(built):
    """From the installed wheel, not only in place: the task loads by name and its default run is planned (a dry run
    starts nothing and fetches nothing)."""
    rgym = built["venv"] / "bin" / "rgym"
    isolated = {"RGYM_DATA_ROOT": str(built["data_root"])}
    show = _run([rgym, "tasks", "show", "trading/trading"], cwd=built["outside"], extra_env=isolated)
    assert "slow-blend-program" in show
    _run([rgym, "run", "trading/trading", "--dry-run"], cwd=built["outside"], extra_env=isolated)
