# Contributing

Bug reports and questions are welcome as [issues](https://github.com/SaharaLabsAI/rgym-trading-preview/issues). For a
problem with a run, include the output of `rgym doctor` and the command you ran. Never include an API key.

## Unit tests

They need no Docker, no network and no data. In a clone, with ReLiveGym installed:

```
pip install -e ".[test]"
pytest
```

## Install test

It builds the package's wheel, installs it beside ReLiveGym in a new virtual environment, and checks the installed
files:

```
RGYM_SOURCE=<path or URL of the ReLiveGym to install> pytest -m install tests/install
```

## Stack tests

They start real runs in Docker on made-up data, with no model and no key. They need Linux on arm64 or amd64 and the
images of the ready-made strategy:

```
rgym build --task trading/trading --harness command
pytest -m docker tests/stack
```

One of them, `tests/stack/test_article_probe.py`, uses the published news data and the Internet Archive. It is skipped
when that data is not on the machine.

## Rules for texts

The public pages publish no strategy's return, in any unit. `tests/unit/package/test_public_text.py` checks this.
