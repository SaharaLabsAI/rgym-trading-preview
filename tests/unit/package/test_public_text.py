"""Rules every file of the repository keeps, checked over the whole tree, compressed fixtures included.

- **No figure with a percent sign in the public texts** (every README.md, CHANGELOG.md, CONTRIBUTING.md, NOTICE,
  the guides under docs/ and the dataset cards): no return of any strategy is published, in any unit. Four phrases
  state the rules of the account and of the baseline and are allowed as whole phrases; a bare number with a percent
  sign is not.
- **Exactly five host names** of the form `<name>.internal`: the services an agent reaches inside a run.
- **Nothing of a maintainer's machine:** no home folder path and no access token.

Before each release the maintainers also scan the tree for names that must not be published; that list is not part
of this repository.
"""
import re

import pytest

from repo_files import files, text_of

PUBLIC = re.compile(r"(^|/)(README\.md|CHANGELOG\.md|CONTRIBUTING\.md|NOTICE)$|(^|/)datasets/cards/|^docs/.*\.md$")
ALLOWED_PHRASES = (
    "expected volatility of 10 % a year",       # the baseline's volatility target
    "taker fee of 0.045 %",                     # the paper account's fees
    "maker fee of 0.015 %",
    "up to 10 % from the mark",                 # how far a market order may reach
)
HOSTS = {"proxy-hyperliquid.internal", "proxy-papertrade.internal", "proxy-datalake.internal", "proxy-news.internal",
         "proxy-usage.internal"}
RE_HOST = re.compile(r"\b[a-z0-9][a-z0-9-]*\.internal\b")
MACHINE = {
    "a home folder": re.compile(r"/Users/[A-Za-z]|/home/(?!agent\b)[a-z]|~/(?:Documents|Desktop|Downloads)\b"),
    "an access token": re.compile(r"\b(?:hf_[A-Za-z0-9]{30,}|sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{30,})"),
}


@pytest.fixture(scope="module")
def tree():
    found = {str(p): text_of(p) for p in files()}
    assert len(found) > 100 and "README.md" in found
    return found


def test_the_public_texts_hold_no_percent_figure_beyond_the_allowed_phrases(tree):
    public = {p: t for p, t in tree.items() if PUBLIC.search(p)}
    assert "README.md" in public and any("datasets/cards/" in p for p in public)
    hits = []
    for path, text in public.items():
        for n, line in enumerate(text.splitlines(), 1):
            for phrase in ALLOWED_PHRASES:
                line = line.replace(phrase, "")
            if "%" in line:
                hits.append(f"{path}:{n}: {line.strip()}")
    assert not hits, "\n".join(hits)


def test_exactly_the_five_service_hosts_are_named(tree):
    named = {h for text in tree.values() for h in RE_HOST.findall(text)}
    assert named == HOSTS


def test_nothing_of_a_maintainers_machine_is_in_the_tree(tree):
    hits = [f"{path}: {what}: {m.group(0)}" for path, text in tree.items() for what, rx in MACHINE.items()
            for m in rx.finditer(path + "\n" + text)]
    assert not hits, "\n".join(hits)
