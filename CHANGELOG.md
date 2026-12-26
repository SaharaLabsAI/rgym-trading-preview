# Changelog

Newest version first. This is a preview: any version may change file formats, names and commands.

## 0.1.0

The first preview. It is installed from the `main` branch of this repository (see README.md, "Install") and works with
rgym `>=0.1.1,<0.2.0`.

- **Environments:** `trading/hyperliquid-market` (Hyperliquid's info API answered from recorded data, a paper
  exchange, a data lake) and `trading/news` (BWEnews and the GDELT Project's article list, with article text from
  the Internet Archive).
- **Task:** `trading/trading`, a paper account of 50,000 USDC on Hyperliquid's perpetuals, with its grader and eleven
  variants: one week from 2026-04-27, the default, and the months 2026-01 to 2026-10. A run config may set any other
  window from 2026-01-01T00:00:00Z to 2026-11-15T00:00:00Z.
- **Run configs:** `slow-blend-program`, the baseline as a hand-written program, the default run, which needs no
  model; `slow-blend-builder`, a Codex agent that writes the same program from two skill notes.
- **Data:** three public Hugging Face dataset repositories, downloaded without an account.
  - `SaharaAI-ML/rgym-hyperliquid`: the recorded market for windows in 2026, and the data lake, whose history starts
    in May 2023.
  - `SaharaAI-ML/rgym-news-gdelt` and `SaharaAI-ML/rgym-news-bwenews`: news from 2026-01-01.
- **Licence:** Apache-2.0 for the code. The data keeps its sources' terms, given on the dataset cards.
