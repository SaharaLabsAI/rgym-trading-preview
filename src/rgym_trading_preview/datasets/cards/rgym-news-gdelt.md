---
license: other
license_name: gdelt-terms-see-card
pretty_name: "rgym: GDELT article list index from 2026-01-01"
viewer: false
tags:
- news
- text-retrieval
- gdelt
- rgym
---

# rgym: GDELT article list index from 2026-01-01

A full-text index of news headlines from the GDELT Project's Article List, prepared for the trading world of
[rgym](https://github.com/SaharaLabsAI/ReLiveGym). rgym runs an agent through a past window as if it were live; the
trading world is the package [rgym-trading-preview](https://github.com/SaharaLabsAI/rgym-trading-preview), whose news
service answers a search with the articles that had been listed by the time of the question.

The articles are those first listed from 2026-01-01 to 2026-11-15 (UTC).

rgym fetches this repository by itself; there is no need to download it by hand, and no Hugging Face account is
needed.

## What is here

| folder | what it holds |
|---|---|
| `index/` | one [tantivy](https://github.com/quickwit-oss/tantivy) index: one document per URL, at its first listing. Each document has the headline, the description when the list gives one, the URL, the domain and the time it was first seen |
| `manifests/` | the manifest of the index: every file with its size and sha256 |

**Data set:** `news-gdelt-20260101-20261115-v1` (34,980,063 documents in 78 files, 14.9 GB; first seen from
2026-01-01T00:05:11Z to 2026-11-15T23:50:10Z), with `manifests/<name>.rgym-artifact.json`.

`index/README.txt` gives the rules and the counts: how the first-seen time is computed, which pages are left out
(hub and home pages), the tokenizer, the rows per day, the quarter-hours for which GDELT published no file.
`index/build.json` holds the same figures as JSON.

**It is one index.** It cannot be fetched by date: a run that serves GDELT news fetches all of it. The
trading task's two shipped run configs leave it out.

## Source and terms

Source: the GDELT Project, https://www.gdeltproject.org/ (GDELT 3.0 Article List, the files under
`https://storage.googleapis.com/data.gdeltproject.org/gdeltv3/gal/`), English rows.

The GDELT Project's terms (https://www.gdeltproject.org/about.html) allow any use and redistribution, provided
every use cites the GDELT Project with a link to https://www.gdeltproject.org/. The headlines and descriptions are
the publishers' own text; GDELT's terms do not address their copyright.

## Full article text

The index holds headlines and descriptions, not article bodies. The news environment can fetch an article's text
from the Internet Archive's capture of its page; nothing of that text is stored here.

## Checking a download

Every file's sha256 is in the manifest under `manifests/`. rgym pins a commit of this repository and checks each
file it fetches against the manifest.
