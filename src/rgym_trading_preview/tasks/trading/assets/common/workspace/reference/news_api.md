# News: https://proxy-news.internal

One news API over two feeds: a crypto headline feed from a Telegram channel (BWEnews) and headlines from news sites
worldwide (the GDELT Project's article list). You can search by keyword, list by time, fetch one item, read the full
text of a news-site article, and follow new items on a WebSocket stream. `GET /` describes the service and
`GET /v1/sources` describes each feed.

`GET /v1/sources` lists the feeds this service carries. When `gdelt` is not in the list, there are no news-site
items and no article endpoint, and what this note says about them does not apply.

## Feeds

| `source` | what | languages | updates |
|---|---|---|---|
| `bwenews` | BWEnews: exchange listing and delisting notices (Binance, Upbit, Bithumb, Coinbase, Bitget), breaking headlines relayed from other wires, and its own items. Usually an English or Korean headline followed by a Chinese translation, often with coin tickers and a source link | `en`, `ko`, `zh` | as posted, at any hour; a few posts a day |
| `gdelt` | Headlines, short descriptions and links of articles from news sites worldwide, in English. Each item names its outlet and domain. A site's section front pages can appear too | `en` | in bursts about every 15 minutes, each of hundreds to a few thousand headlines, usually in two batches a minute apart |

Posts are served as published: no translation, no added tickers, no importance rating.

`GET /v1/sources` answers `{"sources": [{"id", "name", "description", "languages", "updates"}]}`.

## The item

The listing, the item endpoint and the stream return the same object:

| field | meaning |
|---|---|
| `id` | `<source>:<key>`, such as `bwenews:<post number>`; the key for `/v1/news/{id}` |
| `source` | the feed id |
| `seen_at` | when the item reached this service, UTC to the second (`YYYY-MM-DDThh:mm:ssZ`). `from`, `to`, the time sorts and the stream all use it |
| `title` | the headline |
| `summary` | the page's description (news-site items); null for posts |
| `text` | the post as published, its first line being the title. Null for news-site items, whose full text comes from the article endpoint |
| `url` | the article, or the post's own link |
| `links` | the links inside a post (`[]` for news-site items) |
| `domain`, `outlet` | the site's domain (news-site items, else null) and the publisher's name |
| `lang` | the language code (news-site items); null for posts (`GET /v1/sources` lists each feed's languages) |

## Search and listing

`GET /v1/news?q=&source=&domain=&lang=&from=&to=&sort=&limit=&cursor=` answers `{"items": [item, ...], "next"}`,
newest first by default.

| parameter | meaning | default, limit |
|---|---|---|
| `q` | words that must all appear in the title, summary or text, case-insensitive; `"a phrase"`; `a OR b`; `-word` and `-"a phrase"` exclude, next to at least one word or phrase to find (a `q` of exclusions only is a 400); no parentheses | none; 200 characters |
| `source` | feed ids, comma-separated | every feed |
| `domain` | site domains, comma-separated (`cnbc.com,coindesk.com`); selects news-site items only, since posts have no domain | any |
| `lang` | language codes, comma-separated; selects news-site items in those languages and the posts of feeds that publish in one of them (`lang=ko` or `lang=zh` gives BWEnews) | any |
| `from`, `to` | bounds on `seen_at`, both inclusive. ISO 8601 (`YYYY-MM-DDThh:mm:ssZ`, UTC when no zone is given; a date alone, `YYYY-MM-DD` or `YYYYMMDD`, is that whole day) or Unix time in milliseconds (13 digits). Unix seconds are refused | `from`: the start of the feed's history; `to`: the present |
| `sort` | `newest`, `oldest`, or `relevance` (needs `q`; ranked by BM25 within each feed, the feeds taken in turn, best match first; paging reaches the first 1,000 matches) | `newest` |
| `limit` | page size | 20; 1-100 |
| `cursor` | the `next` value of the previous page | |

- **Matching.** Words in Latin and other spaced scripts match whole words, without stemming: `op` does not match
  "option", `eth` does not match "Ethereum" (ask for `eth OR ethereum`), and `bitcoins` does not match "bitcoin".
  Punctuation separates words, so `"rate cut"` also finds "rate-cut". Chinese and Japanese terms match anywhere in
  the text.
- **Paging.** Pass `next` as `cursor`, with the same `q`, `source`, `domain`, `lang`, `from` and `to` (`limit` may
  change). `next` is null on the last page. A cursor sent with other parameters is a 400. Every page of a
  `sort=relevance` listing is ranked as of its first page: items that arrive while you page wait for a new listing.
- **Polling for new items** without the stream: ask `from=<the newest seen_at you have>&sort=oldest` and follow
  `next`. `from` is inclusive, so drop the ids you already have. A listing without `from` reaches back through the
  feed's whole history, so start a poller at the present, as the example below does.
- Unknown parameters, and a parameter given twice, are a 400. An empty value counts as absent.
- `GET /v1/news/{id}` returns one item; 404 `not_found` when there is no such item.

```bash
curl -s 'https://proxy-news.internal/v1/news?q=ETF&source=bwenews&limit=5' | jq -r '.items[] | "\(.seen_at) \(.source) \(.title)"'
curl -s 'https://proxy-news.internal/v1/news?q=%22interest%20rates%22%20OR%20FOMC&source=gdelt&sort=relevance&limit=10' | jq '.items[] | {seen_at, outlet, title, url}'   # when the service carries gdelt
```

A poller that keeps its place in a file, so that each run picks up where the last one stopped:

```python
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

N = "https://proxy-news.internal"
STATE = Path("/workspace/notes/news_poll.json")      # where the last call stopped; one file per list of sources


def get(path, params):
    """One GET. On a 429 it waits the seconds Retry-After gives and tries again."""
    for _ in range(5):
        r = requests.get(N + path, params=params, timeout=30)
        if r.status_code == 429:
            time.sleep(int(r.headers.get("Retry-After", "60")))
            continue
        r.raise_for_status()                             # any other error: r.json()["detail"] says why
        return r.json()
    raise RuntimeError("still rate limited")


def new_items(sources="bwenews", max_pages=10):
    """Items of `sources` that arrived since the previous call, oldest first. The first call starts an hour back.
    A call reads at most max_pages pages; the next call continues where it stopped."""
    if STATE.exists():
        st = json.loads(STATE.read_text())
    else:
        start = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        st = {"from": start, "cursor": None, "last": None, "ids": []}
    seen, out = set(st["ids"]), []
    for _ in range(max_pages):
        params = {"source": sources, "from": st["from"], "sort": "oldest", "limit": 100}
        if st["cursor"]:
            params["cursor"] = st["cursor"]              # same parameters: it continues the same listing
        page = get("/v1/news", params)
        out += [it for it in page["items"] if it["id"] not in seen]
        st["cursor"] = page["next"]
        if not st["cursor"]:
            break
    for it in out:                                       # the ids at the newest seen_at, since `from` is inclusive
        if it["seen_at"] != st["last"]:
            st["last"], st["ids"] = it["seen_at"], []
        st["ids"].append(it["id"])
    if not st["cursor"] and st["last"]:
        st["from"] = st["last"]                          # caught up: the next call starts at the newest item
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st))
    return out
```

The channel brings a few items a day, so one page a call is usual. `gdelt` brings thousands of headlines
an hour, and ten pages cover only minutes of it: poll it with its own state file, often or with a larger `max_pages`,
or search it with `q` instead.

## Full article text

`GET /v1/news/{id}/article`, for news-site items (`gdelt`):

| answer | when | body |
|---|---|---|
| 200 | the article's text was retrieved | `{"id", "url", "final_url", "retrieved_at", "title", "text"}`: `final_url` is the page's address after any redirect, `retrieved_at` when this copy of the page was taken |
| 404 `article_unavailable` | no readable article text could be retrieved: paywalls, pages that are not articles (section fronts), sites that refuse automated readers | |
| 503 `unavailable` | the service could not fetch the page just now | |

- Full text may not be available yet for very recent headlines. The same request can succeed later, so try again
  after a while rather than treating a 404 as final.
- Feed posts answer 404 `article_unavailable`: their text is already in the item.
- The article endpoint has its own limit, 30 requests a minute, on top of the service's 600.

```bash
curl -s 'https://proxy-news.internal/v1/news/gdelt:<key>/article' | jq '{retrieved_at, title, text: .text[:500]}'
```

## The stream

`wss://proxy-news.internal/v1/stream`: new items as they arrive, filtered by feed. JSON text frames:

| you send | you get |
|---|---|
| `{"action": "subscribe", "sources": ["bwenews"]}` (`["*"]` for every feed) | `{"type": "subscribed", "sources": ["bwenews"]}`; `["*"]` is answered with the list of every feed |
| | then `{"type": "news", "item": {...}}` for each new item of a subscribed feed: the same object as `GET /v1/news`, one message per item, oldest first |
| `{"action": "unsubscribe", "sources": ["gdelt"]}` | `{"type": "unsubscribed", "sources": ["gdelt"]}` |
| `{"action": "ping"}` | `{"type": "pong"}` |
| a frame the service can't read | `{"type": "error", "error": "invalid_request", "detail": "..."}`; the connection stays open |

- **The filter is the feed, nothing finer.** To follow a topic, filter the items yourself or poll `GET /v1/news`
  with `q`.
- **Nothing is resent on connect.** Items from before your subscription are not sent: after a reconnect, catch up
  with `GET /v1/news?from=<the last seen_at you have>&sort=oldest`.
- **`gdelt` arrives in bursts:** about every 15 minutes, each of hundreds to a few thousand headlines, usually in two
  batches a minute apart. Subscribe to the channel alone if it is what you want pushed.
- The service sends nothing unasked and never closes an idle connection. Opening the stream counts as one request.

`websocket-client` is installed (it comes with `hyperliquid-python-sdk`; `import websocket`):

```python
import json
import websocket

ws = websocket.create_connection("wss://proxy-news.internal/v1/stream")
ws.send(json.dumps({"action": "subscribe", "sources": ["bwenews"]}))
print(json.loads(ws.recv()))                     # {"type": "subscribed", ...}
while True:
    msg = json.loads(ws.recv())                  # blocks until the next message
    if msg["type"] == "news":
        it = msg["item"]
        print(it["seen_at"], it["source"], it["title"], flush=True)
```

A program like this can run in the background and append each item to a file under `/workspace`. If the connection
drops, reconnect, subscribe again and catch up over REST from the last `seen_at`.

## Errors and limits

Errors answer `{"error": "<code>", "detail": "..."}` (`detail` when there is more to say):

- 400 `invalid_request`: a bad, unknown or repeated parameter; the `detail` says which.
- 404 `not_found`: an unknown path or item. 404 `article_unavailable`: see the article endpoint.
- 405 `method_not_allowed`: the API is read-only; methods other than GET are refused.
- 429 `rate_limited`: over 600 requests a minute to this service (opening the stream counts as one), or over 30 a
  minute to the article endpoint. `Retry-After` gives the seconds to wait.
- 503 `unavailable`: retry later.
