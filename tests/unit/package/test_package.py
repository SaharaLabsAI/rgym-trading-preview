"""The package as rgym sees it: found by name under the prefix `trading`, its rgym version range checked, each
environment's own image holding what its code imports, the task's agent layer pinning every package pip installs
there and holding what the baseline program imports, its data registry merged with rgym's, and its task loaded
through rgym's own loaders, with the default run, the shipped configs, the refusal of a run that names only a harness,
and the variants' rule. Installed not editable, the installed copy keeps its hidden files and the program's execute
bits.

The tests that load the task use a copy bound to made-up artifacts (tests/support/made_up_content.py), so that they
need no data; one test loads it in place by its name, with the data manifests committed beside the two env.yaml
files (skipped in a tree that lacks them). The tests of what rgym finds by name need the package installed,
editable or not (`pip install -e .`); without it they are skipped. No Docker, no network, no data.
"""
import ast
import importlib.util
import os
import re
import stat
import sys
from datetime import datetime, timedelta, timezone
from importlib import metadata
from pathlib import Path

import pytest
import yaml

from made_up_content import PACKAGE, content_copy
from repo_files import HIDDEN, PROGRAM_ENTRY
from rgym import discovery, manifest, roots
from rgym.driver import artifacts, images, registry, selection

DIST = "rgym-trading-preview"
PREFIX = "trading"
TASK = PACKAGE / "tasks" / "trading"            # the source tree's task, which the copies are made from
CONFIGS = ("slow-blend-builder", "slow-blend-program")
UTC = timezone.utc


def _module():
    """The package's module: the installed one, else the source file (a clone, with the package not installed)."""
    try:
        import rgym_trading_preview as module
    except ImportError:
        spec = importlib.util.spec_from_file_location("rgym_trading_preview", PACKAGE / "__init__.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


pkg = _module()
INSTALLED = Path(pkg.__file__).resolve().parent  # the folder rgym finds by name: the source tree when editable


def _installed() -> bool:
    try:
        metadata.distribution(DIST)
    except metadata.PackageNotFoundError:
        return False
    return True


needs_install = pytest.mark.skipif(not _installed(), reason=f"{DIST} is not installed (pip install -e .)")


@pytest.fixture
def fresh_packages():
    """rgym reads the installed packages once per process: read them again before and after a test that changes
    what it sees."""
    roots.forget_packages()
    yield
    roots.forget_packages()


@pytest.fixture
def copy(tmp_path):
    """A copy of the package's content bound to made-up artifacts; its folder."""
    content_copy(tmp_path / "content")
    return tmp_path / "content"


def _load_run(src, flags=None):
    return manifest.load_run(src, flags, keys_required=False, env={})


# ---- finding the package by name


@needs_install
def test_entry_points_give_absolute_folders_inside_the_package():
    points = {p.group: p for p in metadata.distribution(DIST).entry_points if p.name == PREFIX}
    assert set(points) == set(roots.GROUPS.values())
    for group, field in ((g, f) for f, g in roots.GROUPS.items()):
        folder = Path(points[group].load())
        assert folder.is_absolute() and folder.is_dir()
        assert folder == INSTALLED / field
    assert (Path(pkg.DATASETS_DIR) / "registry.yaml").is_file()
    # rgym is no dependency: it would send pip to PyPI, where neither package is
    assert not any(r.split()[0].lower() == "rgym" for r in metadata.requires(DIST) or [] if "extra ==" not in r)


@needs_install
def test_importing_a_content_folder_as_a_package_leaves_the_entry_points_folders(fresh_packages):
    """Python imports a package's folders as namespace packages; such an import must not turn what an entry point
    gives into a module, which rgym refuses."""
    import importlib
    importlib.import_module("rgym_trading_preview.tasks")
    importlib.import_module("rgym_trading_preview.envs")
    points = [p for p in metadata.distribution(DIST).entry_points if p.name == PREFIX]
    assert points and all(isinstance(p.load(), Path) for p in points)
    assert roots.package(PREFIX) is not None


@needs_install
@pytest.mark.skipif(INSTALLED == PACKAGE.resolve(),
                    reason="the package is installed editable or not at all: its folder is the source tree, whose "
                           "wheel the install test checks (pytest -m install tests/install)")
def test_the_installed_copy_keeps_the_hidden_files_and_the_execute_bit():
    """A non-editable install: the files that only the package data's `.*` patterns carry, and the program's entry
    with its execute bits."""
    assert [p for p in HIDDEN if not (INSTALLED / p).is_file()] == []
    assert stat.S_IMODE(os.stat(INSTALLED / PROGRAM_ENTRY).st_mode) & 0o111 == 0o111


@needs_install
def test_rgym_finds_the_task_and_both_environments_under_the_prefix(fresh_packages):
    found = roots.package(PREFIX)
    assert found is not None and found.origin == DIST and found.version == pkg.__version__
    task = discovery.find(discovery.TASK, "trading/trading")
    assert task.path == INSTALLED / "tasks" / "trading" and task.origin == DIST
    for env in ("hyperliquid-market", "news"):
        hit = discovery.find(discovery.ENVIRONMENT, f"trading/{env}")
        assert hit.path == INSTALLED / "envs" / env and hit.origin == DIST
    assert manifest.find_task("trading/trading") == INSTALLED / "tasks" / "trading" / "task.yaml"
    assert images.task_tag_of(INSTALLED / "tasks" / "trading") == "trading.trading"


@needs_install
def test_the_same_environment_by_its_path_and_by_its_prefixed_name(fresh_packages):
    """The task names its environments by relative paths; installed, the folder they reach is the package's, with
    the package's name and the same image tag as the name a user types."""
    task = INSTALLED / "tasks" / "trading"
    for env in ("hyperliquid-market", "news"):
        by_name = manifest.find_environment(f"trading/{env}")
        by_path = manifest.find_environment(f"../../envs/{env}", base=task)
        assert by_name == by_path
        named = discovery.name_of(discovery.ENVIRONMENT, task / ".." / ".." / "envs" / env)
        assert (named.name, named.origin) == (f"trading/{env}", DIST)
        assert manifest.env_image(by_path, "trading.trading") == f"rgym-world-trading-{env}:dev"


def test_the_version_range_reads_and_holds_this_rgym():
    assert roots.in_range(roots.version() or "0.1.1", pkg.RGYM_VERSIONS)
    assert roots.in_range("0.1.9", pkg.RGYM_VERSIONS) and not roots.in_range("0.2.0", pkg.RGYM_VERSIONS)
    assert not roots.in_range("0.1.0", pkg.RGYM_VERSIONS)            # it cannot unpack the lake's bundles


@needs_install
def test_an_rgym_outside_the_range_refuses_the_package_naming_both_versions(monkeypatch, fresh_packages):
    monkeypatch.setattr(roots, "version", lambda: "0.2.0")
    roots.forget_packages()
    assert roots.package(PREFIX) is None
    why = roots.why_refused(PREFIX)
    assert pkg.RGYM_VERSIONS in why and "0.2.0" in why
    assert discovery.find(discovery.TASK, "trading/trading") is None


MANIFESTS = sorted((PACKAGE / "envs").glob("*/artifacts/*.rgym-artifact.json"))


@needs_install
@pytest.mark.skipif(len(MANIFESTS) < 4, reason="this tree lacks the data manifests (envs/*/artifacts/)")
def test_the_task_loads_in_place_by_its_name(fresh_packages):
    task = manifest.load_task(manifest.find_task("trading/trading"))
    assert task.public_name == "trading/trading"
    assert {d.name for d in task.definition.envs} >= {"hyperliquid-market", "news"}


# ---- the environments' images


def _dist(requirement: str) -> str:
    """A distribution's name as packaging normalises it, from a requirement line or a metadata name."""
    return re.sub(r"[-_.]+", "-", re.split(r"[\s;\[<>=!~]", requirement.strip(), maxsplit=1)[0]).lower()


def _imports(folder: Path) -> set[str]:
    """The top-level modules the folder's code imports, conditional and late imports included."""
    out = set()
    for py in folder.glob("*.py"):
        for node in ast.walk(ast.parse(py.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                out |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                out.add(node.module.split(".")[0])
    return out


@pytest.mark.parametrize("env", ["hyperliquid-market", "news"])
def test_each_environment_builds_its_own_image_with_every_package_its_code_imports(env):
    """An environment runs on its own image, rgym's core image plus its pinned requirements.txt, with its folder
    mounted. Every module its code imports must come from the standard library, its folder, rgym and the packages
    rgym's core image installs (rgym's own dependencies), or requirements.txt."""
    folder = PACKAGE / "envs" / env
    assert yaml.safe_load((folder / "env.yaml").read_text(encoding="utf-8"))["image"] == "Dockerfile"
    dockerfile = (folder / "Dockerfile").read_text(encoding="utf-8").splitlines()
    assert [line for line in dockerfile if line.startswith("FROM ")] == ["FROM ${RGYM_CORE_IMAGE}"]
    assert f"ARG RGYM_CORE_IMAGE={images.CORE_IMAGE}" in dockerfile       # the core image as `rgym build` tags it
    pinned = {_dist(line) for line in (folder / "requirements.txt").read_text(encoding="utf-8").splitlines()
              if line.strip() and not line.lstrip().startswith("#")}
    core = {"rgym"} | {_dist(r) for r in metadata.requires("rgym") or [] if "extra ==" not in r}
    owners = metadata.packages_distributions()
    missing = {}
    for module in sorted(_imports(folder) - set(sys.stdlib_module_names) - {p.stem for p in folder.glob("*.py")}):
        dists = {_dist(d) for d in owners.get(module, [])} or {_dist(module)}
        if not dists & (core | pinned):
            missing[module] = sorted(dists)
    assert not missing, f"envs/{env} imports these, which neither rgym's core image nor requirements.txt has: {missing}"


def test_the_agent_layer_pins_every_package_pip_installs_and_holds_what_the_program_imports():
    """The task's agent layer installs Debian's python3-* packages, then two packages with pip. constraints.txt pins
    every package pip installs there, their dependencies included: one NAME==VERSION line each, mounted for the build
    step, passed with -c to each pip install and checked by the licence step (--pinned), which stops the build when
    pip added a package the file misses; the Dockerfile's own pins agree with it. Every module the shipped
    program imports comes from the standard library, the program's folder, Debian's packages or the constraints."""
    agent = TASK / "agent"
    text = "\n".join(x for x in (agent / "Dockerfile").read_text(encoding="utf-8").splitlines()
                     if not x.lstrip().startswith("#"))
    assert "--mount=type=bind,source=constraints.txt,target=/tmp/constraints.txt" in text
    assert "/tmp/licences.py /usr/share/licenses --since /tmp/before-pip.txt --pinned /tmp/constraints.txt" in text
    pins = {}
    for line in (agent / "constraints.txt").read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            name, sep, version = line.strip().partition("==")
            assert sep and re.fullmatch(r"[A-Za-z0-9][\w.-]*", name) and re.fullmatch(r"\d[\w.+!]*", version), line
            assert _dist(name) not in pins, f"{name} is pinned twice"
            pins[_dist(name)] = version
    installs = [m.split() for m in re.findall(r"\bpip install ([^\\&]+)", text)]
    assert len(installs) == 2, installs
    for words in installs:
        assert words[words.index("-c") + 1] == "/tmp/constraints.txt", words
        named = [w for i, w in enumerate(words) if not w.startswith("-") and words[i - 1] != "-c"]
        assert named and all(pins.get(_dist(w)) == w.partition("==")[2] for w in named), (named, pins)
    apt = re.search(r"apt-get install ([^\\&]+)", text).group(1).split()
    debian = {_dist(w.removeprefix("python3-")) for w in apt if w.startswith("python3-")}
    program = TASK / "configs" / "slow-blend-program" / "files" / "workspace" / "program"
    owners = metadata.packages_distributions()
    missing = {}
    for module in sorted(_imports(program) - set(sys.stdlib_module_names) - {p.stem for p in program.glob("*.py")}):
        dists = {_dist(d) for d in owners.get(module, [])} or {_dist(module)}
        if not dists & (debian | set(pins)):
            missing[module] = sorted(dists)
    assert not missing, f"the program imports these, which the agent layer does not install: {missing}"


# ---- the data registry


def test_the_registry_loads_and_registers_every_artifact_the_environments_mount():
    entries = registry.load(PACKAGE / "datasets" / "registry.yaml")
    mounted = {}
    for env_yaml in sorted((PACKAGE / "envs").glob("*/env.yaml")):
        spec = yaml.safe_load(env_yaml.read_text(encoding="utf-8"))
        mounted.update({e["artifact"]: (spec["name"], e["name"]) for e in spec["data"]})
    assert set(entries) == set(mounted)
    for name, entry in entries.items():
        assert entry["audience"] == "agent"
        assert not entry["build"]                   # the builders are not part of this package: fetch is the route
        assert entry["availability"] and entry["licence"]
    # the two artifacts a run fetches by day have a layout; the news artifacts are whole
    assert {n for n, e in entries.items() if e["layout"]} == {n for n, (env, _) in mounted.items()
                                                              if env == "hyperliquid-market"}


@pytest.mark.skipif(len(MANIFESTS) < 4, reason="this tree lacks the data manifests (envs/*/artifacts/)")
def test_every_registry_entry_is_its_committed_manifest():
    """rgym's own check: the digest, the byte and file sums, and for the two entries with a layout every manifest path
    a base file or a day file."""
    entries = registry.load(PACKAGE / "datasets" / "registry.yaml")
    for name, entry in entries.items():
        path = registry.manifest_path(entry)
        assert path.parent.name == "artifacts" and path.parent.parent.parent.name == "envs"
        assert registry.check(entry, artifacts.read_manifest(path), audience="agent") == [], name


@needs_install
def test_rgym_merges_the_registry_with_its_own(fresh_packages):
    file = INSTALLED / "datasets" / "registry.yaml"
    assert dict(registry.files())[DIST].resolve() == file
    merged = registry.merged()
    own = registry.load(file)
    assert set(own) <= set(merged)
    assert all(merged[n].root.resolve() == INSTALLED for n in own)
    assert set(merged) - set(own)                   # rgym's own entries are still there


# ---- the task, through rgym's loaders


def test_the_task_loads_by_its_path_with_the_package_not_installed(copy, monkeypatch, fresh_packages):
    """A clone: rgym installed, this package not. Entry points of this distribution are hidden from rgym, the
    current folder is the copy's root, and the task is named by its path, as README.md shows."""
    real = metadata.entry_points
    monkeypatch.setattr(metadata, "entry_points",
                        lambda **kw: metadata.EntryPoints(p for p in real(**kw)
                                                          if getattr(p.dist, "name", None) != DIST))
    roots.forget_packages()
    assert roots.package(PREFIX) is None
    monkeypatch.chdir(copy)
    target = manifest.run_target("./tasks/trading")
    assert target == (copy / "tasks" / "trading" / "configs" / "slow-blend-program" / "run.yaml").resolve()
    task = manifest.load_task("./tasks/trading")
    assert {d.name for d in task.definition.envs} >= {"hyperliquid-market", "news"}
    exp = _load_run(target)
    assert exp.run_config["agent"]["harness"] == "command"


def test_the_default_run_is_the_program_on_the_default_variant(copy):
    task = manifest.load_task(copy / "tasks" / "trading")
    assert task.defaults.run_config == "slow-blend-program"
    assert task.defaults.variant in task.definition.variants
    exp = _load_run(manifest.run_target(str(copy / "tasks" / "trading")))
    rc = exp.run_config
    assert rc["agent"]["harness"] == "command" and rc["agent"]["model"] is None
    assert rc["variant"] == task.defaults.variant and rc["clock"]["preset"] == "skip-idle"
    # the program's entry is run by rgym's launcher, so it must stay executable
    assert os.stat(copy / PROGRAM_ENTRY).st_mode & stat.S_IXUSR


@pytest.mark.parametrize("config", CONFIGS)
def test_each_shipped_config_names_no_task_states_its_variant_and_skip_idle_and_loads(copy, config):
    raw = yaml.safe_load((TASK / "configs" / config / "run.yaml").read_text(encoding="utf-8"))
    assert not {"task", "task_path", "world_file"} & set(raw)      # a config inside a task names none
    task = yaml.safe_load((TASK / "task.yaml").read_text(encoding="utf-8"))
    assert raw["variant"] == task["defaults"]["variant"] and raw["clock"] == {"preset": "skip-idle"}
    exp = _load_run(manifest.task_config(copy / "tasks" / "trading", config))
    assert exp.run_config["variant"] == raw["variant"]
    assert exp.run_config["clock"]["preset"] == "skip-idle"
    # neither config fetches or mounts the GDELT index
    assert exp.run_config["environments"]["news"]["data"]["gdelt"] is False


@pytest.mark.parametrize("harness", ["codex", "claude-code"])
def test_a_run_that_names_only_a_harness_is_refused_naming_both_configs(copy, harness):
    with pytest.raises(manifest.ManifestError) as err:
        _load_run(manifest.run_target(str(copy / "tasks" / "trading"), harness=harness), {"harness": harness})
    text = str(err.value)
    assert "no instruction" in text
    assert all(f"--config {c}" in text for c in CONFIGS)


def test_a_run_config_with_its_own_instruction_is_accepted(copy, tmp_path):
    (tmp_path / "AGENTS.md").write_text("Trade the paper account.\n", encoding="utf-8")
    (tmp_path / "run.yaml").write_text(yaml.safe_dump({
        "schema": "rgym/run/v1", "task_path": str(copy / "tasks" / "trading"),
        "agent": {"harness": "codex", "model": "gpt-6.1-sol", "assets": {"instruction": "./AGENTS.md"}}}))
    assert _load_run(tmp_path / "run.yaml").run_config["agent"]["harness"] == "codex"


# ---- the variants' rule


def _t(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def test_the_variants_follow_the_rule_and_lie_inside_every_span():
    """One week from Monday 2026-04-27, and one variant for every month that lies inside the market environment's
    span. Every variant lies inside both environments' spans; the default is one of them."""
    task = yaml.safe_load((TASK / "task.yaml").read_text(encoding="utf-8"))
    spans = {p.parent.name: yaml.safe_load(p.read_text(encoding="utf-8"))["span"]
             for p in (PACKAGE / "envs").glob("*/env.yaml")}
    first, end = (_t(spans["hyperliquid-market"][k]) for k in ("start", "end"))
    assert first == datetime(2026, 1, 1, tzinfo=UTC)
    want = {"week-2026-04-27": ("2026-04-27T00:00:00Z", "2026-05-04T00:00:00Z")}
    year, month = first.year, first.month
    while True:
        start, nxt = datetime(year, month, 1, tzinfo=UTC), datetime(year + month // 12, month % 12 + 1, 1, tzinfo=UTC)
        if nxt > end:
            break
        want[f"{year}-{month:02d}"] = (start.strftime("%Y-%m-%dT%H:%M:%SZ"), nxt.strftime("%Y-%m-%dT%H:%M:%SZ"))
        year, month = nxt.year, nxt.month
    got = {name: (v["window"]["start"], v["window"]["end"]) for name, v in task["variants"].items()}
    assert got == want
    assert task["defaults"]["variant"] in got
    for start, stop in got.values():
        for span in spans.values():
            assert _t(span["start"]) <= _t(start) < _t(stop) <= _t(span["end"])


def _days_held(entry: str) -> dict[str, set]:
    """{stream: its days} of one data entry of the market environment, from the committed manifest."""
    folder = PACKAGE / "envs" / "hyperliquid-market"
    spec = yaml.safe_load((folder / "env.yaml").read_text(encoding="utf-8"))
    name = next(d["artifact"] for d in spec["data"] if d["name"] == entry)
    layout = next(e["layout"] for e in yaml.safe_load((PACKAGE / "datasets" / "registry.yaml").read_text(
        encoding="utf-8")) if e["name"] == name)
    held = artifacts.read_manifest(folder / "artifacts" / f"{name}{artifacts.MANIFEST_SUFFIX}")
    return {stream: set(days) for stream, days in selection.classify(held, layout)[1].items()}


def test_the_committed_manifests_hold_every_variant_s_days():
    """The market data: every stream of the fetch rule's core part on each day from the day before a variant's start to
    the day of its end. The lake: contexts from 100 days before the start, the history the baseline reads, to the
    window's last day."""
    env = yaml.safe_load((PACKAGE / "envs" / "hyperliquid-market" / "env.yaml").read_text(encoding="utf-8"))
    core = env["fetch"]["world"]["core"]["streams"]
    market, contexts, day = _days_held("world"), _days_held("lake")["contexts"], timedelta(days=1)
    short = []
    for name, v in yaml.safe_load((TASK / "task.yaml").read_text(encoding="utf-8"))["variants"].items():
        start, end = _t(v["window"]["start"]).date(), _t(v["window"]["end"]).date()
        need = {start + i * day for i in range(-1, (end - start).days + 1)}
        short += [(name, s) for s in core if not need <= market[s]]
        short += [(name, "lake")] if min(contexts) > start - 100 * day or max(contexts) < end - day else []
    assert not short
