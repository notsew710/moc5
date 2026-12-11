"""The MOC 5.0 engine, as the site runs it.

This is the same call `moc5_rc.ship_best` makes for the CLI: the ROLZ search,
then every container candidate (deflate, Brotli, the delta and column filters,
LZMA, the table transform).  The C literal core is left out on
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
    # ship_best is the CLI's own choice: the search, deflate, Brotli, the delta
    # and column filters, and the table transform, smallest wins.  cheap_first is
    # the page's rule (Part 66): the cheap candidates ship alone when they
    # already took CHEAP_GAIN off the file, and the search runs only when they
    # did not.  Without the C core a search byte costs about 2.2 s per KiB here.
    blob, tag, entry = M.ship_best(data, 1, GRID, level=9, fast=fast, jobs=1,
                                   cheap_first=True)
    enc = time.perf_counter() - t0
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
