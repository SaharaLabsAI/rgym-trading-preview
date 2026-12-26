---
license: other
license_name: see-card
pretty_name: "rgym: BWEnews channel posts from 2026-01-01"
viewer: false
tags:
- news
- finance
- rgym
---

# rgym: BWEnews channel posts from 2026-01-01

The posts of the Telegram channel BWEnews, a crypto headline feed, prepared for the trading world of
[rgym](https://github.com/SaharaLabsAI/ReLiveGym). rgym runs an agent through a past window as if it were live; the
trading world is the package [rgym-trading-preview](https://github.com/SaharaLabsAI/rgym-trading-preview), whose news
service shows a post from its Telegram time on, never before.

The posts run from 2026-01-01 to 2026-11-15 (UTC, by Telegram time).

rgym fetches this repository by itself; there is no need to download it by hand, and no Hugging Face account is
needed.

## What is here

| folder | what it holds |
|---|---|
| `channels/bwenews.jsonl` | one JSON object per post |
| `channels/README.txt` | the span, the counts, the rules for what is kept and left out, the Telegram ids missing inside the span |
| `manifests/` | the manifest: every file with its size and sha256 |

**Data set:** `news-bwenews-20260101-20261115-v1` (809 items, the first at 2026-01-01T00:00:34Z and the last at
2026-11-13T04:46:43Z), with `manifests/<name>.rgym-artifact.json`.

Fields of a line: `id`, `source`, `seen_at`, `title`, `summary`, `text`, `url`, `links`, `domain`, `outlet`, `lang`,
`seen_ns`. `seen_ns` and `seen_at` are Telegram's server time of the post (nanoseconds since the Unix epoch, and
the same time as text). Dates written inside a post's text are not that time.

**What a line is.** Each item is the post as it read when our fetch first saw it on the channel's public preview
page. Posts that Telegram labels as edited are left out, because their first wording is not known. Posts deleted
before the fetch are not in the data.

## Source and terms

Source: the Telegram channel BWEnews, read from its public preview pages, https://t.me/s/BWEnews .

Telegram's terms apply to data taken from its platform, including its terms on the use of such data for AI:
https://telegram.org/tos/content-licensing and https://core.telegram.org/api/terms . BWEnews' own terms of service
(2024-11-15) have no clause on reuse: they neither grant nor restrict it.

## Checking a download

Every file's sha256 is in the manifest under `manifests/`. rgym pins a commit of this repository and checks each
file it fetches against the manifest.
