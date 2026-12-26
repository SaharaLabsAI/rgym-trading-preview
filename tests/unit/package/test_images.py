"""The recipes of this package's four images (the two environments', the task's agent layer and its grader), read
without Docker, on rgym's convention for image recipes: every FROM names a build argument whose default is a public
image pinned by digest or one of rgym's own local tags, or that rgym always passes; and each image carries the licence
texts of the Python packages it installs under /usr/share/licenses/<package>/, copied by licences.py, which is run
here on this machine's own packages.
"""
import re
import subprocess
import sys
from importlib import metadata

from made_up_content import PACKAGE
from rgym import roots
from rgym.driver import images

DOCKERFILES = {
    "market": PACKAGE / "envs" / "hyperliquid-market" / "Dockerfile",
    "news": PACKAGE / "envs" / "news" / "Dockerfile",
    "agent": PACKAGE / "tasks" / "trading" / "agent" / "Dockerfile",
    "grader": PACKAGE / "tasks" / "trading" / "grader" / "Dockerfile",
}
LICENCES = "/usr/share/licenses"
RE_ARG = re.compile(r"^ARG\s+(\w+)(?:=(\S+))?", re.M)
RE_FROM = re.compile(r"^FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?", re.M | re.I)
RE_PINNED = re.compile(r"[a-z0-9./:_-]+@sha256:[0-9a-f]{64}")
RE_PIP = re.compile(r"pip install ((?:--?[\w-]+ )*)(.+?)\s*(?:\\|&&|$)", re.M)
MOUNT = "--mount=type=bind,source={0},target=/tmp/{0}"


def _text(name: str) -> str:
    return DOCKERFILES[name].read_text(encoding="utf-8")


def test_the_package_has_four_image_recipes_and_each_base_is_a_build_argument_on_rgyms_convention():
    """No FROM names an image by a floating tag: each names a build argument declared before the first FROM, whose
    default is a public image pinned by the digest of its multi-architecture index, rgym's core image as `rgym build`
    tags it, or nothing for the harness image rgym passes to the agent layer (so rgym builds the layer once for each
    harness)."""
    found = sorted(p for p in PACKAGE.rglob("*") if p.is_file() and (p.name == "Dockerfile"
                                                                     or p.name.endswith(".Dockerfile")))
    assert found == sorted(DOCKERFILES.values())
    defaults = {}
    for name in DOCKERFILES:
        text = _text(name)
        froms = RE_FROM.findall(text)
        assert len(froms) == 1, name
        arg = re.fullmatch(r"\$\{(\w+)\}", froms[0][0])
        assert arg, f"{name}: FROM {froms[0][0]} names an image, not a build argument"
        before = dict(RE_ARG.findall(text[:RE_FROM.search(text).start()]))
        assert arg.group(1) in before, f"{name}: {arg.group(1)} is not declared before the FROM"
        defaults[name] = (arg.group(1), before[arg.group(1)])
    assert defaults["market"] == defaults["news"] == ("RGYM_CORE_IMAGE", images.CORE_IMAGE)
    assert defaults["agent"] == (images.HARNESS_IMAGE_ARG, "")
    assert defaults["grader"][0] == "PYTHON_IMAGE" and RE_PINNED.fullmatch(defaults["grader"][1])
    assert defaults["grader"][1].startswith("python:3.12-slim@")


def test_the_grader_starts_from_the_same_python_as_rgyms_own_graders():
    """The grader's PYTHON_IMAGE default is the one the graders rgym ships use, read from the installed rgym, so that
    when rgym moves its graders to a newer base this test names the line to change here."""
    theirs = set()
    for dockerfile in (roots.first_party() / "tasks").glob("*/*/grader/Dockerfile"):
        theirs |= {v for k, v in RE_ARG.findall(dockerfile.read_text(encoding="utf-8")) if k == "PYTHON_IMAGE"}
    assert theirs, f"the installed rgym ships no grader with a PYTHON_IMAGE default under {roots.first_party()}"
    ours = dict(RE_ARG.findall(_text("grader")))["PYTHON_IMAGE"]
    assert ours in theirs, f"tasks/trading/grader/Dockerfile: PYTHON_IMAGE={ours}; rgym's graders use {sorted(theirs)}"


def test_each_image_copies_the_licence_texts_of_every_package_pip_installs():
    """In each image, licences.py is mounted from the build folder for the one step that runs it (no COPY, so it
    stays in no layer), takes a snapshot of the installed packages before the first pip install and copies into
    /usr/share/licenses/ the texts of every package installed or changed since, after the last one: the dependencies
    no requirement names are covered too. The environments' requirements.txt and the agent layer's constraints.txt
    are mounted the same way."""
    for name in DOCKERFILES:
        text = _text(name)
        assert MOUNT.format("licences.py") in text, name
        assert not re.search(r"^(COPY|ADD)\b.*\b(licences\.py|requirements\.txt|constraints\.txt)\b", text, re.M), name
        snapshot = text.index("/tmp/licences.py --snapshot /tmp/before-pip.txt")
        since = text.index(f"/tmp/licences.py {LICENCES} --since /tmp/before-pip.txt")
        pips = [m.start() for m in RE_PIP.finditer(text)]
        assert pips and snapshot < min(pips) and since > max(pips), name
    for name in ("market", "news"):
        text = _text(name)
        assert MOUNT.format("requirements.txt") in text, name
        assert [m.group(0) for m in RE_PIP.finditer(text)] == ["pip install --no-cache-dir -r /tmp/requirements.txt &&"]


def test_the_licence_script_is_the_same_file_in_every_build_folder():
    copies = {name: (path.parent / "licences.py").read_bytes() for name, path in DOCKERFILES.items()}
    assert len(set(copies.values())) == 1, sorted(copies)


SCRIPT = [sys.executable, "-B", str(PACKAGE / "envs" / "hyperliquid-market" / "licences.py")]


def _snapshot_without_the_markets_pins(tmp_path):
    """A snapshot of this machine's own packages from which orjson and pyarrow (the market environment's two pins,
    which the tests install too) are taken out, so that only those two count as installed since."""
    snapshot = tmp_path / "before.txt"
    subprocess.run([*SCRIPT, "--snapshot", str(snapshot)], check=True, capture_output=True)
    lines = snapshot.read_text(encoding="utf-8").split()
    pins = {f"{name}=={metadata.version(name)}" for name in ("orjson", "pyarrow")}
    assert pins <= set(lines)
    snapshot.write_text("\n".join(x for x in lines if x not in pins) + "\n", encoding="utf-8")
    return snapshot


def test_the_licence_script_copies_each_packages_texts_and_names_its_version(tmp_path):
    snapshot = _snapshot_without_the_markets_pins(tmp_path)
    out = tmp_path / "licenses"
    subprocess.run([*SCRIPT, str(out), "--since", str(snapshot)], check=True, capture_output=True)
    assert sorted(p.name for p in out.iterdir()) == ["orjson", "pyarrow"]
    for name in ("orjson", "pyarrow"):
        source = (out / name / "SOURCE").read_text(encoding="utf-8")
        assert f"{metadata.version(name)}:" in source.split("\n")[0]
        texts = [p for p in (out / name).rglob("*") if p.is_file() and p.name != "SOURCE"]
        assert texts, f"{name}: no licence file copied"
        assert all(str(p.relative_to(out / name)) in source for p in texts)
        assert all(p.stat().st_mode & 0o777 == (0o755 if p.is_dir() else 0o644) for p in (out / name).rglob("*"))


def test_the_licence_script_stops_when_the_pins_leave_out_a_package_installed_since(tmp_path):
    """--pinned, on the same snapshot: a pins file that leaves out pyarrow, or pins it at another version, stops the
    copy with exit status 1 and names pyarrow alone; one that pins both at their versions lets it copy."""
    snapshot = _snapshot_without_the_markets_pins(tmp_path)
    versions = {name: metadata.version(name) for name in ("orjson", "pyarrow")}
    out, pins = tmp_path / "licenses", tmp_path / "constraints.txt"
    run = [*SCRIPT, str(out), "--since", str(snapshot), "--pinned", str(pins)]
    for other in ("", "pyarrow==0.0.1\n"):
        pins.write_text(f"# made up\norjson=={versions['orjson']}  # a comment\n{other}", encoding="utf-8")
        r = subprocess.run(run, capture_output=True, text=True)
        assert r.returncode == 1 and f"pyarrow {versions['pyarrow']}" in r.stderr, r
        assert f"orjson {versions['orjson']}" not in r.stderr and not out.exists(), r.stderr
    pins.write_text("".join(f"{name}=={v}\n" for name, v in versions.items()), encoding="utf-8")
    subprocess.run(run, check=True, capture_output=True)
    assert sorted(p.name for p in out.iterdir()) == ["orjson", "pyarrow"]
