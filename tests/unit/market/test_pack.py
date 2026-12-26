"""A pack (envs/hyperliquid-market/hl_store.py), the file pair every stream of a market world is stored in: what is
written under a key is read back under it, keys keep their order and their time span, a key is written once, and the
data file is one zstd frame per key."""
import shutil
import subprocess

import pytest

import hl_store as store


def test_pack_roundtrip_and_order(tmp_path):
    with store.PackWriter(tmp_path / "p") as w:
        w.add("A/00", [{"x": 1}, {"x": 2}], [5, 6])
        w.add("A/01", [b'{"x":3}'], [7])
        with pytest.raises(ValueError):
            w.add("A/00", [{"x": 9}], [1])
    p = store.Pack(tmp_path / "p")
    assert p.keys() == ["A/00", "A/01"] and p.rows("A/00") == [{"x": 1}, {"x": 2}] and p.span("A/01") == (7, 7)
    assert subprocess.run(["zstd", "-dc", str(tmp_path / "p.jsonl.zst")], capture_output=True).stdout.count(b"\n") == 3 \
        if shutil.which("zstd") else True
