"""The MOC 5.0 engine, as the site runs it.

This is the same call sequence `serve_bench.run` makes: the ROLZ search, then
`pick_container` (search, deflate, Brotli).  The C literal core is left out on
purpose: it only changes speed, and the container it produces is byte-identical
to the pure Python one (checked with cmp on corpus/text.bin).
"""

import json
import time

import moc5_rc as M
import moc5_volume as V

GRID = M.GRIDS["default"]


def run(data: bytes, fast: bool = False) -> dict:
    t0 = time.perf_counter()
    entry = M.lz_best_file(data, 1, GRID, level=9, jobs=1, fast=fast)[0]
    enc = time.perf_counter() - t0
    blob, tag = V.pick_container(data, None if entry is None else entry[0], 9)
    t1 = time.perf_counter()
    out = V.decompress(blob)
    dec = time.perf_counter() - t1
    return {
        "blob": blob,
        "tag": tag,
        "enc_s": enc,
        "dec_s": dec,
        "ok": out == data,
        "skipped": entry is None,
    }


def run_file(src: str, dst: str, fast: bool = False) -> str:
    """Compress `src` into `dst`; return the measurements as JSON."""
    data = open(src, "rb").read()
    res = run(data, fast)
    open(dst, "wb").write(res["blob"])
    return json.dumps({
        "bytes": len(data),
        "packed": len(res["blob"]),
        "tag": res["tag"],
        "enc_s": res["enc_s"],
        "dec_s": res["dec_s"],
        "ok": res["ok"],
        "skipped": res["skipped"],
    })
