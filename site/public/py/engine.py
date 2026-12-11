"""The MOC 5.0 engine, as the site runs it.

One method (Part 68): every container is filled by MOC's own codec.  The
candidates are the search over the bytes, the search over a 1-D delta of them,
the search over a column-major table transform, and the stored form.  Deflate,
Brotli and LZMA are not tried, so the page has one row, one size and one file
to save.

The C literal core is left out on purpose: it only changes speed, and the
container it produces is byte-identical to the pure Python one (checked with
cmp on corpus/text.bin).
"""

import json
import time

import moc5_rc as M
import moc5_volume as V

GRID = M.GRIDS["default"]


def _measure(blob: bytes, tag: str, data: bytes, enc_s: float, phase: str,
             skipped: bool) -> dict:
    t0 = time.perf_counter()
    out = V.decompress(blob)
    return {
        "blob": blob,
        "bytes": len(data),
        "tag": tag,
        "enc_s": enc_s,
        "dec_s": time.perf_counter() - t0,
        "ok": out == data,
        "skipped": skipped,
        "phase": phase,
    }


def search(data: bytes, fast: bool = False) -> dict:
    """The engine's one answer: the smallest MOC-only container.

    `fast` keeps the library's gate for already-packed input, which skips the
    search and ships the stored form.  The tag says which candidate won:
    `search`, `delta+search`, `table` or `stored`.
    """
    t0 = time.perf_counter()
    blob, tag, entry = M.moc_only(data, 1, GRID, level=9, fast=fast, jobs=1)
    enc = time.perf_counter() - t0
    return _measure(blob, tag, data, enc, "moc", entry is None)


def run(data: bytes, fast: bool = False) -> dict:
    """Both phases together: the full answer, no early result."""
    return search(data, fast)


def _write(res: dict, dst: str) -> str:
    open(dst, "wb").write(res["blob"])
    return json.dumps({
        "bytes": res["bytes"],
        "packed": len(res["blob"]),
        "tag": res["tag"],
        "enc_s": res["enc_s"],
        "dec_s": res["dec_s"],
        "ok": res["ok"],
        "skipped": res["skipped"],
        "phase": res["phase"],
    })


def search_file(src: str, dst: str, fast: bool = False) -> str:
    """`search` for a file; return the measurements as JSON."""
    return _write(search(open(src, "rb").read(), fast), dst)


def run_file(src: str, dst: str, fast: bool = False) -> str:
    """Compress `src` into `dst` in one go; return the measurements as JSON."""
    return search_file(src, dst, fast)
