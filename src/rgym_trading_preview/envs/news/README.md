# trading/news

An environment that serves one news API at `proxy-news.internal`, over two sources:

- **`bwenews`:** the posts of the Telegram channel BWEnews: exchange listings, relayed wire headlines and its own
  items, in English, Chinese and Korean.
- **`gdelt`:** the headlines of news sites worldwide from the GDELT Project's Article List (English rows): headline,
  description, URL, outlet and domain, with the article's full text from the Internet Archive.

Search by keyword with filters for source, domain, language and time; one item by id; the full text of a news-site
article; a WebSocket stream of new items. An item is visible from its first-seen time on, never before.

| file | what |
|---|---|
| `news_env.py` | the environment: routes, validation, the merge across sources, cursors, rate limits, the stream |
| `sources.py` | the item, the parsed query, the source interface |
| `query.py` | the query language: words, `"phrases"`, `OR`, `-exclusions` |
| `channels.py` | the BWEnews source: a post becomes an item |
| `gdelt.py` | the GDELT source: the Article List in a tantivy index |
| `article.py` | the full text of a GDELT item, from an Internet Archive capture |
| `Dockerfile`, `requirements.txt` | the environment's image, `rgym-world-trading-news`: rgym's core image plus pinned packages (tantivy, trafilatura and their dependencies), built on first use |
| `licences.py` | run by the image's build: copies the licence texts of every package pip installs there to `/usr/share/licenses/<package>/` |

- **Span:** 2026-01-01T00:00:00Z to 2026-11-16T00:00:00Z, the days both feeds cover.
- **Data:** two entries. `channels` (BWEnews, a few megabytes, mounted at `/data/channels`) is always there. `gdelt`
  (the index, mounted at `/data/gdelt`) is optional: a run config may leave it out with
  `environments: {news: {data: {gdelt: false}}}`, and both of the trading task's configs do. Without it the service
  carries `bwenews` only and has no article route. The artifacts: `news-bwenews-20260101-20261115-v1` (0.6 MB, 809
  items) and `news-gdelt-20260101-20261115-v1` (14.9 GB, 34,980,063 documents), from the Hugging Face datasets
  `SaharaAI-ML/rgym-news-bwenews` and `SaharaAI-ML/rgym-news-gdelt`.
- **Only outside host:** `web.archive.org`, for article text: its capture index over http and its captures over
  https.
- **The agent's note** is the task's `tasks/trading/assets/common/workspace/reference/news_api.md`.

## The API

| route | answer |
|---|---|
| `GET /` | what the service is: endpoints, item fields, limits, errors |
| `GET /v1/sources` | the sources served: `{sources: [{id, name, description, languages, updates}]}` |
| `GET /v1/news?q=&source=&domain=&lang=&from=&to=&sort=&limit=&cursor=` | `{items, next}`; newest first by default; `to` defaults to now; `sort=relevance` needs `q` |
| `GET /v1/news/{id}` | one item; 404 when unknown or not yet visible (the same answer) |
| `GET /v1/news/{id}/article` | for a `gdelt` item, `{id, url, final_url, retrieved_at, title, text}`, or 404 `article_unavailable`; for a post, 404 `article_unavailable` |
| `wss://proxy-news.internal/v1/stream` | new items as they become visible, by source |

- `from` and `to`: ISO 8601 dates and times (UTC; a date alone is that whole day) or Unix milliseconds.
- `sort=relevance`: each source ranks by its own BM25, and the sources are merged by rank, interleaved. Every page of
  one relevance listing is ranked as of its first page.
- `domain` selects `gdelt` items. `lang=ko` or `lang=zh` gives BWEnews; `gdelt` holds English only.
- The API is GET only: any other method is answered 405 `method_not_allowed`.
- Limits: 600 requests a minute per agent over `/v1/*` (opening the stream counts as one), and 30 a minute on the
  article route; then 429 with `Retry-After`.

An item:

```json
{"id": "bwenews:16303", "source": "bwenews", "seen_at": "2026-06-30T20:47:02Z", "title": "...", "summary": null,
 "text": "...", "url": "https://t.me/BWEnews/16303", "links": ["..."], "domain": null, "outlet": "BWEnews", "lang": null}
```

**The stream.** JSON text frames. `{"action": "subscribe", "sources": ["bwenews"]}` (or `["*"]`) is acknowledged
with `{"type": "subscribed", ...}`; then each item arrives as `{"type": "news", "item": {...}}`, oldest first.
`unsubscribe` and `ping` work as their names say. Nothing is replayed on connect: what was visible before the
subscription is the REST API's (`from=`). Push and pull agree: an item is sent at its first-seen time, and from then
on it is in the REST answers.

## When an item becomes visible

| source | first-seen time |
|---|---|
| `bwenews` | Telegram's server time of the post, to the second |
| `gdelt` | the later of the Article List file's minute plus 3 minutes and its upload time plus 1 minute |
| article text | the latest Internet Archive capture of the page taken at or before the request's time (`retrieved_at` is the capture's time) |

**Matching** is the same for every source: a term or phrase is a sequence of tokens as tantivy's default tokenizer
splits words (runs of letters and digits, lower-cased, never stemmed), in order. So `op` matches "OP" and "op-ed",
not "option", and `bitcoin` does not match "bitcoins". Han and kana runs match as substrings.

**Article text.** The service asks the Internet Archive's capture index for the page, takes the latest capture at or
before the request's time, and extracts the text with trafilatura. Calls to the Archive are serialised on one
connection, at most 20 capture-index and 30 capture requests a minute by default (`config.article.cdx_per_minute`,
`config.article.replay_per_minute`). Several runs at once on one machine share the Archive's limits for that address
and should divide these values between them in their run configs.

## Data, source and licence

- **BWEnews:** read from the channel's public preview pages on Telegram, https://t.me/s/BWEnews . Each post is kept as
  it read when first fetched; posts Telegram marks as edited, service messages and photo-only posts are left out.
  Telegram's terms apply to data taken from its platform; BWEnews' own terms neither grant nor restrict reuse.
- **GDELT:** the GDELT Project, https://www.gdeltproject.org/ (GDELT 3.0 Article List, English rows). The headlines
  and descriptions are the publishers' own text.
- No item has a first-seen time before 2026-01-01. The dataset cards (`datasets/cards/rgym-news-bwenews.md`,
  `rgym-news-gdelt.md`) give the details.

## Known limits

- The GDELT index is one index: a run that serves GDELT news downloads all of it, 14.9 GB.
- Article text exists only where the Internet Archive captured the page; in the first hours after a headline a page
  is often not captured yet, and the article route answers 404.
- A request that must wait for the Archive's per-minute limit waits; how that wait shows in a run under `skip-idle`
  has not been measured.
- Posts deleted before they were fetched are not in the data; GDELT's quarter-hours with no published file have no
  items.
