# rgym-trading-preview

![Trading environment: take a trading agent through the same months of market, again and again](docs/images/trading.png)

This package is an environment for long-lived trading agents: agents that look after an account for weeks or months and
decide for themselves when to act. It takes an agent through past months of the Hyperliquid exchange, with a paper
account of 50,000 USDC. Its orders fill against the recorded market, and the account is graded at the end.

One good month says little about a trading agent. Here you can run the same month many times, compare agents on it,
and read each decision they made. We use it at Sahara AI to test and improve [Sorin](https://heysorin.ai), our DeFi
copilot.

It is built on [ReLiveGym](https://github.com/SaharaLabsAI/ReLiveGym), our open-source framework for evaluating and
training long-lived agents. ReLiveGym's **virtualized time** skips the time the agent spends waiting, so a week of
trading can finish in minutes. With **point-in-time data**, the agent sees the order books, trades, funding rates and
crypto news as they stood at its current time, and nothing from later.

## Install

You need Docker (Engine 28 or later), Python 3.12 or later and git, on Linux or on a Mac with Docker Desktop.

```
pip install "rgym[hf] @ git+https://github.com/SaharaLabsAI/ReLiveGym"
pip install --no-compile "git+https://github.com/SaharaLabsAI/rgym-trading-preview"
rgym doctor
```

`rgym doctor` checks that your machine is ready.

## Quickstart

### 1. Run a ready-made strategy for a week

This needs no API key.

```
rgym build --task trading/trading --harness command
rgym run trading/trading --name first-week
```

The first line builds the Docker images. The second runs a simple program, the slow blend, on the week from 27 April
2026: it picks its positions once a week from recent price trends and holds them. Before the run starts, ReLiveGym
lists the market data it needs and asks before it downloads anything. Later runs use the same copy.

At the end, ReLiveGym prints the account's return over the week. To see the run in your browser, with each request and
answer:

```
rgym watch first-week
```

### 2. Let Codex build that strategy

```
export OPENAI_API_KEY=<your key>
rgym build --task trading/trading --harness codex
rgym run trading/trading --config slow-blend-builder --name builder-week
```

Here the agent gets the same strategy as a written description, without any code. It writes the program, tests it, puts
it on a schedule and then stops. From there the program trades alone, and the agent is woken only if something
breaks. In our run on this week, the whole job took 15 minutes and cost $0.58 in model calls.

[The slow-blend builder](docs/slow-blend-builder.md) follows that run from start to end, and shows how to check the
program the agent wrote.

### 3. Bring your own agent

An agent of your own needs two files: a short config, and an instruction that says what its job is.
[Your own agent](docs/your-own-agent.md) gives a complete example that you can copy and change.

## What the agent sees

| service | what it gives the agent |
|---|---|
| exchange data | prices, order books, funding rates and candles, through the same API that Hyperliquid offers |
| paper exchange | the agent's account: market, limit and trigger orders, leverage, fills and funding payments |
| market history | trades, candles and funding rates back to 2023, for research and backtests |
| news | crypto headlines from the BWEnews channel; optionally, headlines from news sites worldwide |

Every service answers as of the agent's current time. The agent has no other internet access apart from its model.

## Choose the period

The default is one week. A whole month from January to October 2026 is one flag away:

```
rgym run trading/trading --variant 2026-05
```

You can also set any other start and end between 1 January and 15 November 2026 ([Reference](docs/reference.md#periods)).

The ready-made strategy was chosen with data up to the end of May 2026, so judge it on June 2026 or later.

## Documentation

| page | what it helps you do |
|---|---|
| [The slow-blend builder](docs/slow-blend-builder.md) | see how an agent builds, tests and runs a trading program by itself |
| [Your own agent](docs/your-own-agent.md) | write an agent and compare its runs |
| [Data](docs/data.md) | see what is recorded, from when, and where it comes from |
| [Reference](docs/reference.md) | look up periods, account rules, limits and grading |

## This is a preview

File formats, names and commands may change between versions. The recorded data ends on 15 November 2026. The economic
calendar is not in this preview yet.

This is a research tool. A result on a paper account is not a prediction of real trading, and nothing here is
financial advice.

## Licence

The code is licensed under the [Apache License 2.0](LICENSE). The data keeps the terms of its sources, which
[Data](docs/data.md#sources-and-terms) and [NOTICE](NOTICE) list. It includes order books and fills from Hydromancer
Reservoir, under CC BY 4.0. To contribute or run the tests, see [Contributing](CONTRIBUTING.md).
