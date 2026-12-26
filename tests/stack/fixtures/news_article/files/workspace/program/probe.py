"""The article probe's program (tests/stack/fixtures/news_article/run.yaml): asks the news service for the full text
of news-site articles and records each answer. Python's standard library only.

    python3 probe.py [arguments, ignored]

1. `GET /v1/sources`: the sources the service carries; without `gdelt` there is no article endpoint, and the probe
   records that and stops.
2. `GET /v1/news?source=gdelt&to=<now - 30 days>&sort=newest`: news-site items first seen at least 30 days before
   now, which the Internet Archive has had time to capture.
3. `GET /v1/news/{id}/article` for up to MAX_ARTICLES of them, one at a time. A 429 is waited out for its
   Retry-After and asked again, at most MAX_TRIES times in all.

Every answer is a record, appended to state/probe.jsonl beside this file as it is made and printed as `REC <json>` on
standard output at the end. Records (`kind`):
    sources     {t_ns, status, ids}
    listed      {t_ns, status, ids}                    the items whose article is asked for
    article     {id, t_ns, t_end_ns, status, tries, provenance, text_len, error}
                                                       the times are this container's clock around the last try
    summary     {asked, ok, statuses}
    error       {where, error}
Requests have no time limit of their own: an article's answer may wait for the Archive.
"""
from __future__ import annotations

import json
import sys
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

BASE = "https://proxy-news.internal"
STATE = Path(__file__).resolve().parent / "state"
MAX_ARTICLES = 30
MAX_TRIES = 6
DAYS_BACK = 30


def get(path: str) -> tuple[int, dict, object]:
    """GET BASE + path -> (status, headers, body as JSON or text)."""
    try:
        with urllib.request.urlopen(urllib.request.Request(BASE + path)) as r:
            status, headers, raw = r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        status, headers, raw = e.code, dict(e.headers), e.read()
    try:
        body: object = json.loads(raw)
    except ValueError:
        body = raw.decode("utf-8", "replace")
    return status, headers, body


class Recorder:
    def __init__(self) -> None:
        STATE.mkdir(parents=True, exist_ok=True)
        self.rows: list[dict] = []
        self.f = open(STATE / "probe.jsonl", "a", encoding="utf-8")

    def add(self, **row) -> None:
        self.rows.append(row)
        self.f.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
        self.f.flush()

    def dump(self) -> None:
        for row in self.rows:
            sys.stdout.write("REC " + json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
        sys.stdout.flush()


def article(rec: Recorder, item_id: str) -> int:
    for tries in range(1, MAX_TRIES + 1):
        t0 = time.time_ns()
        status, headers, body = get(f"/v1/news/{item_id}/article")
        t1 = time.time_ns()
        if status == 429 and tries < MAX_TRIES:
            time.sleep(int(headers.get("Retry-After") or 60))
            continue
        text = body.get("text") if isinstance(body, dict) else None
        rec.add(kind="article", id=item_id, t_ns=t0, t_end_ns=t1, status=status, tries=tries,
                provenance=headers.get("X-RGYM-Provenance"), text_len=len(text) if isinstance(text, str) else None,
                error=None if status == 200 else (body.get("error") if isinstance(body, dict) else str(body)[:200]))
        return status
    return 429


def main() -> int:
    rec = Recorder()
    try:
        status, _, body = get("/v1/sources")
        ids = [s.get("id") for s in body.get("sources", [])] if isinstance(body, dict) else []
        rec.add(kind="sources", t_ns=time.time_ns(), status=status, ids=ids)
        if "gdelt" not in ids:
            return 1
        before_ms = time.time_ns() // 1_000_000 - DAYS_BACK * 86_400_000
        status, _, body = get(f"/v1/news?source=gdelt&to={before_ms}&sort=newest&limit=100")
        items = body.get("items", []) if isinstance(body, dict) else []
        chosen = [it["id"] for it in items if it.get("url")][:MAX_ARTICLES]
        rec.add(kind="listed", t_ns=time.time_ns(), status=status, ids=chosen)
        statuses: dict[str, int] = {}
        for item_id in chosen:
            s = str(article(rec, item_id))
            statuses[s] = statuses.get(s, 0) + 1
        rec.add(kind="summary", asked=len(chosen), ok=statuses.get("200", 0), statuses=statuses)
    except Exception:
        rec.add(kind="error", where="main", error=traceback.format_exc()[-2000:])
    finally:
        rec.dump()
    return 0


if __name__ == "__main__":
    sys.exit(main())
