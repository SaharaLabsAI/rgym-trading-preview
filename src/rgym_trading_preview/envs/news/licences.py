"""Copy the licence texts of the Python distributions an image build installs into DEST/<name>/, with a SOURCE file
each: what this repository's image builds run to fill /usr/share/licenses/. A build takes a snapshot before its first
pip install and copies after its last one, so every distribution pip added or changed is covered, the dependencies
that no requirement names included.

    python3 -B licences.py --snapshot FILE       write every installed distribution, NAME==VERSION, one per line
    python3 -B licences.py DEST --since FILE     copy every distribution installed or changed since that snapshot
    python3 -B licences.py DEST --since FILE --pinned PINS
                                                 the same, once PINS is found to pin each of them at its version

A distribution's texts are the files its .dist-info folder carries: everything under licenses/ (where current wheels
put the files their metadata lists as License-File), the files at its top whose names start LICENSE, LICENCE,
COPYING, NOTICE, AUTHORS or COPYRIGHT, and any other file its metadata lists as License-File. A software bill of
materials under sboms/ (it names the code compiled into a binary wheel) is copied too. SOURCE names the distribution,
its version, the installer, the licence its metadata states and the files copied, or says that it carries none.

With --pinned PINS, a constraints or requirements file, it first checks that PINS has a NAME==VERSION line for every
distribution installed or changed since the snapshot, at the version installed. If one is missing or differs, it
names them and stops with exit status 1, copying nothing. A build that installs with such a file then fails when the
file has fallen behind its pins, instead of installing whatever version is newest on the day it runs.

Standard library only. The same file sits in the build folder of each of this repository's images (the two
environments, the task's agent layer and its grader), which mount it for the one step that runs it; a unit test
keeps the copies equal.
"""
from __future__ import annotations

import argparse
import importlib.metadata as md
import re
import shutil
import sys
from pathlib import Path

TOP = re.compile(r"(?i)(licen[cs]e|copying|notice|authors|copyright)")
PIN = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*==\s*([^=\s;#][^\s;#]*)")


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def installed() -> dict[str, md.Distribution]:
    """Canonical name -> distribution: the first of each name on the import path, the one Python imports."""
    out: dict[str, md.Distribution] = {}
    for dist in md.distributions():
        name = dist.metadata["Name"]
        if name and canonical(name) not in out:
            out[canonical(name)] = dist
    return out


def pinned(path: Path) -> dict[str, str]:
    """Canonical name -> version, from the NAME==VERSION lines of a constraints or requirements file. Its other
    lines pin no exact version and are passed over."""
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        m = PIN.match(line.split("#", 1)[0])
        if m:
            out[canonical(m.group(1))] = m.group(2)
    return out


def licence_of(meta) -> str:
    """The licence a distribution's metadata states: License-Expression, else a one-line License, else the licence
    classifiers."""
    if meta.get("License-Expression"):
        return meta["License-Expression"]
    text = (meta.get("License") or "").strip()
    if text and "\n" not in text and len(text) <= 100:
        return text
    found = [c.split(" :: ")[-1] for c in meta.get_all("Classifier") or [] if c.startswith("License ::")]
    return "; ".join(found) or "not stated"


def texts(dist: md.Distribution) -> list[tuple[md.PackagePath, str]]:
    """Each licence text or bill of materials in the distribution's .dist-info folder: (its path as installed, its
    name in the licence folder)."""
    listed = set(dist.metadata.get_all("License-File") or [])
    out = []
    for path in dist.files or []:
        parts = path.parts
        if len(parts) < 2 or not parts[0].endswith(".dist-info"):
            continue
        inner = "/".join(parts[1:])
        if parts[1] == "licenses" and len(parts) > 2:
            out.append((path, "/".join(parts[2:])))
        elif parts[1] == "sboms" or (len(parts) == 2 and TOP.match(parts[1])) or inner in listed:
            out.append((path, inner))
    return sorted(out, key=lambda pair: pair[1])


def copy(dist: md.Distribution, dest: Path) -> list[str]:
    """Write DEST/<name>/: the distribution's texts and its SOURCE. Returns the names of the texts copied."""
    folder = dest / canonical(dist.metadata["Name"])
    copied = []
    for path, rel in [(None, "SOURCE"), *texts(dist)]:
        out = folder / rel
        for d in reversed([p for p in out.parents if dest in p.parents]):     # the folders under DEST
            d.mkdir(exist_ok=True)
            d.chmod(0o755)
        if path is not None:
            shutil.copyfile(dist.locate_file(path), out)
            out.chmod(0o644)
            copied.append(rel)
    installer = (dist.read_text("INSTALLER") or "").strip() or "an installer that left no record of itself"
    info = next((p.parts[0] for p in dist.files or [] if p.parts[0].endswith(".dist-info")), "its .dist-info")
    lines = [f"{dist.metadata['Name']} {dist.version}: a Python distribution, installed unmodified by {installer} from",
             f"the package index into {dist.locate_file('')}.",
             f"Licence, as its metadata states: {licence_of(dist.metadata)}.",
             f"Copied from its {info} folder: {', '.join(copied)}." if copied else
             f"Its {info} folder holds no licence file, so none is here."]
    (folder / "SOURCE").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (folder / "SOURCE").chmod(0o644)
    return copied


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Copy the licence texts of the Python distributions installed since a "
                                             "snapshot into DEST/<name>/.")
    ap.add_argument("dest", nargs="?", type=Path, help="the licence folder, /usr/share/licenses in an image")
    ap.add_argument("--since", type=Path, metavar="FILE", help="copy every distribution not in this snapshot")
    ap.add_argument("--snapshot", type=Path, metavar="FILE",
                    help="write the installed distributions to FILE and copy nothing")
    ap.add_argument("--pinned", type=Path, metavar="PINS",
                    help="with --since: copy nothing and fail unless PINS pins each of those distributions at the "
                         "version installed")
    a = ap.parse_args(argv)
    if a.snapshot is not None and (a.dest is not None or a.since is not None or a.pinned is not None):
        ap.error("--snapshot takes neither DEST, --since nor --pinned")
    if a.snapshot is None and (a.dest is None or a.since is None):
        ap.error("give --snapshot FILE, or DEST with --since FILE")
    found = installed()
    if a.snapshot:
        a.snapshot.write_text("".join(f"{n}=={d.version}\n" for n, d in sorted(found.items())), encoding="utf-8")
        return 0
    before = set(a.since.read_text(encoding="utf-8").split())
    names = [n for n, d in sorted(found.items()) if f"{n}=={d.version}" not in before]
    if a.pinned is not None:
        pins = pinned(a.pinned)
        off = [f"{n} {found[n].version} ({'pinned at ' + pins[n] if n in pins else 'not pinned'})"
               for n in names if pins.get(n) != found[n].version]
        if off:
            print(f"licences: {a.pinned} does not pin these distributions, installed or changed since the snapshot, "
                  f"at the version installed: {'; '.join(off)}", file=sys.stderr)
            return 1
    if not names:
        print("licences: no distribution was installed or changed since the snapshot")
    if not a.dest.is_dir():
        a.dest.mkdir(parents=True)
        a.dest.chmod(0o755)
    for name in names:
        copied = copy(found[name], a.dest)
        print(f"licences: {name} {found[name].version}: {', '.join(copied) or 'no licence file in its package'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
