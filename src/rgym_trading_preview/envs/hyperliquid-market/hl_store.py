"""The pack format of the Hyperliquid market world: the files the market data is published in, read by the
`proxy-hyperliquid.internal` environment and by the task's grader. Standard library plus `zstandard`, which
rgym's core image and the grader's image have; `orjson` is used when it is installed (`loads`, below).

A pack is two files with one stem:

    <stem>.jsonl.zst    independent zstd frames, one per key, in key order; each frame decompresses to JSON
                        lines (one compact row per line, `\\n`-terminated). The frames concatenate into one
                        valid zstd stream, so `zstdcat <stem>.jsonl.zst` prints every row of the pack.
    <stem>.idx.json     {"format": "ow-hl-pack-1", "rows": N, "keys": {key: [offset, length, rows, t_first,
                        t_last], ...}}: where each key's frame is, how many rows it holds and the times of its
                        first and last row (ms; null for a key without times)

A key is a coin and an hour (`BTC/13`), an hour (`13`) or a coin (`BTC`), as the stream's layout says. A
reader opens the index once and reads only the frames it needs (os.pread), so a 30 GB month is served
without loading it.

    w = PackWriter(stem); w.add(key, rows, times); w.close()     keys strictly ascending; deterministic bytes
    p = Pack(stem); p.keys(); p.has(key); p.span(key); p.raw(key) -> bytes; p.rows(key) -> [dict]
    loads(line) -> one row: orjson where it is installed (the paper exchange's catch-up is about 30 % faster), the
                   standard library's json otherwise and for any line orjson refuses; the same values either way

Deterministic: the same rows in the same order give the same bytes (one compression level, single-threaded,
the content size in every frame header, the index written with sorted keys). `versions()` names the
zstandard and libzstd versions, which a build records in its build.json, since another libzstd may compress
differently.
"""
from __future__ import annotations

import json
import os
from collections import OrderedDict
from pathlib import Path
from typing import Any, Iterable, Sequence

import zstandard

try:
    import orjson
except ImportError:                             # an image without it: the standard library's parser, the same rows
    orjson = None

__all__ = ["FORMAT", "LEVEL", "PackWriter", "Pack", "dumps", "loads", "versions", "pack_paths"]

FORMAT = "ow-hl-pack-1"
LEVEL = 9                                     # ~4x smaller than lz4 on book rows, still fast to decompress
DATA_SUFFIX = ".jsonl.zst"
INDEX_SUFFIX = ".idx.json"


def dumps(row: Any) -> bytes:
    """One row as the pack stores it: compact JSON, key order kept, UTF-8, no trailing newline."""
    return json.dumps(row, separators=(",", ":"), ensure_ascii=False).encode()


if orjson is None:
    loads = json.loads
else:
    def loads(line: bytes | str) -> Any:
        """One row (the module docstring)."""
        try:
            return orjson.loads(line)
        except orjson.JSONDecodeError:              # e.g. an integer past 64 bits, NaN: json reads them
            return json.loads(line)


def versions() -> dict[str, str]:
    return {"zstandard": zstandard.__version__, "libzstd": ".".join(map(str, zstandard.ZSTD_VERSION)),
            "level": str(LEVEL), "format": FORMAT}


def pack_paths(stem: str | os.PathLike) -> tuple[Path, Path]:
    s = str(stem)
    return Path(s + DATA_SUFFIX), Path(s + INDEX_SUFFIX)


class PackWriter:
    """Writes one pack. `add` takes rows already serialised (bytes) or as objects; `times` (ms) are the rows'
    visibility times, of which the index keeps the first and the last. The files appear only at close()."""

    def __init__(self, stem: str | os.PathLike, level: int = LEVEL):
        self.data_path, self.index_path = pack_paths(stem)
        self.data_path.parent.mkdir(parents=True, exist_ok=True)
        self._tmp = self.data_path.with_name(self.data_path.name + ".part")
        self._f = open(self._tmp, "wb")
        self._c = zstandard.ZstdCompressor(level=level, write_content_size=True, write_checksum=True, threads=0)
        self._keys: dict[str, list] = {}
        self._last: str | None = None
        self._offset = 0
        self._rows = 0

    def add(self, key: str, rows: Sequence[bytes | Any], times: Sequence[int] | None = None,
            span: tuple[int, int] | None = None) -> None:
        """`times`: every row's time; or `span`: (first, last) for a key whose rows are not single events."""
        if self._last is not None and key <= self._last:
            raise ValueError(f"pack keys must be strictly ascending: {key!r} after {self._last!r}")
        if not rows:
            raise ValueError(f"pack key {key!r}: no rows (an absent key is how a pack says 'nothing')")
        if times is not None and len(times) != len(rows):
            raise ValueError(f"pack key {key!r}: {len(times)} times for {len(rows)} rows")
        body = b"".join((r if isinstance(r, bytes) else dumps(r)) + b"\n" for r in rows)
        frame = self._c.compress(body)
        self._f.write(frame)
        t0 = t1 = None
        if times is not None:
            t0, t1 = int(times[0]), int(times[-1])
        elif span is not None:
            t0, t1 = int(span[0]), int(span[1])
        self._keys[key] = [self._offset, len(frame), len(rows), t0, t1]
        self._offset += len(frame)
        self._rows += len(rows)
        self._last = key

    def close(self) -> dict[str, Any]:
        self._f.close()
        index = {"format": FORMAT, "rows": self._rows, "keys": self._keys}
        tmp_idx = self.index_path.with_name(self.index_path.name + ".part")
        tmp_idx.write_bytes(json.dumps(index, separators=(",", ":"), sort_keys=True).encode() + b"\n")
        os.replace(self._tmp, self.data_path)
        os.replace(tmp_idx, self.index_path)
        return index

    def __enter__(self) -> "PackWriter":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is None:
            self.close()
        else:
            self._f.close()
            self._tmp.unlink(missing_ok=True)


class Pack:
    """Reads one pack. `rows` keeps the last `cache` decoded keys (an hour of BTC books at 0.54 s is ~13 MB of
    JSON; the environment asks for the same hour many times)."""

    def __init__(self, stem: str | os.PathLike, cache: int = 8):
        self.data_path, self.index_path = pack_paths(stem)
        index = json.loads(self.index_path.read_bytes())
        if index.get("format") != FORMAT:
            raise ValueError(f"{self.index_path}: format {index.get('format')!r}, expected {FORMAT!r}")
        self.index: dict[str, list] = index["keys"]
        self.total_rows: int = index["rows"]
        self._fd: int | None = None
        self._d = zstandard.ZstdDecompressor()
        self._cache: OrderedDict[str, list] = OrderedDict()
        self._cache_n = cache

    def keys(self) -> list[str]:
        return list(self.index)

    def has(self, key: str) -> bool:
        return key in self.index

    def span(self, key: str) -> tuple[int | None, int | None]:
        e = self.index[key]
        return e[3], e[4]

    def count(self, key: str) -> int:
        return self.index[key][2]

    def raw(self, key: str) -> bytes:
        off, length = self.index[key][:2]
        if self._fd is None:
            self._fd = os.open(self.data_path, os.O_RDONLY)
        frame = os.pread(self._fd, length, off)
        if len(frame) != length:
            raise OSError(f"{self.data_path}: short read of {key!r} ({len(frame)} of {length} bytes)")
        return self._d.decompress(frame)

    def lines(self, key: str) -> list[bytes]:
        return self.raw(key).splitlines()

    def rows(self, key: str) -> list[Any]:
        hit = self._cache.get(key)
        if hit is not None:
            self._cache.move_to_end(key)
            return hit
        rows = [loads(line) for line in self.lines(key)]
        self._cache[key] = rows
        if len(self._cache) > self._cache_n:
            self._cache.popitem(last=False)
        return rows

    def iter_rows(self, keys: Iterable[str] | None = None) -> Iterable[tuple[str, Any]]:
        for k in (self.index if keys is None else keys):
            for line in self.lines(k):
                yield k, loads(line)

    def close(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass
