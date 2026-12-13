"""The MOC 5.0 engine, as the site runs it.

One method (Part 68): every container is filled by MOC's own codec.  The
candidates are the search over the bytes, the search over a 1-D delta of them,
the search over a column-major table transform, and the stored form.  Deflate,
Brotli and LZMA are not tried, so the page has one row, one size and one file
to save.

Part 70 adds `probe`: one candidate over every byte, so the page can plan a run
from the data's own speed instead of a byte limit.

The C literal core is left out on purpose: it only changes speed, and the
container it produces is byte-identical to the pure Python one (checked with
cmp on corpus/text.bin).  `engine.search_file` is the only entry point the
worker calls; Part 69 removed the `run`/`run_file` aliases it no longer used.
"""

import json
import time

import moc5_rc as M
import moc5_tab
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


def probe(data: bytes) -> dict:
    """Time one candidate over every byte of `data`; the page plans with it.

    The search's cost is a property of the data, not of its size: on this host
    a 32 KiB prefix of corpus/volume3d.bin took 28.8 s while the whole 256 KiB
    took 15.2 s, and a prefix of corpus3d/voxels.bin took 0.3 s while the whole
    file took 53.8 s.  So this reads every byte once, ranks the geometry the
    search would rank, and encodes that geometry's one screen candidate.

    The page multiplies `secs` by a factor measured on the corpus (Part 70),
    and only runs the full search when the sum fits its two-minute budget.
    An already-packed file answers `stored`: the search has nothing to find.

    `table` says the search will run twice, the second time on the
    column-major transform (`moc_only` does), and the page gives that work its
    own, larger factor: on `table.csv` the full search cost 5.97x the probe
    while every file without the transform stayed under 3.91x.  The check is
    `moc5_tab.encode`, 28 ms on that CSV.
    """
    t0 = time.perf_counter()
    if M.incompressible(data):
        return {"bytes": len(data), "secs": time.perf_counter() - t0,
                "packed": len(data), "stored": True, "axis": "stored",
                "table": False}
    table = moc5_tab.encode(data) is not None
    _score, axis, gx, gy = M.rank_predictors(data)[0]
    entry = M.lz_best(data, axis, gx, gy, grids=((M.SCREEN_COMBO,),),
                      level=9, refine=False, jobs=1)[0]
    return {"bytes": len(data), "secs": time.perf_counter() - t0,
            "packed": len(entry[0]), "stored": False, "table": table,
            "axis": "raw" if axis == M.AXIS_NONE else M.AXES[axis]}


def probe_file(src: str) -> str:
    """`probe` for a file; return the measurement as JSON."""
    return json.dumps(probe(open(src, "rb").read()))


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
