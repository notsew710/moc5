"""The MOC 5.0 engine, as the site runs it.

Two phases (Part 67).  `cheap` runs every candidate that needs no search and
answers in a second or two; the page shows that container at once.  `search`
runs the ROLZ search afterwards, in the background, and its container replaces
the cheap one only when it is smaller, because every cheap candidate is also a
candidate of `ship_best`.  The C literal core is left out on purpose: it only
changes speed, and the container it produces is byte-identical to the pure
Python one (checked with cmp on corpus/text.bin).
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


def cheap(data: bytes) -> dict:
    """Phase one: the best container that needs no search."""
    t0 = time.perf_counter()
    blob, tag = M.cheap_best(data, 9)
    return _measure(blob, tag, data, time.perf_counter() - t0, "cheap", False)


def search(data: bytes, fast: bool = False) -> dict:
    """Phase two: the search and every candidate, smallest wins.

    Never larger than `cheap` on the same bytes, so the page only replaces its
    cheap answer when this one is smaller.  Without the C core a search byte
    costs about 2.2 s per KiB here.
    """
    t0 = time.perf_counter()
    blob, tag, entry = M.ship_best(data, 1, GRID, level=9, fast=fast, jobs=1)
    enc = time.perf_counter() - t0
    return _measure(blob, tag, data, enc, "search", entry is None)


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


def cheap_file(src: str, dst: str) -> str:
    """Phase one of `cheap` for a file; return the measurements as JSON."""
    return _write(cheap(open(src, "rb").read()), dst)


def search_file(src: str, dst: str, fast: bool = False) -> str:
    """Phase two of `search` for a file; return the measurements as JSON."""
    return _write(search(open(src, "rb").read(), fast), dst)


def run_file(src: str, dst: str, fast: bool = False) -> str:
    """Compress `src` into `dst` in one go; return the measurements as JSON."""
    return search_file(src, dst, fast)
