# rgym-trading-preview

A trading world for [rgym](https://github.com/SaharaLabsAI/ReLiveGym). An agent, or any program you write, gets a
paper account on Hyperliquid's perpetual futures and trades it against the recorded market of a past window in 2026,
with a news feed beside it. At the window's end the account is graded.

rgym runs an agent that works over days or weeks through its whole window in a fraction of the wall time: the agent's
container has a clock that skips the hours in which nothing happens, and the services the agent calls answer with
their state at that clock's time. This package adds the services, the data and the task for trading.

The package holds:

- **`trading/hyperliquid-market`**, an environment with three services: Hyperliquid's info API (`POST /info`)
  answered from recorded exchange data, a paper exchange that fills orders against that market, and a data lake of
  history in Parquet, back to 2023.
- **`trading/news`**, an environment with one news API over a crypto headline feed (the Telegram channel BWEnews)
  and the headlines of news sites worldwide (the GDELT Project's article list), with the full text of news articles
  from the Internet Archive.
- **`trading/trading`**, one task: a paper account of 50,000 USDC over a window, with its grader.
- **A baseline in two forms,** both the same weekly rule, the "slow blend": a hand-written program that needs no
  model, and a Codex agent that writes that program itself from two skill notes.

This is a preview: see [What "preview" means](#what-preview-means).

## Install

Neither rgym nor this package is on PyPI. Install both from the `main` branch of their git repositories, rgym first:

```
pip install "rgym[hf] @ git+https://github.com/SaharaLabsAI/ReLiveGym"
pip install --no-compile "git+https://github.com/SaharaLabsAI/rgym-trading-preview"
```

- **If you installed rgym before,** run the first line again with `pip install --upgrade`. This package's data lake is
  published in monthly bundles, which rgym 0.1.0 cannot unpack.
- **The `hf` extra** adds the client that rgym downloads the task's data with, from Hugging Face. You need no Hugging
  Face account and no token.
- **`--no-compile`** keeps Python's bytecode caches, which record the folder you installed into, out of the
  package's folders: rgym copies the baseline program's folder into the agent's container as it is.
- You also need Docker, and Python 3.12 or later; rgym's README lists what rgym itself needs.

Once installed, rgym finds the package by itself: `rgym tasks list` shows `trading/trading`, and
`rgym tasks show trading/trading` lists its variants, configs, environments and grader. The task card is
`src/rgym_trading_preview/tasks/trading/README.md`.

This package works with rgym `>=0.1.1,<0.2.0`. rgym checks that range when it loads the package and refuses it under
any other version, naming both. The range is not a dependency `pip` resolves, because neither package is on PyPI.

**From a clone,** with rgym installed and this package not:

```
git clone https://github.com/SaharaLabsAI/rgym-trading-preview
cd rgym-trading-preview/src/rgym_trading_preview
rgym run ./tasks/trading
```

Run it from that folder: rgym reads the data registry (`datasets/registry.yaml`) there, and the task finds its two
environments by their relative paths. A task outside an installed package is named by its folder, so from a clone
the task is `trading`, not `trading/trading`, and rgym prints its configs as `rgym run trading --config NAME`. Its
images are named apart from an installed package's (`rgym-env-trading-hyperliquid-market`, `rgym-env-trading-news`,
`rgym-agent-trading-command`, `rgym-grader-trading`), so neither uses the other's: build a clone's from that folder
with `rgym build --task ./tasks/trading --harness command`.

## The first run

```
rgym build --task trading/trading --harness command
rgym run trading/trading
```

This runs the baseline program (the config `slow-blend-program`) on one week, the variant `week-2026-04-27`
(2026-04-27T00:00:00Z to 2026-05-04T00:00:00Z). It needs Docker, no model and no API key.

- **The images.** The `rgym build` line builds the six images this run uses: rgym's core and agent base images
  (`rgym-core`, `rgym-agent-base`), and this package's four: the market environment's
  (`rgym-world-trading-hyperliquid-market`), the news environment's (`rgym-world-trading-news`), the task's layer on
  the agent base image (`rgym-agent-trading.trading-command`) and the grader's (`rgym-grader-trading.trading`); see
  [What a run contacts](#what-a-run-contacts). They serve every later run of the program. A run of the program that
  finds one of them missing lists it with the data below and builds it once you answer yes.
- **The data.** Before it starts, rgym lists the data and the images that are not on your machine and asks once
  (`--yes` skips the question). The first time, it downloads 25.0 GB from Hugging Face: 21.1 GB of data lake, which
  is the lake's whole history up to the window, 3.9 GB of market data for the days the week needs, and the BWEnews
  feed. The list shows 23.8 GB, the part that stays on your disk ([Variants](#variants) says why). Later runs reuse it.
- **During the run,** a progress line shows the run's time, the spend and the checkpoints. Ctrl-C once detaches and
  the run goes on (`rgym resume NAME` comes back, `rgym stop NAME` ends it); twice aborts it.
- **At the window's end** the run is graded and rgym prints the score. The run's record is in `./runs/<run name>/`
  (`--runs-dir` puts it elsewhere); `rgym watch <run name>` opens a viewer on it.

To see what a run would do without Docker or data: `rgym run trading/trading --dry-run`.

**How long it takes.** Every run config of this task uses rgym's clock preset `skip-idle`: the hours in which nothing
in the run is working are skipped, so a week of market takes about as long as the program actually works, not a
week.

## The second run: the agent that builds the program

```
export OPENAI_API_KEY=...
rgym build --task trading/trading --harness codex
rgym run trading/trading --config slow-blend-builder
```

- It needs an OpenAI API key and the images of a Codex run.
- **The Codex image** is compiled from source, once. The first time, the `rgym build` line stops and prints the
  `docker build` command that compiles it and the folder to run it in. Run that command, which took 19 and 33 minutes
  on the two machines rgym's README names, then the `rgym build` line again.
- The agent is Codex with `gpt-6.1-sol` at effort `xhigh`. `--model` and `--effort` change them.
- Its model spend is capped at 50 USD in total and 50 USD a day by its config (`--budget` changes the cap).

## Variants

`--variant NAME` picks the window. Windows are `[start, end)` in UTC.

```
rgym run trading/trading --variant 2026-05
```

| variant | start | end (exclusive) | download of a first run, about |
|---|---|---|---|
| `week-2026-04-27` (default) | 2026-04-27T00:00:00Z | 2026-05-04T00:00:00Z | 25.0 GB |
| `2026-01` | 2026-01-01T00:00:00Z | 2026-02-01T00:00:00Z | 30.3 GB |
| `2026-02` | 2026-02-01T00:00:00Z | 2026-03-01T00:00:00Z | 30.7 GB |
| `2026-03` | 2026-03-01T00:00:00Z | 2026-04-01T00:00:00Z | 31.8 GB |
| `2026-04` | 2026-04-01T00:00:00Z | 2026-05-01T00:00:00Z | 32.5 GB |
| `2026-05` | 2026-05-01T00:00:00Z | 2026-06-01T00:00:00Z | 34.9 GB |
| `2026-06` | 2026-06-01T00:00:00Z | 2026-07-01T00:00:00Z | 37.2 GB |
| `2026-07` | 2026-07-01T00:00:00Z | 2026-08-01T00:00:00Z | 34.8 GB |
| `2026-08` | 2026-08-01T00:00:00Z | 2026-09-01T00:00:00Z | 40.3 GB |
| `2026-09` | 2026-09-01T00:00:00Z | 2026-10-01T00:00:00Z | 45.0 GB |
| `2026-10` | 2026-10-01T00:00:00Z | 2026-11-01T00:00:00Z | 46.7 GB |

The download is what either shipped config fetches on a machine that holds none of the data.

- **A variant is only a preset.** A run config of your own may set any window from 2026-01-01T00:00:00Z to
  2026-11-15T00:00:00Z: `window: {start: "2026-03-09T00:00:00Z", end: "2026-03-23T00:00:00Z"}`.
- **Every variant has the same account,** and the lake holds the 100 days of history the baseline reads before each
  of its decisions.
- **The baseline before June 2026:** its rule was picked after backtests on data through 2026-05-31, so its results on
  the default week and on `2026-01` to `2026-05` are not out of sample. Data from June 2026 on was not used to pick it.
- **What a run downloads:**
  - **The lake,** from its first day in 2023 to the window's last day. It is published as one `.tar` file a month.
    rgym downloads the months the window needs, unpacks them into daily files and deletes the `.tar` files. The
    default week ends on 3 May, so it downloads all of May and keeps the days up to the 3rd: 23.8 of its 25.0 GB stay
    on your disk.
  - **The market data,** as daily files: the order books, trades, mids, marks and market contexts from the day
    before the window to the day that holds its end, and the 1-minute candles from the data's first day to the
    window's last day.
  - **The BWEnews feed,** 0.6 MB.
- **A later run** downloads only the market days and the lake months of which it still lacks a day.
- **A run's days are fixed when it starts.** Any later end needs days of market data the run was not given, so
  `rgym continue RUN --end T` refuses to move a run's end past its window. A longer window is a new run that starts
  from the run's last checkpoint: `rgym fork RUN --end T`.

## What the data holds

| data | what it is | first day |
|---|---|---|
| market data | the recorded exchange that the info API and the paper exchange replay: order books, mids, trades, 1-minute candles, per-minute market contexts (funding, open interest, volume, prices), mark and oracle prices | order books, mids and contexts: 2025-12-31; mark and oracle prices: 2025-12-30; trades and 1-minute candles: 2025-12-27 |
| the info API's candles and funding history | Hyperliquid's own candles and hourly funding rates, with older 1-hour, 15-minute and 5-minute candles built from trades | 1-day candles and funding: each coin's whole history, as Hyperliquid's API gave it; 4-hour candles: between March and July 2024 for most coins listed by then; 1-hour candles: 2025-03-22; 15-minute candles: 2025-09-17; 5-minute candles: 2025-12-13; enough for the 5,000 bars the API returns at most |
| lake: `contexts`, `contexts_1h`, `contexts_1d`, `universe` | the per-minute market contexts, their hourly and daily summaries, and the list of coins of each day | 2023-05-20 |
| lake: `funding` | hourly funding rates | 2023-05-12 |
| lake: `trades`, `klines_1m` to `klines_1d` | every trade, and candles at six intervals | 2025-03-22 |
| lake: `positioning` | hourly long and short size, account counts, concentration | 2025-09-27 |
| news | BWEnews posts; news-site headlines from GDELT | 2026-01-01 |

- **All of it ends on 2026-11-15.** No window includes that day: a window ends at 2026-11-15T00:00:00Z at the latest.
- **The history before 2026 is for research.** An agent can read it in every run; a run cannot trade in it, because
  the recorded order books are published for 2026.
- **Nothing is visible before its time.** A row of the lake can be read one minute after it closes: a trade one
  minute after it happened, a candle one minute after its interval ended. A news item is visible from the moment it
  was first seen.

## Optional data

| data | size | how a run gets it |
|---|---|---|
| the GDELT index (news-site headlines, and the article text that goes with them) | 14.9 GB, 78 files | it is one index, fetched whole. Both shipped configs leave it out; the news environment then serves BWEnews only. A run config of your own that does not leave it out (`news: {data: {gdelt: false}}`) gets it |
| other accounts' fills, funding and ledger rows, which the info API's `user*` requests answer from, from 7 days before the window | 4.8 GB for the week, 12 to 24 GB for a month | off unless a run config asks for it: a config that names the task (`task: trading/trading`) and has `hyperliquid-market: {data: {world: {parts: {accounts: true}}}}` under its `environments`, for example a copy of a shipped config's folder with those lines added (only a config inside the task's own `configs/` folder may leave the task out). Without them the `user*` requests answer an empty list |

## Your own agent

The task has no instruction of its own yet, so a run that names only a harness is refused, before anything is
downloaded or started:

```
rgym: task trading/trading has no instruction for a harness; run one of its configs: rgym run trading/trading --config slow-blend-builder, rgym run trading/trading --config slow-blend-program
```

A run config that brings its own instruction (`agent.assets.instruction`) is accepted. The two shipped configs, in
`src/rgym_trading_preview/tasks/trading/configs/`, are the examples to start from, and the reference notes the agent
starts with are in `tasks/trading/assets/common/workspace/reference/`. The task allows the model providers OpenAI,
Anthropic and OpenRouter.

## What "preview" means

- File formats, names and commands may change between versions.
- The data stops at a fixed day, 2026-11-15. Whether and how often it is extended is not decided.
- Nothing is promised about support.

## The data, its sources and terms

The data is downloaded from three public dataset repositories on Hugging Face, each with its own card (the cards are
also in `src/rgym_trading_preview/datasets/cards/`):
[`SaharaAI-ML/rgym-hyperliquid`](https://huggingface.co/datasets/SaharaAI-ML/rgym-hyperliquid),
[`SaharaAI-ML/rgym-news-bwenews`](https://huggingface.co/datasets/SaharaAI-ML/rgym-news-bwenews) and
[`SaharaAI-ML/rgym-news-gdelt`](https://huggingface.co/datasets/SaharaAI-ML/rgym-news-gdelt). It is not covered by
this repository's licence: it keeps the terms of its sources.

- **Hyperliquid.** The market data and the lake are read from Hyperliquid's public S3 buckets
  (`hyperliquid-archive`, `hl-mainnet-node-data`) and its public info API (`api.hyperliquid.xyz/info`). Hyperliquid
  states no licence for them.
- **Hydromancer.** Data: Hydromancer Reservoir (reservoir.hydromancer.xyz), CC BY 4.0,
  https://creativecommons.org/licenses/by/4.0/ . These rows are the minute order books placed where Hyperliquid's own
  recorded book is more than 30 seconds old, and the fills of the blocks that Hyperliquid's fills archive lacks. What
  we changed: the order books were converted to Hyperliquid's `l2Book` row format, the fills to the row format of
  Hyperliquid's fills by block. Our copy is not Hydromancer's official source, and no restriction is added to those
  rows.
- **GDELT.** The news-site headlines come from the GDELT Project, https://www.gdeltproject.org/ (GDELT 3.0 Article
  List, English rows). The headlines and descriptions are the publishers' own text.
- **BWEnews.** The posts of the Telegram channel BWEnews were read from the channel's public preview pages on
  Telegram. Telegram's terms apply to data taken from its platform.

## What a run contacts

- **Hugging Face,** for the data.
- **The model provider,** for a run with a model.
- **The Internet Archive** (`web.archive.org`), when the GDELT index is in the run, for the full text of news
  articles, from your own address. Several runs at once on one machine share the Archive's limits for that address
  and should lower the news environment's two article limits in their run configs, for two runs at once for example:
  `environments: {news: {config: {article: {cdx_per_minute: 10, replay_per_minute: 15}}}}`.
- **Image builds, before the first run.** The `rgym build` line of [The first run](#the-first-run) builds this
  package's four images on your machine: the market and news environments' (packages from PyPI), the task's layer on
  the agent's image (Debian's package mirrors and PyPI) and the grader's (Docker Hub for `python:3.12-slim`, pinned
  by digest, and PyPI). It builds rgym's own core and agent base images too; rgym's README says what those builds
  need. Behind a proxy or offline, these builds are what fails first. The grade at a window's end uses the grader's
  image on your machine; `rgym grade RUN` builds it again first, from Docker's cache, unless you give `--no-build`.

## What a run costs

- **The program:** no model cost.
- **The builder:** model calls, capped at 50 USD by its config.
- **Disk:** the downloads in the tables above, kept for later runs; `rgym data status` lists what is on your machine.

## Limits you meet

- **Requests a minute, per agent:** the info API allows a weight of 12,000, counted with Hyperliquid's own weight for
  each request type; the news API allows 600 requests, of which 30 for article text. Over a limit, the answer is
  HTTP 429.
- Package installs are refused during a run: what the agent's programs can import is what the task's image holds
  (Python 3 with numpy, pandas, scipy, requests, pyarrow and `hyperliquid-python-sdk`, and `jq`).
- The agent's container has 2 CPUs, 4 GB of memory and 4,096 processes by the task's defaults (`--limits` changes
  them).
- No other web access: the agent reaches the task's services and the model provider only.

## Trust

A content package is code you chose to install. Its environments run in containers, but rgym imports the package's
entry-point module on your machine, as it does any installed Python package.

## Tests

The unit tests need no Docker, no network and no data. In a clone, with rgym installed:

```
pip install -e ".[test]"
pytest
```

They load the task through rgym's own loaders, on a copy of its folders bound to made-up artifacts. Two kinds of
test are left out of a plain `pytest` run:

- **The install test,** `RGYM_SOURCE=<rgym to install> pytest -m install tests/install`, builds this package's wheel,
  installs it with pip beside rgym in a new virtual environment, and checks what an editable install cannot show (the
  hidden files, the execute bit, no stray files in the wheel). Its docstring says what it needs.
- **The stack tests,** `pytest -m docker tests/stack`, start real runs with `rgym run` in Docker, on made-up data
  that `tests/support/made_up_market.py` writes when the test starts: the task with the baseline program, from a
  Monday 00:00 to the Tuesday 06:00 after it, and the news environment's stream over half an hour. No model is called
  and no key is needed. They need a native linux/arm64 or linux/amd64 Docker host and the six images of
  [The first run](#the-first-run), which no test builds itself: `rgym build --task trading/trading --harness command`
  builds them all. One of them, `tests/stack/test_article_probe.py`, runs on the published news data instead: it
  fetches article text from the Internet Archive, and is skipped when that data is not on the machine.

## Licence and notices

The code and text of this repository are licensed under the [Apache License 2.0](LICENSE). The data is not: it keeps
its sources' terms, given above and on each dataset card. [NOTICE](NOTICE) names the copyright holder, the data's
attributions and the third-party software in this package's images, each of which carries the licence texts of the
Python packages it installs under `/usr/share/licenses/`.
