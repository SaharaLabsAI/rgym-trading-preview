"""The news stream's window program (tests/stack/test_news_stream_stack.py): a listener of the news service's stream,
run in the agent's container (python3, standard library only, and curl).

    python3 window.py [other arguments, ignored]          # reads config.json beside this file

1. Opens the stream (`news_stream`; wsclient.py, wss through the system trust store), subscribes to `news_sources`
   and waits for the acknowledgement.
2. A reader thread then reads in a loop (a blocking read, no timeout) and records every message with its arrival
   time on this container's own clock (time.time_ns()).
3. A checker thread sleeps until each `checks[i].at` and runs curl on its URL, recording the answer.
4. A second process (sleeper.py) sleeps in steps of `sleep_chunk_s` until `window.to`; the main thread waits for it
   (a blocking wait, no timeout).
5. After the window: each of `pulls` is fetched with curl (pages followed through `next` as `cursor`, at most its
   `max_pages`; a 429 is waited out for 60 s and asked again, at most 3 times), the stream is closed, and every
   record is printed as `REC <json>` on standard output.

Every record is also appended to `<out>/records.jsonl` as it is made (`out`: config, default ./out beside this file),
so a program that stops part way leaves what it saw. Records (`kind`):
    start       {t_ns}
    subscribed  {stream, t_send_ns, t_ack_ns, msg}      the acknowledgement and the times around the subscribe
    message     {stream, t_ns, msg}                     one stream message and its arrival
    closed      {stream, t_ns, error}                   the reader's end
    check       {name, at_ns, t_ns, t_end_ns, url, status, body, stderr}
    wake        {t_ns}                                  each wake of the sleeper
    window_end  {t_ns, sleeper_rc}
    pull        {name, t_ns, pages: [{url, status, body}], waits}
    error       {where, error}                          an exception in a thread
    done        {t_ns}                                  the last record
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import wsclient  # noqa: E402

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def ns_of(iso: str) -> int:
    """An ISO 8601 UTC time (`...Z`) as exact integer nanoseconds."""
    t = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return (t - EPOCH) // timedelta(microseconds=1) * 1000


class Recorder:
    def __init__(self, path: Path) -> None:
        self.lock = threading.Lock()
        self.rows: list[dict] = []
        self.f = open(path, "a", encoding="utf-8")

    def add(self, **row) -> None:
        line = json.dumps(row, ensure_ascii=False, separators=(",", ":"))
        with self.lock:
            self.rows.append(row)
            self.f.write(line + "\n")
            self.f.flush()

    def dump(self) -> None:
        with self.lock:
            rows = list(self.rows)
        for row in rows:
            sys.stdout.write("REC " + json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
        sys.stdout.flush()


def sleep_until(t_ns: int) -> None:
    """Sleep until this container's clock reads at least t_ns."""
    while True:
        d = t_ns - time.time_ns()
        if d <= 0:
            return
        time.sleep(d / 1e9)


def curl(url: str) -> tuple[int, int, int | None, object, str]:
    """GET with curl -> (t_start_ns, t_end_ns, status, body as JSON or text, curl's stderr)."""
    t0 = time.time_ns()
    r = subprocess.run(["curl", "-sS", "--max-time", "120", "-w", "\n%{http_code}", url],
                       capture_output=True, text=True)
    t1 = time.time_ns()
    text, _, code = r.stdout.rpartition("\n")
    status = int(code) if code.strip().isdigit() and int(code) > 0 else None
    try:
        body: object = json.loads(text)
    except ValueError:
        body = text
    return t0, t1, status, body, r.stderr


def subscribe(rec: Recorder, name: str, url: str, frame: dict) -> wsclient.WebSocket:
    # no timeout: a timed wait before the subscription is acknowledged would be a deadline of its own
    ws = wsclient.connect(url)
    t0 = time.time_ns()
    ws.send_json(frame)
    ack = ws.recv_json()
    t1 = time.time_ns()
    rec.add(kind="subscribed", stream=name, t_send_ns=t0, t_ack_ns=t1, msg=ack)
    if not isinstance(ack, dict) or ack.get("type") != "subscribed":
        raise SystemExit(f"{name}: the subscription was not acknowledged: {ack!r}")
    return ws


def reader(rec: Recorder, name: str, ws: wsclient.WebSocket) -> None:
    try:
        while True:
            msg = ws.recv_json()
            t = time.time_ns()                      # the arrival, on this container's clock
            rec.add(kind="message", stream=name, t_ns=t, msg=msg)
    except wsclient.Closed as e:
        rec.add(kind="closed", stream=name, t_ns=time.time_ns(), error=str(e))
    except Exception as e:                          # a socket error after a shutdown, a frame that is not JSON
        rec.add(kind="closed", stream=name, t_ns=time.time_ns(), error=f"{type(e).__name__}: {e}")


def checker(rec: Recorder, checks: list[dict]) -> None:
    try:
        for c in sorted(checks, key=lambda c: ns_of(c["at"])):     # stable: checks of one instant in list order
            at = ns_of(c["at"])
            sleep_until(at)
            t0, t1, status, body, err = curl(c["url"])
            rec.add(kind="check", name=c["name"], at_ns=at, t_ns=t0, t_end_ns=t1, url=c["url"], status=status,
                    body=body, stderr=err[-500:])
    except Exception:
        rec.add(kind="error", where="checker", error=traceback.format_exc()[-2000:])


def pull(rec: Recorder, p: dict) -> None:
    t = time.time_ns()
    pages, url, waits = [], p["url"], 0
    while True:
        _, _, status, body, err = curl(url)
        if status == 429 and waits < 3:             # the service's per-minute limit: wait it out, ask again
            waits += 1
            time.sleep(60)
            continue
        pages.append({"url": url, "status": status, "body": body, "stderr": err[-500:]})
        nxt = body.get("next") if status == 200 and isinstance(body, dict) else None
        if not nxt or len(pages) >= int(p.get("max_pages", 20)):
            break
        url = p["url"] + ("&" if "?" in p["url"] else "?") + "cursor=" + nxt
    rec.add(kind="pull", name=p["name"], t_ns=t, pages=pages, waits=waits)


def main(argv: list[str]) -> int:
    cfg = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
    out = Path(cfg.get("out") or HERE / "out")
    out.mkdir(parents=True, exist_ok=True)
    rec = Recorder(out / "records.jsonl")
    rec.add(kind="start", t_ns=time.time_ns())

    ws = subscribe(rec, "news", cfg["news_stream"], {"action": "subscribe", "sources": cfg["news_sources"]})
    read = threading.Thread(target=reader, args=(rec, "news", ws), name="read-news", daemon=True)
    read.start()
    chk = threading.Thread(target=checker, args=(rec, cfg.get("checks") or []), name="checker", daemon=True)
    chk.start()

    end_ns = ns_of(cfg["window"]["to"])
    r = subprocess.run([sys.executable, str(HERE / "sleeper.py"), str(end_ns), str(cfg.get("sleep_chunk_s", 600))],
                       capture_output=True, text=True)
    for line in r.stdout.splitlines():
        if line.startswith("WAKE "):
            rec.add(kind="wake", t_ns=int(line.split()[1]))
    rec.add(kind="window_end", t_ns=time.time_ns(), sleeper_rc=r.returncode)
    if r.returncode != 0:
        rec.add(kind="error", where="sleeper", error=r.stderr[-2000:])
    chk.join()                                       # every check is due before the window's end

    for p in cfg.get("pulls") or []:
        pull(rec, p)

    ws.close()                                      # the server answers with its close; the reader then ends
    read.join(10)
    ws.shutdown()
    rec.add(kind="done", t_ns=time.time_ns())
    rec.dump()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
