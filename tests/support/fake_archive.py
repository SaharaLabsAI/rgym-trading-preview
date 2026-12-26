"""A made-up Internet Archive for the article tests: a sources.Fetch that answers from tests/fixtures/news/article/
(index.json lists its pages; none of them is a real page). It answers CDX queries, honouring `limit` as the CDX
server documents it (+N the oldest N rows, -N the newest N), and `id_` capture fetches with the Content-Type and
Memento-Datetime the fixture gives each capture. Anything else is a 404. No network."""
import asyncio
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

FX = Path(__file__).resolve().parents[1] / "fixtures" / "news" / "article"
INDEX = json.loads((FX / "index.json").read_text())
S = 1_000_000_000
GATE = "x-rgym-gate-error"


def ns(ts: str) -> int:
    """A 14-digit UTC timestamp as nanoseconds."""
    return int(datetime.strptime(ts, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc).timestamp()) * S


def item(name: str) -> dict:
    return {"id": "gdelt:" + name, "url": INDEX[name]["url"], "source": "gdelt"}


def capture(name: str, ts: str) -> tuple[int, dict, bytes]:
    """The fixture's answer to the `id_` fetch of one capture."""
    c = INDEX[name]["captures"][ts]
    return (c["status"], {"content-type": c["content_type"], "memento-datetime": c["memento_datetime"]},
            (FX / c["file"]).read_bytes())


def cdx_rows(name: str) -> list:
    """The fixture's CDX answer of one URL: [header, row, ...]."""
    return json.loads((FX / INDEX[name]["cdx"]["file"]).read_bytes())


class FakeArchive:
    """`script` answers first: (kind, answer) entries, kind "cdx" or "replay", taken in order per kind; an answer is
    a status (empty body), an exception (raised), or (status, headers, body)."""

    def __init__(self, script=None):
        self.calls: list[str] = []
        self.script = list(script or [])
        self.gate: asyncio.Event | None = None

    async def __call__(self, url, *, headers=None, timeout_s=30.0):
        self.calls.append(url)
        if self.gate is not None:
            await self.gate.wait()
        kind = "cdx" if "/cdx/search/cdx" in url else "replay"
        for i, (k, answer) in enumerate(self.script):
            if k == kind:
                del self.script[i]
                if isinstance(answer, BaseException):
                    raise answer
                if isinstance(answer, tuple):
                    return answer
                return answer, {}, b""
        return self.fixture(url, kind)

    def fixture(self, url, kind):
        if kind == "cdx":
            q = parse_qs(urlsplit(url).query)
            u, limit = q["url"][0], int(q.get("limit", ["0"])[0])
            for e in INDEX.values():
                if isinstance(e, dict) and e["url"] == u:
                    body = (FX / e["cdx"]["file"]).read_bytes()
                    if e["cdx"]["status"] == 200 and limit:
                        data = json.loads(body)
                        rows = data[1:][:limit] if limit > 0 else data[1:][limit:]
                        body = json.dumps([data[0], *rows]).encode()
                    return e["cdx"]["status"], {"content-type": "application/json"}, body
            return 200, {}, b"[]"
        m = re.match(r"^https://web\.archive\.org/web/(\d{14})id_/(.+)$", url)
        for name, e in INDEX.items():
            if m and isinstance(e, dict) and unquote(m.group(2)) == e["url"] and m.group(1) in e["captures"]:
                return capture(name, m.group(1))
        return 404, {}, b"Not Found"

    def kinds(self):
        return ["cdx" if "/cdx/" in c else "replay:" + c.split("/web/")[1][:14] for c in self.calls]
